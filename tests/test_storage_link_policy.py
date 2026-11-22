from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from backend.database.models.file import File
from core.data_center import DataCenter
from core.utils.discord_ import Discord
from core.utils.progress import Progress, upload_growing_file
from core.utils.telegram_ import Telegram


class StorageLinkPolicyTests(unittest.IsolatedAsyncioTestCase):
    async def test_telegram_uses_message_ids_without_cdn_urls(self) -> None:
        self.assertFalse(Telegram.USES_CDN)

        with patch.object(Telegram, "download", new=AsyncMock(return_value=b"telegram")) as download:
            data, refreshed_cdn_url = await Telegram.download_with_cdn(
                "123456",
                "https://cdn.example.invalid/expired-attachment",
                expected_size=8,
            )

        self.assertEqual(data, b"telegram")
        self.assertIsNone(refreshed_cdn_url)
        download.assert_awaited_once_with("123456")

    async def test_telegram_file_reads_message_and_clears_legacy_cdn_fields(self) -> None:
        file = File(
            id=7,
            directory_id=1,
            name="sample.bin",
            type="application/octet-stream",
            size=8,
            data_center="Telegram",
            links=[("123456", "https://cdn.example.invalid/legacy-url")],
            username="test-user",
        )

        with (
            patch.object(File, "clear_cdn_links", new=AsyncMock()) as clear_cdn_links,
            patch.object(Telegram, "download", new=AsyncMock(return_value=b"telegram")) as download,
            patch.object(Telegram, "download_with_cdn", new=AsyncMock()) as download_with_cdn,
        ):
            data = await file.download_part(0, Telegram, expected_size=8)

        self.assertEqual(data, b"telegram")
        clear_cdn_links.assert_awaited_once_with()
        download.assert_awaited_once_with("123456")
        download_with_cdn.assert_not_awaited()

    async def test_discord_upload_returns_message_reference_and_latest_cdn_url(self) -> None:
        cdn_url = "https://cdn.discordapp.com/attachments/channel/123456/chunk.bin?ex=latest"
        message = SimpleNamespace(
            id=123456,
            attachments=[SimpleNamespace(url=cdn_url)],
        )

        with (
            patch.object(Discord, "FILE_DUMP", SimpleNamespace(send=lambda **kwargs: None), create=True),
            patch.object(Discord, "LOOP", object(), create=True),
            patch("core.utils.discord_.discord.File", return_value=object()),
            patch("core.utils.discord_.run_coroutine_threadsafe", return_value=object()),
            patch("core.utils.discord_.wrap_future", new=AsyncMock(return_value=message)),
        ):
            result = await Discord.upload(b"chunk-data", "sample.part001", Progress("sample", "Uploading", 10))

        self.assertEqual(result, ("123456", cdn_url))

    async def test_upload_growing_file_persists_discord_message_and_cdn_pairs_in_part_order(self) -> None:
        class DiscordUploadProvider:
            NAME = "Discord"
            USES_CDN = True
            MAX_SIZE = 4
            MAX_PARALLEL_UPLOADS = 2

            @staticmethod
            async def upload(chunk: bytes, filename: str, progress: Progress) -> tuple[str, str]:
                part_number = filename.rsplit("part", 1)[1]
                return (
                    f"message-{part_number}",
                    f"https://cdn.discordapp.com/attachments/{part_number}/chunk.bin?ex=current",
                )

        with tempfile.TemporaryDirectory() as directory:
            source_path = Path(directory) / "sample.bin"
            source_path.write_bytes(b"0123456789")
            file = File(
                directory_id=1,
                name="sample.bin",
                type="application/octet-stream",
                size=0,
                data_center="Discord",
                links=[],
                username="test-user",
            )

            with patch("core.utils.progress.write_log"):
                async for _ in upload_growing_file(
                    file,
                    source_path,
                    DiscordUploadProvider,
                    Progress("sample.bin", "Uploading", 10),
                ):
                    pass

        self.assertEqual(
            file.links,
            [
                ("message-001", "https://cdn.discordapp.com/attachments/001/chunk.bin?ex=current"),
                ("message-002", "https://cdn.discordapp.com/attachments/002/chunk.bin?ex=current"),
                ("message-003", "https://cdn.discordapp.com/attachments/003/chunk.bin?ex=current"),
            ],
        )
        self.assertEqual(file.size, 10)

    async def test_upload_growing_file_keeps_telegram_cdn_fields_null(self) -> None:
        class TelegramUploadProvider:
            NAME = "Telegram"
            USES_CDN = False
            MAX_SIZE = 4
            MAX_PARALLEL_UPLOADS = 2

            @staticmethod
            async def upload(chunk: bytes, filename: str, progress: Progress) -> str:
                part_number = filename.rsplit("part", 1)[1]
                return f"telegram-message-{part_number}"

        with tempfile.TemporaryDirectory() as directory:
            source_path = Path(directory) / "sample.bin"
            source_path.write_bytes(b"0123456789")
            file = File(
                directory_id=1,
                name="sample.bin",
                type="application/octet-stream",
                size=0,
                data_center="Telegram",
                links=[],
                username="test-user",
            )

            with patch("core.utils.progress.write_log"):
                async for _ in upload_growing_file(
                    file,
                    source_path,
                    TelegramUploadProvider,
                    Progress("sample.bin", "Uploading", 10),
                ):
                    pass

        self.assertEqual(
            file.links,
            [
                ("telegram-message-001", None),
                ("telegram-message-002", None),
                ("telegram-message-003", None),
            ],
        )




class DiscordCDNConnectionPoolTests(unittest.IsolatedAsyncioTestCase):
    async def asyncTearDown(self) -> None:
        await Discord.close_download_session()

    async def test_cdn_download_session_is_reused_with_bounded_pool(self) -> None:
        await Discord.initialize_download_session()
        first_session = Discord._cdn_session

        self.assertIsNotNone(first_session)
        assert first_session is not None
        connector = first_session.connector
        self.assertIsNotNone(connector)
        assert connector is not None
        self.assertEqual(connector.limit, 16)
        self.assertEqual(connector.limit_per_host, 8)

        await Discord.initialize_download_session()
        self.assertIs(Discord._cdn_session, first_session)
        self.assertFalse(first_session.closed)

    async def test_download_and_cache_limits_use_selected_performance_settings(self) -> None:
        self.assertEqual(Discord.MAX_PARALLEL_DOWNLOADS, 4)
        self.assertEqual(DataCenter.CACHE_LIMIT, 2 * 1024 * 1024 * 1024)


if __name__ == "__main__":
    unittest.main()
