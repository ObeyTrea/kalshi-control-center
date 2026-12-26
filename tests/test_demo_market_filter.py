import json
import unittest
from urllib.parse import urlsplit, parse_qs

from kalshi_demo import KalshiDemoClient


class DemoMarketFilterTests(unittest.TestCase):
    def test_public_markets_can_filter_to_btc_15m_series(self):
        captured = {}

        class Response:
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def read(self):
                return json.dumps({"markets": [
                    {"ticker": "KXBTC15M-TEST-00", "status": "open"}
                ]}).encode()

        def opener(request, timeout):
            captured["url"] = request.full_url
            return Response()

        client = KalshiDemoClient(environ={}, opener=opener)
        markets = client.public_markets(limit=100, series_ticker="KXBTC15M")
        parsed = urlsplit(captured["url"])
        self.assertEqual(parsed.path, "/trade-api/v2/markets")
        self.assertEqual(parse_qs(parsed.query), {
            "limit": ["100"], "status": ["open"], "series_ticker": ["KXBTC15M"]
        })
        self.assertEqual(markets[0]["ticker"], "KXBTC15M-TEST-00")


if __name__ == "__main__":
    unittest.main()
