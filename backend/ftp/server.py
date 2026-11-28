"""Threaded FTP listener with isolated client workers and orderly shutdown."""
from asyncio import AbstractEventLoop
from threading import Event, Thread

from pyftpdlib.servers import ThreadedFTPServer

from .auth import StoreLimitlessAuthorizer
from .handler import StoreLimitlessHandler
from .public_config import PublicFTPConfig


class StoreLimitlessFTPServer(Thread):
    """Keep blocking FTP filesystem operations off other FTP clients' loops."""

    def __init__(self, loop: AbstractEventLoop, host: str = "0.0.0.0", port: int = 2121,
                 *, public_config: PublicFTPConfig | None = None) -> None:
        super().__init__(daemon=True, name="storelimitless-ftp")
        self.stopping = Event()

        handler_base = StoreLimitlessHandler
        if public_config is not None:
            from .public_tls import public_handler
            handler_base = public_handler(public_config)

        class Handler(handler_base):
            pass

        Handler.authorizer = StoreLimitlessAuthorizer()
        Handler.event_loop = loop
        Handler.stop_event = self.stopping
        self.server = ThreadedFTPServer((host, port), Handler)
        self.server.max_cons = 32
        self.server.max_cons_per_ip = 8

    def run(self) -> None:
        try:
            while not self.stopping.is_set():
                self.server.serve_forever(timeout=.25, blocking=False, handle_exit=False)
        finally:
            # Close the listener and client workers in the owning thread.
            self.server.close_all()

    def stop(self) -> None:
        self.stopping.set()
        if self.ident is None:
            self.server.close_all()
