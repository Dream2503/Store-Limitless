"""FTP protocol handling, with explicit completion before a successful reply."""
from asyncio import AbstractEventLoop
import logging
from threading import Event

from pyftpdlib.handlers import DTPHandler, FTPHandler
from pyftpdlib.exceptions import _RetryError

from backend.database.models import User
from backend.ftp.filesystem.filesystem import StoreLimitlessFS
from backend.ftp.filesystem.download import FTPDownloadFile
from backend.ftp.range_producer import FTPRangeProducer
from backend.ftp.filesystem.upload import FTPUploadFile
from core.storage import Database
from core.utils import write_log

logger = logging.getLogger("pyftpdlib")


class StoreLimitlessDTPHandler(DTPHandler):
    """Only a successful receive may publish a staged upload."""

    _range_producer = None
    _range_poll = None

    def push_with_producer(self, producer):
        # pyftpdlib's normal FileProducer.more() performs a blocking read on
        # the connection's control/data I/O loop. Use a cancellable future
        # instead for binary downloads, preserving its data queue and replies.
        if isinstance(self.file_obj, FTPDownloadFile) and self.cmd_channel._current_type == "i":
            producer = self._range_producer = FTPRangeProducer(self.file_obj)
        return super().push_with_producer(producer)

    def initiate_send(self):
        producer = self._range_producer
        if producer is not None and self.producer_fifo and self.producer_fifo[0] is producer:
            if not producer.prepare():
                # Do not spin on a writable data socket while waiting for CDN
                # bytes. Keep the control socket and disconnect detection live.
                self.modify_ioloop_events(self.ioloop.READ)
                self._wanted_io_events = self.ioloop.READ
                if self._range_poll is None:
                    self._range_poll = self.ioloop.call_later(
                        .02, self._poll_range, _errback=self.handle_error
                    )
                return
            self.modify_ioloop_events(self.ioloop.WRITE)
            self._wanted_io_events = self.ioloop.WRITE
        return super().initiate_send()

    def _poll_range(self):
        self._range_poll = None
        if not self._closed:
            self.initiate_send()

    def transfer_in_progress(self):
        # ABOR must cancel a request even before its first byte is sent.
        return self._range_producer is not None or super().transfer_in_progress()

    def readable(self):
        if self._range_poll is not None and not self._closed:
            return True
        return super().readable()

    def handle_read_event(self):
        if self._range_poll is None:
            return super().handle_read_event()
        # A download client never sends payload to the server. If it closes
        # the data socket while waiting for storage, abort the range promptly.
        try:
            self.recv(1)
        except (_RetryError, BlockingIOError):
            return
        except OSError:
            pass
        if not self._closed:
            self.handle_close()

    def close(self):
        if self._range_poll is not None:
            if not self._range_poll.cancelled:
                self._range_poll.cancel()
            self._range_poll = None
        if self._range_producer is not None:
            self._range_producer.cancel()
            self._range_producer = None
        if not self._closed and isinstance(self.file_obj, FTPUploadFile):
            if self.receive and self.transfer_finished and not self.cmd_channel.stop_event.is_set():
                try:
                    self.file_obj.finish()
                except Exception:
                    # The base handler sends its pending response after close.
                    # Never send 226 or call the success hook for a failed save.
                    self.transfer_finished = False
                    self._resp = ("451 Storage upload failed; file not confirmed.", logger.warning)
            else:
                self.transfer_finished = False
                try:
                    self.file_obj.close()
                except OSError:
                    logger.warning("Could not close FTP staging file after abort")
                if self._resp and self._resp[0].startswith("226"):
                    self._resp = ("426 Transfer aborted.", logger.warning)
        super().close()


class StoreLimitlessHandler(FTPHandler):
    """Connect pyftpdlib to the virtual filesystem and application event loop."""

    abstracted_fs = StoreLimitlessFS
    dtp_handler = StoreLimitlessDTPHandler
    use_sendfile = False
    event_loop: AbstractEventLoop
    stop_event: Event
    store_limitless_user: User | None = None

    def ftp_ABOR(self, line):
        # A RETR can be queued before a passive data connection is opened.
        # Clear the old download so it cannot start on the next seek.
        if self.data_channel is None and self._out_dtp_queue is not None:
            file = self._out_dtp_queue[2]
            if isinstance(file, FTPDownloadFile):
                self._out_dtp_queue = None
                file.close()
                self._shutdown_connecting_dtp()
                # RETR already received 150. Finish both outstanding
                # commands, even if no data socket ever connected.
                self.respond("426 Transfer aborted via ABOR.", logfun=logger.info)
                self.respond("226 ABOR command successful.")
                return
        return super().ftp_ABOR(line)

    def ftp_RETR(self, file):
        write_log("INFO", Database, "FTP DOWNLOAD", self.username,
                  f"RETR restart_offset={self._restart_position}")
        return super().ftp_RETR(file)

    def ftp_STOR(self, file, mode="w"):
        if self._restart_position or mode != "w":
            self._restart_position = 0
            self.respond("554 Resumed or appended uploads are not supported.")
            return None
        return super().ftp_STOR(file, mode)

    def ftp_STOU(self, line):
        self.respond("502 Unique-name uploads are not supported; use STOR.")

    def ftp_APPE(self, file):
        self.respond("502 Append uploads are not supported.")

    def on_logout(self, username: str) -> None:
        write_log("INFO", Database, "FTP AUTH", username, "FTP session closed")
        self.store_limitless_user = None

    def on_disconnect(self):
        self.store_limitless_user = None
