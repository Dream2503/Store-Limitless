from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, patch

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


if __name__ == "__main__":
    unittest.main()
