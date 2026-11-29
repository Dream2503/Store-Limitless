"""Discord-backed storage client for chunk upload and retrieval."""

from __future__ import annotations

from asyncio import AbstractEventLoop, TimeoutError as AsyncTimeoutError, get_running_loop, run_coroutine_threadsafe, sleep, wrap_future
from collections.abc import AsyncGenerator, Callable
from io import BytesIO
import re
from secrets import token_hex
from traceback import format_exc
from typing import ClassVar

import discord
from aiohttp import ClientConnectionError, ClientPayloadError, ClientSession, ClientTimeout, TCPConnector
from discord import Intents, Message, TextChannel
from discord.ext.commands import Bot

from core.storage import ConfigMeta, Storage
from core.utils import sanitize_sensitive_urls, write_log
from core.utils.env import DISCORD_FILE_DUMP_ID, DISCORD_TOKEN
from core.transfers.progress import Progress


class Discord(Storage, metaclass=ConfigMeta):
    """Send and retrieve storage chunks through a configured Discord text channel."""

    NAME: str = "Discord"
    # Start moderately high; tune further only after measuring real CDN throughput.
    MAX_PARALLEL_DOWNLOADS: int = 4
    MAX_PARALLEL_UPLOADS: int = 4
    CDN_CONNECTION_LIMIT: ClassVar[int] = 16
    CDN_CONNECTIONS_PER_HOST: ClassVar[int] = 8
    CDN_DNS_CACHE_TTL: ClassVar[int] = 300
    CDN_KEEPALIVE_TIMEOUT: ClassVar[int] = 45
    _cdn_session: ClassVar[ClientSession | None] = None
    _cdn_session_loop: ClassVar[AbstractEventLoop | None] = None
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

    @classmethod
    async def initialize_download_session(cls) -> None:
        """Create the reusable Discord CDN HTTP connection pool on the API event loop."""

        loop = get_running_loop()
        current = cls._cdn_session

        if current is not None and not current.closed:
            if cls._cdn_session_loop is not loop:
                raise RuntimeError("Discord CDN session is already bound to a different event loop")
            return

        connector = TCPConnector(
            limit=cls.CDN_CONNECTION_LIMIT,
            limit_per_host=cls.CDN_CONNECTIONS_PER_HOST,
            ttl_dns_cache=cls.CDN_DNS_CACHE_TTL,
            keepalive_timeout=cls.CDN_KEEPALIVE_TIMEOUT,
            enable_cleanup_closed=True,
        )
        cls._cdn_session = ClientSession(
            connector=connector,
            timeout=ClientTimeout(total=None, sock_connect=30, sock_read=120),
            trust_env=False,
        )
        cls._cdn_session_loop = loop
        write_log(
            "INFO",
            Discord,
            "CDN",
            "server",
            (
                "Initialized reusable CDN HTTP pool "
                f"connections={cls.CDN_CONNECTION_LIMIT} "
                f"per_host={cls.CDN_CONNECTIONS_PER_HOST} "
                f"dns_ttl={cls.CDN_DNS_CACHE_TTL}s"
            ),
        )

    @classmethod
    async def _get_download_session(cls) -> ClientSession:
        """Return the shared session, lazily initializing it for test/utility callers."""

        loop = get_running_loop()
        session = cls._cdn_session

        if session is None or session.closed:
            await cls.initialize_download_session()
            session = cls._cdn_session

        if session is None:
            raise RuntimeError("Discord CDN HTTP session could not be initialized")
        if cls._cdn_session_loop is not loop:
            raise RuntimeError("Discord CDN HTTP session cannot be shared across event loops")

        return session

    @classmethod
    async def close_download_session(cls) -> None:
        """Close the shared CDN connection pool during application shutdown."""

        session = cls._cdn_session
        session_loop = cls._cdn_session_loop
        cls._cdn_session = None
        cls._cdn_session_loop = None

        if session is not None and not session.closed:
            if session_loop is not get_running_loop():
                raise RuntimeError("Discord CDN HTTP session must be closed on its owning event loop")
            await session.close()

    @staticmethod
    async def upload(chunk: bytes, filename: str, progress: Progress) -> tuple[str, str]:
        """Upload with an opaque attachment name; return the durable message/URL pair."""

        # Each part gets an independent 192-bit random name. Do not expose the
        # original filename, extension, or part index in the Discord channel.
        # Keep the same opaque name across retries of this particular upload.
        attachment_name = f"{token_hex(24)}.bin"
        max_attempts: int = 5

        for attempt in range(1, max_attempts + 1):
            try:
                send_future = run_coroutine_threadsafe(
                    Discord.FILE_DUMP.send(file=discord.File(BytesIO(chunk), filename=attachment_name)),
                    Discord.LOOP,
                )
                message: Message = await wrap_future(send_future)
                if not message.attachments:
                    raise RuntimeError(f"Discord upload returned message {message.id} without an attachment")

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

        raise RuntimeError(f"Discord upload loop ended without a result for {filename}")

    @staticmethod
    async def _download_cdn_attachment(
            url: str,
            timeout: ClientTimeout,
            expected_size: int | None = None,
            *,
            on_request_started: Callable[[], None] | None = None,
            on_bytes_received: Callable[[int, int], None] | None = None,
    ) -> tuple[bytes, str]:
        """Read a complete attachment, optionally reporting network byte offsets."""

        session = await Discord._get_download_session()
        if on_request_started is not None:
            on_request_started()
        async with session.get(url, timeout=timeout) as response:
                if response.status != 200:
                    raise OSError(f"Discord CDN returned HTTP {response.status}")

                chunks: list[bytes] = []
                remote_offset = 0
                async for chunk in response.content.iter_chunked(256 * 1024):
                    if chunk:
                        if on_bytes_received is not None:
                            on_bytes_received(remote_offset, len(chunk))
                        remote_offset += len(chunk)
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
    async def stream_download_with_cdn(
            message_reference: str,
            cdn_url: str | None,
            expected_size: int,
            range_start: int = 0,
            range_end: int | None = None,
            *,
            refreshed_url: list[str] | None = None,
            on_request_started: Callable[[], None] | None = None,
            on_bytes_received: Callable[[int, int], None] | None = None,
    ) -> AsyncGenerator[bytes]:
        """Yield a requested attachment range as CDN response bytes arrive.

        A 206 response is validated against Content-Range. If the CDN ignores
        Range and sends 200, only requested bytes are yielded but all network
        bytes actually received are counted for diagnostics.
        """

        if expected_size <= 0:
            raise ValueError("Expected Discord attachment size must be positive")
        start = max(0, int(range_start))
        end = expected_size - 1 if range_end is None else min(int(range_end), expected_size - 1)
        if start > end:
            raise ValueError("Requested Discord attachment range is invalid")
        partial = start != 0 or end != expected_size - 1
        headers = {"Range": f"bytes={start}-{end}"} if partial else None
        requested_length = end - start + 1

        while not Discord.ready:
            await sleep(0.1)
        session = await Discord._get_download_session()
        timeout = ClientTimeout(total=None, sock_connect=30, sock_read=120)
        candidate_url = cdn_url
        last_error: Exception | None = None

        for attempt in range(5):
            if candidate_url is None:
                try:
                    fetch_future = run_coroutine_threadsafe(
                        Discord.FILE_DUMP.fetch_message(int(message_reference)),
                        Discord.LOOP,
                    )
                    message: Message = await wrap_future(fetch_future)
                    if not message.attachments:
                        raise OSError("Discord message has no attachment")
                    candidate_url = str(message.attachments[0].url)
                except Exception as error:
                    last_error = error
                    if attempt == 4:
                        break
                    await sleep(min(2 ** attempt, 8))
                    candidate_url = None
                    continue

            yielded = 0
            remote_offset = 0
            try:
                if on_request_started is not None:
                    on_request_started()
                async with session.get(candidate_url, timeout=timeout, headers=headers) as response:
                    if response.status not in {200, 206}:
                        raise OSError(f"Discord CDN returned HTTP {response.status}")
                    response_is_partial = response.status == 206
                    if response_is_partial:
                        match = re.fullmatch(
                            r"bytes (\d+)-(\d+)/(\d+|\*)",
                            response.headers.get("Content-Range", ""),
                        )
                        if (
                            match is None
                            or int(match.group(1)) != start
                            or int(match.group(2)) != end
                            or (match.group(3) != "*" and int(match.group(3)) != expected_size)
                        ):
                            raise OSError("Discord CDN returned an unexpected byte range")
                        remote_offset = start
                    else:
                        if response.content_length is not None and response.content_length != expected_size:
                            raise OSError("Discord CDN returned an unexpected attachment length")
                        remote_offset = 0

                    if refreshed_url is not None:
                        refreshed_url[:] = [str(response.url)]

                    async for remote_chunk in response.content.iter_chunked(256 * 1024):
                        if not remote_chunk:
                            continue
                        current_offset = remote_offset
                        remote_offset += len(remote_chunk)
                        if on_bytes_received is not None:
                            on_bytes_received(current_offset, len(remote_chunk))
                        if response_is_partial:
                            selected = remote_chunk
                        else:
                            overlap_start = max(start, current_offset)
                            overlap_end = min(end, remote_offset - 1)
                            selected = (
                                remote_chunk[overlap_start - current_offset:overlap_end - current_offset + 1]
                                if overlap_start <= overlap_end
                                else b""
                            )
                        if selected:
                            yielded += len(selected)
                            yield selected
                        if not response_is_partial and remote_offset > end:
                            break

                    if yielded != requested_length:
                        raise OSError(
                            f"Discord CDN streamed {yielded} requested bytes; expected {requested_length}"
                        )
                    return
            except Exception as error:
                if yielded:
                    raise OSError("Discord CDN stream failed after response bytes were emitted") from error
                last_error = error
                if attempt == 4:
                    break
                await sleep(min(2 ** attempt, 8))
                candidate_url = None

        raise OSError("Could not stream the Discord attachment after 5 attempts") from last_error

    @staticmethod
    async def download_with_cdn(
            message_reference: str,
            cdn_url: str | None,
            expected_size: int | None = None,
            *,
            on_request_started: Callable[[], None] | None = None,
            on_bytes_received: Callable[[int, int], None] | None = None,
    ) -> tuple[bytes, str | None]:
        """Try a cached CDN URL first, then refresh it through the Discord message API."""

        while not Discord.ready:
            await sleep(0.1)

        timeout = ClientTimeout(total=None, sock_connect=30, sock_read=120)

        # A previously cached CDN URL is the fast path. It avoids Discord API calls
        # entirely while the attachment URL remains valid.
        if cdn_url:
            try:
                return await Discord._download_cdn_attachment(
                    cdn_url,
                    timeout,
                    expected_size,
                    on_request_started=on_request_started,
                    on_bytes_received=on_bytes_received,
                )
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
                    on_request_started=on_request_started,
                    on_bytes_received=on_bytes_received,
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
