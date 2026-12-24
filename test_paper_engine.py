import tempfile
import unittest
from paper_engine import PaperEngine, PaperOrder

class PaperEngineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.NamedTemporaryFile(delete=False)
        self.engine = PaperEngine(self.tmp.name)
    def tearDown(self):
        import os
        os.unlink(self.tmp.name)
    def test_trade_cap(self):
        with self.assertRaises(ValueError):
            self.engine.place(PaperOrder("T", "yes", 51, 1))
    def test_duplicate_position(self):
        self.engine.place(PaperOrder("T", "yes", 25, 2))
        with self.assertRaises(ValueError):
            self.engine.place(PaperOrder("T", "no", 20, 1))
    def test_settlement(self):
        self.engine.place(PaperOrder("T", "yes", 25, 2))
        result = self.engine.settle("T", "yes")
        self.assertEqual(result["pnl_cents"], 150)
        self.assertFalse(result["real_order_sent"])
    def test_real_orders_never_enabled(self):
        self.assertFalse(self.engine.status()["real_trading_enabled"])

if __name__ == "__main__":
    unittest.main()
