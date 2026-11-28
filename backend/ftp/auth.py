"""FTP authentication and permission handling for StoreLimitless users."""

from asyncio import AbstractEventLoop
from threading import Event
from backend.ftp.bridge import wait_on_loop
from typing import Protocol

from pyftpdlib.authorizers import AuthenticationFailed, DummyAuthorizer

from backend.database.models import User
from backend.database.redis_server import Redis
from backend.server.security import verify_password
from core.storage import Database
from core.utils import write_log


class FTPAuthHandler(Protocol):
    """Expose the authentication state required from the FTP command handler."""

    event_loop: AbstractEventLoop
    store_limitless_user: User | None
    stop_event: Event


class StoreLimitlessAuthorizer(DummyAuthorizer):
    """Authenticate FTP users against StoreLimitless and define their FTP permissions."""

    def validate_authentication(self, username: str, password: str, handler: FTPAuthHandler) -> None:
        """Load the user on the application's event loop and verify the supplied password."""

        handler.store_limitless_user = None
        try:
            user: User | None = wait_on_loop(
                User.get_from_database(username), handler.event_loop, stop_event=handler.stop_event
            )
        except Exception as error:
            raise AuthenticationFailed("Authentication service unavailable.") from error

        if user is None or not verify_password(password, user.password):
            write_log("WARNING", Database, "FTP AUTH", username, "Authentication rejected")
            raise AuthenticationFailed("Authentication failed.")

        # FTP authentication is also a successful login event, so rebuild the
        # shared metadata cache only after the supplied password is verified.
        try:
            wait_on_loop(Redis.set(f"user:{user.username}", user), handler.event_loop,
                         stop_event=handler.stop_event)
        except Exception as error:
            raise AuthenticationFailed("Authentication service unavailable.") from error

        handler.store_limitless_user = user
        write_log("INFO", Database, "FTP AUTH", username, "Authentication successful")

    def get_home_dir(self, username: str) -> str:
        """Return the virtual root exposed to an authenticated FTP user."""

        return "/"

    def has_perm(self, username: str, perm: str, path: str | None = None) -> bool:
        """Check whether the requested FTP permission is supported."""

        return perm in {"e", "l", "r", "d", "f", "m", "w"}

    def get_msg_login(self, username: str) -> str:
        """Return the successful-login message sent to the FTP client."""

        return "Login successful."

    def get_msg_quit(self, username: str) -> str:
        """Return the logout message sent to the FTP client."""

        return "Goodbye."

    def get_perms(self, username: str) -> str:
        """Return the supported FTP permission letters."""

        return "elrdfmw"
