import io
import unittest
import urllib.error
from email.message import Message
from unittest.mock import patch

import independent_btc


class JsonResponse:
    def __init__(self, payload):
        self.payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return self.payload


def http_error(status, retry_after=None):
    headers = Message()
    if retry_after is not None:
        headers["Retry-After"] = str(retry_after)
    return urllib.error.HTTPError(
        "https://example.test/data", status, "upstream error", headers,
        io.BytesIO(b"{}"),
    )


class IndependentBtcHttpRetryTests(unittest.TestCase):
    @patch("independent_btc.time.sleep")
    @patch("independent_btc.urllib.request.urlopen")
    def test_retries_rate_limit_then_returns_json(self, urlopen, sleep):
        urlopen.side_effect = [
            http_error(429, retry_after="3"),
            JsonResponse(b'{"ok": true}'),
        ]

        result = independent_btc._get_json("https://example.test/data")

        self.assertEqual(result, {"ok": True})
        self.assertEqual(urlopen.call_count, 2)
        sleep.assert_called_once_with(3.0)

    @patch("independent_btc.time.sleep")
    @patch("independent_btc.urllib.request.urlopen")
    def test_retries_gateway_unavailable(self, urlopen, sleep):
        urlopen.side_effect = [
            http_error(503),
            JsonResponse(b'{"available": true}'),
        ]

        result = independent_btc._get_json("https://example.test/data")

        self.assertEqual(result, {"available": True})
        self.assertEqual(urlopen.call_count, 2)
        sleep.assert_called_once_with(2.0)

    @patch("independent_btc.time.sleep")
    @patch("independent_btc.urllib.request.urlopen")
    def test_does_not_retry_non_transient_http_error(self, urlopen, sleep):
        urlopen.side_effect = http_error(400)

        with self.assertRaises(urllib.error.HTTPError):
            independent_btc._get_json("https://example.test/data")

        urlopen.assert_called_once()
        sleep.assert_not_called()

    @patch("independent_btc.time.sleep")
    @patch("independent_btc.urllib.request.urlopen")
    def test_stops_after_bounded_retry_attempts(self, urlopen, sleep):
        urlopen.side_effect = http_error(429)

        with self.assertRaises(urllib.error.HTTPError):
            independent_btc._get_json("https://example.test/data")

        self.assertEqual(urlopen.call_count, 4)
        self.assertEqual(sleep.call_count, 3)


if __name__ == "__main__":
    unittest.main()
