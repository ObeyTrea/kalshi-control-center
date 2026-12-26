import json
import unittest
from unittest.mock import Mock, patch
from urllib.parse import urlparse, parse_qs

import app


class KalshiReadOnlyMonitorTests(unittest.TestCase):
    def test_market_reads_use_production_read_only_host(self):
        self.assertEqual(
            app.API_BASE,
            "https://external-api-read.kalshi.com/trade-api/v2",
        )
        self.assertNotIn("external-api.kalshi.com", app.API_BASE)

    @patch("app.urllib.request.urlopen")
    def test_open_markets_requests_open_market_data(self, mocked_urlopen):
        response = Mock()
        response.read.return_value = json.dumps(
            {"markets": [{"ticker": "TEST"}]}
        ).encode("utf-8")
        mocked_urlopen.return_value.__enter__.return_value = response

        rows = app.get_open_markets()

        self.assertEqual(rows[0]["ticker"], "TEST")
        request = mocked_urlopen.call_args.args[0]
        parsed = urlparse(request.full_url)
        self.assertEqual(parsed.netloc, "external-api-read.kalshi.com")
        self.assertEqual(parsed.path, "/trade-api/v2/markets")
        self.assertEqual(parse_qs(parsed.query), {"limit": ["100"], "status": ["open"]})

    def test_no_order_submission_routes_or_real_order_calls(self):
        with open("app.py", encoding="utf-8") as source_file:
            handler_source = source_file.read().lower()
        self.assertIn("kalshidemoclient().create_order", handler_source)
        self.assertIn('self.path == "/api/demo/orders"', handler_source)
        self.assertNotIn("external-api.kalshi.com/trade-api/v2/portfolio/events/orders", handler_source)
        self.assertNotIn("external-api.kalshi.com", handler_source)
        self.assertIn("real-money trading: disabled.", handler_source)


if __name__ == "__main__":
    unittest.main()
