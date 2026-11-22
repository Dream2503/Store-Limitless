from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, patch

from backend.database.models.file import File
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


if __name__ == "__main__":
    unittest.main()
