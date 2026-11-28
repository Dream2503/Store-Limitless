"""Public FTPS configuration checks, without a network listener or database."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from backend.ftp.public_config import PublicFTPConfig


class PublicFTPConfigTests(unittest.TestCase):
    def test_unconfigured_cloud_does_not_invent_a_public_url(self):
        self.assertIsNone(PublicFTPConfig.from_environment({}))

    def test_private_address_rejected(self):
        with patch("backend.ftp.public_config.getaddrinfo", return_value=[
            (2, 1, 6, "", ("192.168.1.6", 0))
        ]):
            with self.assertRaisesRegex(ValueError, "globally routable"):
                PublicFTPConfig.from_environment({"STORELIMITLESS_FTP_PUBLIC_HOST": "ftp.example.com"})

    def test_configured_host_and_passive_range(self):
        with tempfile.TemporaryDirectory() as root:
            cert = Path(root, "cert.pem")
            key = Path(root, "key.pem")
            cert.touch()
            key.touch()
            env = {
                "STORELIMITLESS_FTP_PUBLIC_HOST": "ftp.example.com",
                "STORELIMITLESS_FTP_TLS_CERT": str(cert),
                "STORELIMITLESS_FTP_TLS_KEY": str(key),
            }
            with patch("backend.ftp.public_config.getaddrinfo", return_value=[
                (2, 1, 6, "", ("8.8.8.8", 0))
            ]):
                config = PublicFTPConfig.from_environment(env)
                self.assertEqual(config.url, "ftpes://ftp.example.com:2121")
                self.assertEqual(list(config.passive_ports), list(range(50000, 50032)))
                with self.assertRaisesRegex(ValueError, "separate"):
                    PublicFTPConfig.from_environment(dict(env, STORELIMITLESS_FTP_PORT="50000"))
                with self.assertRaisesRegex(ValueError, "requires"):
                    PublicFTPConfig.from_environment(dict(env, STORELIMITLESS_FTP_TLS_KEY=""))


if __name__ == "__main__":
    unittest.main()
