import unittest
from unittest.mock import patch, Mock
import json
import app

class KalshiDemoMonitorTests(unittest.TestCase):
    def test_reads_use_demo_read_host(self):
        self.assertEqual(
            app.HOST,
            "https://external-api-read.demo.kalshi.co/trade-api/v2"
        )
        self.assertNotIn("kalshi.com", app.HOST)

    @patch("app.urllib.request.urlopen")
    def test_markets_requests_open_demo_markets(self, mocked_urlopen):
        response = Mock()
        response.read.return_value = json.dumps({"markets": [{"ticker": "TEST"}]}).encode()
        mocked_urlopen.return_value.__enter__.return_value = response
        rows = app.markets()
        self.assertEqual(rows[0]["ticker"], "TEST")
        request = mocked_urlopen.call_args.args[0]
        self.assertTrue(request.full_url.startswith(app.HOST + "/markets?"))
        self.assertIn("status=open", request.full_url)

    def test_no_order_submission_routes_are_implemented(self):
        handler_source = open("app.py", encoding="utf-8").read()
        self.assertNotIn("create_order", handler_source.lower())
        self.assertNotIn("portfolio/events/orders", handler_source.lower())
        self.assertNotIn("external-api.kalshi.com", handler_source)

if __name__ == "__main__":
    unittest.main()
