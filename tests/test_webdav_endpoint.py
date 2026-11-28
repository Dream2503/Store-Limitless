"""Offline regression tests for the public WebDAV startup selection."""
from email.message import Message
from unittest import TestCase
from unittest.mock import patch
from urllib.error import URLError

from core.webdav_endpoint import probe_webdav, select_cloud_webdav

STABLE = "https://cdn-storelimitless.vercel.app"
TUNNEL = "https://current-example.trycloudflare.com"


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
    def test_stable_handshake(self, request):
        request.side_effect = [dav_options(), auth_challenge()]
        self.assertEqual(select_cloud_webdav(STABLE, TUNNEL)[0], STABLE)
        self.assertEqual(request.call_args_list[0].args, (STABLE + "/webdav/", "OPTIONS"))
        self.assertEqual(request.call_args_list[1].args, (STABLE + "/webdav/", "PROPFIND"))

    @patch("core.webdav_endpoint._request")
    def test_old_proxy_redirect_and_204(self, request):
        for code in (308, 204):
            request.side_effect = [(code, headers()), dav_options(), auth_challenge()]
            origin, reason, ready = select_cloud_webdav(STABLE, TUNNEL)
            self.assertEqual(origin, TUNNEL)
            self.assertTrue(ready)
            self.assertIn(f"OPTIONS HTTP {code}", reason)

    @patch("core.webdav_endpoint._request")
    def test_wrong_upstream(self, request):
        request.return_value = dav_options("https://wrong.trycloudflare.com")
        ready, reason = probe_webdav(STABLE, TUNNEL)
        self.assertFalse(ready)
        self.assertIn("current backend", reason)

    @patch("core.webdav_endpoint._request")
    def test_options_is_not_enough(self, request):
        request.side_effect = [dav_options(), (405, headers())]
        self.assertFalse(probe_webdav(STABLE, TUNNEL)[0])

    @patch("core.webdav_endpoint._request")
    def test_no_dav_header(self, request):
        request.return_value = (200, headers())
        self.assertFalse(probe_webdav(STABLE, TUNNEL)[0])

    @patch("core.webdav_endpoint._request")
    def test_network_failure_both_endpoints(self, request):
        request.side_effect = URLError("offline")
        origin, _, ready = select_cloud_webdav(STABLE, TUNNEL)
        self.assertEqual(origin, TUNNEL)
        self.assertFalse(ready)
