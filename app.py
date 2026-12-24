import json
import os
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from html import escape

HOST = "https://external-api-read.demo.kalshi.co/trade-api/v2"

def markets():
    req = urllib.request.Request(
        HOST + "/markets?limit=20&status=open",
        headers={"User-Agent": "Kalshi-Demo-Monitor/1.0"}
    )
    with urllib.request.urlopen(req, timeout=10) as response:
        payload = json.loads(response.read().decode("utf-8"))
    return payload.get("markets", [])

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
            rows = markets()
            items = []
            for market in rows:
                ticker = escape(str(market.get("ticker", "")))
                title = escape(str(market.get("title", market.get("subtitle", "Untitled market"))))
                status = escape(str(market.get("status", "unknown")))
                items.append(f"<tr><td>{ticker}</td><td>{title}</td><td>{status}</td></tr>")
            table = "".join(items) or "<tr><td colspan='3'>No open demo markets returned.</td></tr>"
            feed_note = "Demo market feed connected."
        except Exception as exc:
            table = "<tr><td colspan='3'>Market feed unavailable. Check service logs.</td></tr>"
            feed_note = "Demo market feed unavailable."
        page = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'self'; style-src 'unsafe-inline'; script-src 'unsafe-inline';">
<title>Kalshi Demo Monitor</title>
<style>
body{{font:16px system-ui,sans-serif;max-width:1000px;margin:36px auto;padding:0 16px;background:#101722;color:#eef2f7}}
.card{{background:#1a2635;border:1px solid #344357;border-radius:12px;padding:18px;margin:16px 0}}
.tag{{display:inline-block;padding:4px 9px;border-radius:8px;background:#194d3b;color:#b9f5d9}}
.warn{{background:#5a3b16;color:#ffe0a6}} table{{width:100%;border-collapse:collapse}} td,th{{padding:10px;border-bottom:1px solid #344357;text-align:left}}
small{{color:#aab7c6}} a{{color:#a9d3ff}}
</style></head><body>
<h1>Kalshi Demo Monitor</h1>
<div class="card"><span class="tag">DEMO ENVIRONMENT</span>
<p>{escape(feed_note)}</p><p><strong>Automation: OFF</strong> — this deployment is a read-only market monitor. It cannot submit real or demo orders.</p>
<p class="warn tag">No live trading credentials or order permissions are configured.</p>
</div>
<div class="card"><h2>Open demo markets</h2><table><thead><tr><th>Ticker</th><th>Market</th><th>Status</th></tr></thead><tbody>{table}</tbody></table>
<p><small>Market data is refreshed when this page is reloaded. Demo data may differ from live markets.</small></p></div>
<p><small>Safety default: no order-placement code, no production API host, and no private key stored in this application.</small></p>
<script>setTimeout(()=>location.reload(),60000)</script>
</body></html>"""
        self.send(200, page)

    def log_message(self, fmt, *args):
        print("http", self.address_string(), fmt % args)

if __name__ == "__main__":
    port = int(os.environ.get("PORT", "10000"))
    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()
