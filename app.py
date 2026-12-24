import json
import os
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from html import escape
from decimal import Decimal, InvalidOperation

# Kalshi's dedicated production read host. Public market GETs need no API key.
API_BASE = "https://external-api-read.kalshi.com/trade-api/v2"

def get_open_markets():
    query = urllib.parse.urlencode({"limit": 50, "status": "open"})
    req = urllib.request.Request(
        API_BASE + "/markets?" + query,
        headers={"User-Agent": "Kalshi-Control-Center/1.0", "Accept": "application/json"}
    )
    with urllib.request.urlopen(req, timeout=15) as response:
        payload = json.loads(response.read().decode("utf-8"))
    return payload.get("markets", [])

def money(value):
    if value is None or value == "":
        return "—"
    try:
        return f"${Decimal(str(value)):.2f}"
    except (InvalidOperation, ValueError):
        return escape(str(value))

def market_row(market):
    ticker = escape(str(market.get("ticker", "")))
    title = escape(str(market.get("title") or market.get("subtitle") or "Untitled market"))
    yes_bid = money(market.get("yes_bid_dollars"))
    yes_ask = money(market.get("yes_ask_dollars"))
    last = money(market.get("last_price_dollars"))
    volume = escape(str(market.get("volume_fp") or market.get("volume") or "—"))
    return f"<tr><td><code>{ticker}</code></td><td>{title}</td><td>{yes_bid}</td><td>{yes_ask}</td><td>{last}</td><td>{volume}</td></tr>"

class Handler(BaseHTTPRequestHandler):
    def send(self, status, content, kind="text/html; charset=utf-8"):
        body = content.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/healthz":
            return self.send(200, '{"status":"ok"}', "application/json")
        if self.path not in ("/", "/index.html"):
            return self.send(404, "Not found")
        try:
            rows = get_open_markets()
            table = "".join(market_row(m) for m in rows)
            if not table:
                table = "<tr><td colspan='6'>Kalshi returned no open markets.</td></tr>"
            feed_note = f"Connected to Kalshi production public market data. {len(rows)} open markets returned."
            feed_class = "ok"
        except Exception as exc:
            # Do not leak request details or credentials to the browser.
            table = "<tr><td colspan='6'>Market feed temporarily unavailable. Refresh in a moment.</td></tr>"
            feed_note = "Kalshi public market feed unavailable. Check service logs."
            feed_class = "warn"
            print("market_feed_error", type(exc).__name__, str(exc)[:300])

        page = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'self'; style-src 'unsafe-inline'; script-src 'unsafe-inline';">
<title>Kalshi Control Center</title>
<style>
:root{{color-scheme:dark}} body{{font:16px system-ui,sans-serif;max-width:1100px;margin:28px auto;padding:0 16px;background:#0b1119;color:#eef2f7}}
.card{{background:#141f2c;border:1px solid #2c3c50;border-radius:14px;padding:18px;margin:16px 0;overflow:auto}}
.tag{{display:inline-block;padding:5px 10px;border-radius:8px;background:#194d3b;color:#b9f5d9;font-size:13px;font-weight:700}}
.warn{{background:#5a3b16;color:#ffe0a6}} table{{width:100%;border-collapse:collapse;min-width:760px}} td,th{{padding:11px 9px;border-bottom:1px solid #2c3c50;text-align:left;vertical-align:top}} th{{color:#9eb0c4;font-size:13px}}
small,.muted{{color:#aab7c6}} code{{font-size:12px;overflow-wrap:anywhere}} a{{color:#a9d3ff}}
h1{{font-size:28px}} h2{{font-size:19px}} .notice{{line-height:1.55}}
</style></head><body>
<h1>Kalshi Control Center</h1>
<div class="card">
<span class="tag">LIVE PUBLIC MARKET DATA</span>
<p class="notice">{escape(feed_note)}</p>
<p><strong>Trading: DISABLED.</strong> This version only reads publicly available market information. It cannot place real-money or demo orders.</p>
<p class="muted">No API key or private key is needed for this public market-data connection.</p>
</div>
<div class="card"><h2>Open Kalshi markets</h2>
<table><thead><tr><th>Ticker</th><th>Market</th><th>YES bid</th><th>YES ask</th><th>Last price</th><th>Volume</th></tr></thead>
<tbody>{table}</tbody></table>
<p><small>Data is refreshed when this page loads and automatically every 60 seconds. Prices are exchange-reported values, not recommendations.</small></p></div>
<div class="card"><h2>Next build stages</h2>
<p class="notice">1. Add transparent signal calculations with their inputs and reasons. 2. Connect the local paper-trading ledger and enforce the 50¢ per-trade and $2 daily-loss limits. 3. Add optional authenticated read-only account balance and positions after the private key is safely stored in Render.</p>
<p class="muted">Real-money order execution will remain disabled.</p></div>
<script>setTimeout(()=>location.reload(),60000)</script>
</body></html>"""
        self.send(200, page)

    def log_message(self, fmt, *args):
        print("http", self.address_string(), fmt % args)

if __name__ == "__main__":
    port = int(os.environ.get("PORT", "10000"))
    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()
