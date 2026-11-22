"""Discord-backed storage provider for chunk upload and retrieval."""

from __future__ import annotations

from asyncio import AbstractEventLoop, TimeoutError as AsyncTimeoutError, get_running_loop, run_coroutine_threadsafe, sleep, wrap_future
from traceback import format_exc

import discord
from aiohttp import ClientConnectionError, ClientPayloadError, ClientSession, ClientTimeout
from discord import Intents, Message, TextChannel
from discord.ext.commands import Bot

from core.data_center import ConfigMeta, DataCenter
from core.utils import sanitize_sensitive_urls, write_log
from core.utils.env import DISCORD_FILE_DUMP_ID, DISCORD_TOKEN
from core.utils.progress import Progress, ProgressStream


class Discord(DataCenter, metaclass=ConfigMeta):
    """Send and retrieve storage chunks through a configured Discord text channel."""

    NAME: str = "Discord"
    USES_CDN: bool = True
    MAX_PARALLEL_DOWNLOADS: int = 2
    MAX_PARALLEL_UPLOADS: int = 2
    TOKEN: str = DISCORD_TOKEN
    FILE_DUMP_ID: int = DISCORD_FILE_DUMP_ID
    FILE_DUMP: TextChannel
    LOOP: AbstractEventLoop
    startup_error: Exception | None = None
    INTENTS: Intents = Intents.default()
    INTENTS.messages = True
    INTENTS.message_content = True
    app: Bot = Bot(command_prefix="!", intents=INTENTS, help_command=None, heartbeat_timeout=36_000)
    ready: bool = False

    @staticmethod
    async def upload(chunk: bytes, filename: str, progress: Progress) -> tuple[str, str]:
        """Upload one chunk and return its message ID and attachment CDN URL together."""

        max_attempts: int = 5

        for attempt in range(1, max_attempts + 1):
            try:
                send_future = run_coroutine_threadsafe(
                    Discord.FILE_DUMP.send(file=discord.File(ProgressStream(chunk, progress), filename=filename)),
                    Discord.LOOP,
                )
                message: Message = await wrap_future(send_future)
                if not message.attachments:
                    raise OSError(f"Discord upload returned message {message.id} without an attachment")

                # Capture the URL from this exact successful send response. The
                # message ID remains the durable refresh key if Discord expires
                # this CDN URL later.
                return str(message.id), str(message.attachments[0].url)

            except (ClientPayloadError, ClientConnectionError, TimeoutError) as error:
                if attempt >= max_attempts:
                    raise

                write_log(
                    "WARNING",
                    Discord,
                    "UPLOAD",
                    "",
                    f"Transient Discord connection error uploading {filename} "
                    f"(attempt {attempt}/{max_attempts}): {error}",
                )

            except discord.HTTPException as error:
                if not 500 <= error.status < 600 or attempt >= max_attempts:
                    raise

                write_log(
                    "WARNING",
                    Discord,
                    "UPLOAD",
                    "",
                    f"Transient Discord HTTP {error.status} uploading {filename} (attempt {attempt}/{max_attempts})",
                )
            await sleep(min(2 ** (attempt - 1), 8))

        exit(0)  # do something i dont want the return type to be ``str | None`` i want ``str``

    @staticmethod
    async def _download_cdn_attachment(
            url: str,
            timeout: ClientTimeout,
            expected_size: int | None = None,
    ) -> tuple[bytes, str]:
        """Read an attachment directly from its CDN URL without contacting Discord's API."""

        async with ClientSession(timeout=timeout) as session:
            async with session.get(url) as response:
                if response.status != 200:
                    raise OSError(f"Discord CDN returned HTTP {response.status}")

                chunks: list[bytes] = []
                async for chunk in response.content.iter_chunked(1024 * 1024):
                    if chunk:
                        chunks.append(chunk)

                data = b"".join(chunks)
                if not data:
                    raise OSError("Discord CDN returned an empty attachment")
                if expected_size is not None and len(data) != expected_size:
                    raise OSError(
                        f"Discord CDN returned {len(data)} bytes; expected {expected_size}"
                    )

                return data, str(response.url)

    @staticmethod
    async def download_with_cdn(
            message_reference: str,
            cdn_url: str | None,
            expected_size: int | None = None,
    ) -> tuple[bytes, str | None]:
        """Try a cached CDN URL first, then refresh it through the Discord message API."""

        while not Discord.ready:
            await sleep(0.1)

        timeout = ClientTimeout(total=None, sock_connect=30, sock_read=120)

        # A previously cached CDN URL is the fast path. It avoids Discord API calls
        # entirely while the attachment URL remains valid.
        if cdn_url:
            try:
                return await Discord._download_cdn_attachment(cdn_url, timeout, expected_size)
            except (ClientPayloadError, ClientConnectionError, TimeoutError, OSError) as error:
                write_log(
                    "WARNING",
                    Discord,
                    "CDN CACHE",
                    "",
                    f"Cached CDN URL failed for message {message_reference}; refreshing from Discord: "
                    f"{sanitize_sensitive_urls(str(error))[:250]}",
                )

        last_error: Exception | None = None
        for attempt in range(1, 6):
            try:
                fetch_future = run_coroutine_threadsafe(
                    Discord.FILE_DUMP.fetch_message(int(message_reference)),
                    Discord.LOOP,
                )
                message: Message = await wrap_future(fetch_future)

                if not message.attachments:
                    raise OSError(f"No attachment found in Discord message {message_reference}")

                refreshed_url = message.attachments[0].url
                return await Discord._download_cdn_attachment(
                    refreshed_url,
                    timeout,
                    expected_size,
                )

            except (ClientPayloadError, ClientConnectionError, TimeoutError, OSError, discord.HTTPException) as error:
                last_error = error
                if attempt == 5:
                    break

                write_log(
                    "WARNING",
                    Discord,
                    "STREAM",
                    "",
                    f"Discord message/CDN read failed for message {message_reference} "
                    f"(attempt {attempt}/5): {sanitize_sensitive_urls(str(error))[:250]}",
                )
                await sleep(min(2 ** (attempt - 1), 8))

        raise OSError(
            f"Could not retrieve Discord attachment for message {message_reference} after 5 attempts"
        ) from last_error

    @staticmethod
    async def download(flink: str) -> bytes:
        """Compatibility wrapper for callers that only need the attachment bytes."""

        data, _ = await Discord.download_with_cdn(flink, None)
        return data

    @staticmethod
    @app.event
    async def on_ready() -> None:
        """Resolve the dump channel and mark Discord ready only after initialization succeeds."""

        try:
            Discord.LOOP = get_running_loop()
            channel = Discord.app.get_channel(Discord.FILE_DUMP_ID)

            if channel is None:
                channel = await Discord.app.fetch_channel(Discord.FILE_DUMP_ID)

            if not isinstance(channel, TextChannel):
                raise RuntimeError(f"Configured dump channel {Discord.FILE_DUMP_ID} is not a text channel")

            Discord.FILE_DUMP = channel
            current_user = Discord.app.user
            identity: str = str(current_user) if current_user is not None else "unknown"
            write_log("INFO", Discord, "INIT", identity, f"FILE_DUMP channel initialized: {Discord.FILE_DUMP.name} (id={Discord.FILE_DUMP.id}).")
            write_log("INFO", Discord, "INIT", identity, f"Bot online and ready (id={current_user.id if current_user is not None else 'unknown'}).")
            Discord.ready = True
            Discord.startup_error = None

        except Exception as error:
            Discord.startup_error = error
            write_log("ERROR", Discord, "INIT", "", f"Initialization failure: {error}\n{format_exc()}")

    @staticmethod
    def main() -> None:
        """Run the Discord client in the calling worker thread."""

        try:
            write_log("INFO", Discord, "MAIN", "", "Starting Store Limitless Bot...")
            # Let discord.py messages propagate to the application's file logger.
            # Its default setup installs a console StreamHandler, which we don't want.
            Discord.app.run(Discord.TOKEN, log_handler=None)

        except Exception as error:
            Discord.startup_error = error
            write_log("ERROR", Discord, "MAIN", "", f"Critical startup failure: {error}\n{format_exc()}")
            raise

    @staticmethod
    async def shutdown() -> None:
        """Close the Discord client on the event loop that owns the client."""

        try:
            if Discord.app.is_closed():
                return

            loop: AbstractEventLoop | None = getattr(Discord, "LOOP", None)

            if loop is not None and loop.is_running():
                close_future = run_coroutine_threadsafe(Discord.app.close(), loop)
                await wrap_future(close_future)

            elif loop is None:
                write_log("WARNING", Discord, "SHUTDOWN", "", "Discord never initialized; no client loop to close.")

            else:
                write_log("WARNING", Discord, "SHUTDOWN", "", "Discord event loop is already stopped.")

            write_log("INFO", Discord, "SHUTDOWN", "", "Discord client stopped.")

        except Exception as error:
            write_log("ERROR", Discord, "SHUTDOWN", "", f"Shutdown failure: {error}\n{format_exc()}")
            raise
