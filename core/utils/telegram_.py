"""Telegram-backed storage provider for chunk upload and retrieval."""

from __future__ import annotations

from asyncio import sleep
from typing import cast

from telethon import TelegramClient
from telethon.errors import RPCError
from telethon.tl.custom.message import Message

from core.config import TELEGRAM_SESSION
from core.data_center import ConfigMeta, DataCenter
from core.utils import write_log
from core.utils.env import TELEGRAM_API_HASH, TELEGRAM_API_ID, TELEGRAM_FILE_DUMP_ID, TELEGRAM_TOKEN
from core.utils.progress import Progress


class Telegram(DataCenter, metaclass=ConfigMeta):
    """Store file chunks as Telegram documents in the configured dump chat."""

    NAME: str = "Telegram"
    USES_CDN: bool = False
    MAX_PARALLEL_DOWNLOADS: int = 8
    MAX_PARALLEL_UPLOADS: int = 8
    API_ID: int = TELEGRAM_API_ID
    API_HASH: str = TELEGRAM_API_HASH
    TOKEN: str = TELEGRAM_TOKEN
    FILE_DUMP_ID: int = TELEGRAM_FILE_DUMP_ID
    FILE_DUMP: TelegramClient
    ready: bool = False

    @staticmethod
    async def upload(chunk: bytes, filename: str, progress: Progress) -> str:
        """Upload a chunk as a Telegram document and report transfer progress."""

        if not Telegram.ready:
            raise ConnectionError("Telegram storage is unavailable because its client is not connected")

        last: int = 0

        def progress_callback(current: int, total: int) -> None:
            """Accumulate newly uploaded bytes reported by Telethon."""

            nonlocal last
            progress.transfer += current - last
            last = current

        message: Message | None = cast("Message | None", await Telegram.FILE_DUMP.send_file(
            Telegram.FILE_DUMP_ID,
            chunk,
            file_name=filename,
            force_document=True,
            progress_callback=progress_callback,
        ))
        if message is None or message.document is None:
            raise OSError(f"Telegram upload failed for '{filename}'")

        return str(message.id)

    @staticmethod
    async def download(flink: str) -> bytes:
        """Download the document attached to a Telegram message ID, retrying RPC failures."""

        if not Telegram.ready:
            raise ConnectionError("Telegram storage is unavailable because its client is not connected")

        for attempt in range(5):
            try:
                message: Message | None = cast("Message | None", await Telegram.FILE_DUMP.get_messages(Telegram.FILE_DUMP_ID, ids=int(flink)))

                if message is None or message.media is None:
                    raise OSError(f"Telegram message not found: {flink}")

                data = await Telegram.FILE_DUMP.download_media(message, file=bytes)

                if not isinstance(data, bytes):
                    raise OSError(f"Telegram download failed: {flink}")

                return data

            except RPCError:
                if attempt == 4:
                    raise

                await sleep(1 << attempt)

        raise OSError(f"Telegram download failed: {flink}")

    @staticmethod
    async def main() -> None:
        """Connect the Telegram bot with retries without making app startup depend on Telegram."""
        Telegram.ready = False
        last_error: Exception | None = None

        # Colab and other hosted runtimes can have transient Telegram DC/network
        # failures. Telethon already retries an RPC internally; retry the complete
        # connection handshake a few times before leaving Telegram offline.
        for attempt in range(3):
            client: TelegramClient | None = None
            try:
                client = TelegramClient(str(TELEGRAM_SESSION), Telegram.API_ID, Telegram.API_HASH)
                Telegram.FILE_DUMP = client
                await client.start(bot_token=Telegram.TOKEN)
                me = await client.get_me()

                if me is None:
                    raise RuntimeError("Telegram returned no account identity after connecting")

                Telegram.ready = True
                write_log("INFO", Telegram, "INIT", me.username or str(me.id), f"Bot is online. Logged in (id={me.id})")
                return

            except Exception as error:
                last_error = error
                Telegram.ready = False
                if client is not None:
                    try:
                        await client.disconnect()
                    except Exception:
                        pass

                if attempt < 2:
                    delay = 2 ** (attempt + 1)
                    write_log(
                        "WARNING",
                        Telegram,
                        "INIT",
                        "",
                        f"Telegram connection attempt {attempt + 1}/3 failed: {type(error).__name__}: {error}. Retrying in {delay}s.",
                    )
                    await sleep(delay)

        # Telegram is an optional storage provider. A Telegram outage or a
        # blocked/unstable hosted network must not terminate the API, frontend,
        # Discord provider, or the entire PyInstaller process.
        write_log(
            "ERROR",
            Telegram,
            "INIT",
            "",
            "Telegram is offline; StoreLimitless will continue without Telegram storage. "
            f"Last connection error: {type(last_error).__name__}: {last_error}",
        )

    @staticmethod
    async def exit() -> None:
        """Disconnect Telegram if the client was constructed and log shutdown errors."""

        try:
            client: TelegramClient | None = getattr(Telegram, "FILE_DUMP", None)

            if client is not None:
                await client.disconnect()
            Telegram.ready = False

            # Telethon may already have removed the SQLite session during disconnect.
            # Shutdown should remain idempotent when the session file is absent.
            TELEGRAM_SESSION.unlink(missing_ok=True)

            write_log("INFO", Telegram, "SHUTDOWN", "", "Telegram client stopped.")

        except Exception as error:
            write_log("ERROR", Telegram, "SHUTDOWN", "", f"Shutdown failure: {error}")
