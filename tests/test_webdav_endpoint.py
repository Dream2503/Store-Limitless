"""Offline regression tests for the public WebDAV startup selection."""
from email.message import Message
from unittest import TestCase
from unittest.mock import patch
from urllib.error import URLError

from core.webdav_endpoint import dav_address, probe_webdav, select_cloud_webdav

TUNNEL = "https://current-example.trycloudflare.com"
STABLE = "https://webdav.storelimitless.workers.dev"


def headers(**values):
    result = Message()
    for name, value in values.items():
        result[name.replace("_", "-")] = value
    return result


def dav_options(upstream=TUNNEL):
    return 200, headers(DAV="1", X_StoreLimitless_WebDAV_Upstream=upstream)


def auth_challenge():
    return 401, headers(WWW_Authenticate='Basic realm="StoreLimitless WebDAV"')


class WebDAVEndpointTests(TestCase):
    @patch("core.webdav_endpoint._request")
    def test_direct_handshake(self, request):
        request.side_effect = [dav_options(), auth_challenge()]
        origin, _, ready = select_cloud_webdav(TUNNEL + "/")
        self.assertEqual(origin, STABLE)
        self.assertTrue(ready)
        self.assertEqual(request.call_args_list[0].args, (STABLE + "/", "OPTIONS"))
        self.assertEqual(request.call_args_list[1].args, (STABLE + "/", "PROPFIND"))
        self.assertEqual(request.call_count, 2)

    @patch("core.webdav_endpoint._request")
    def test_failed_probe_reports_stable_endpoint_unverified(self, request):
        for code in (308, 204, 403):
            request.reset_mock()
            request.return_value = (code, headers())
            origin, reason, ready = select_cloud_webdav(TUNNEL)
            self.assertEqual(origin, STABLE)
            self.assertFalse(ready)
            self.assertIn(f"OPTIONS HTTP {code}", reason)
            request.assert_called_once_with(STABLE + "/", "OPTIONS")

    @patch("core.webdav_endpoint._request")
    def test_wrong_upstream(self, request):
        request.return_value = dav_options("https://wrong.trycloudflare.com")
        ready, reason = probe_webdav(TUNNEL, TUNNEL)
        self.assertFalse(ready)
        self.assertIn("current backend", reason)

    @patch("core.webdav_endpoint._request")
    def test_options_is_not_enough(self, request):
        request.side_effect = [dav_options(), (405, headers())]
        self.assertFalse(probe_webdav(TUNNEL, TUNNEL)[0])

    @patch("core.webdav_endpoint._request")
    def test_no_dav_header(self, request):
        request.return_value = (200, headers())
        self.assertFalse(probe_webdav(TUNNEL, TUNNEL)[0])

    @patch("core.webdav_endpoint._request")
    def test_network_failure_direct_endpoint(self, request):
        request.side_effect = URLError("offline")
        origin, _, ready = select_cloud_webdav(TUNNEL)
        self.assertEqual(origin, STABLE)
        self.assertFalse(ready)


    def test_discovery_uses_validated_api_origin(self):
        self.assertEqual(dav_address({"api_url": TUNNEL}), "davs://current-example.trycloudflare.com/webdav/")
        self.assertEqual(dav_address({"api_url": TUNNEL, "gnome_dav_url": "davs://untrusted.example/"}), "davs://current-example.trycloudflare.com/webdav/")

    def test_discovery_rejects_invalid_tunnels(self):
        for value in ("http://current-example.trycloudflare.com", "https://evil.example", "https://user@current-example.trycloudflare.com", TUNNEL + ":443", TUNNEL + "/other", TUNNEL + "?x=1", TUNNEL + ".evil.example"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                dav_address({"api_url": value})
        with self.assertRaises(ValueError):
            dav_address({})
