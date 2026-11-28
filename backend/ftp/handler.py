"""FTP protocol handling, with explicit completion before a successful reply."""
from asyncio import AbstractEventLoop
import logging
from threading import Event

from pyftpdlib.handlers import DTPHandler, FTPHandler

from backend.database.models import User
from backend.ftp.filesystem.filesystem import StoreLimitlessFS
from backend.ftp.filesystem.upload import FTPUploadFile
from core.storage import Database
from core.utils import write_log

logger = logging.getLogger("pyftpdlib")


class StoreLimitlessDTPHandler(DTPHandler):
    """Only a successful receive may publish a staged upload."""

    def close(self):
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
