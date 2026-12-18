
from __future__ import annotations

import argparse
import datetime as dt
import http.server
import json
import re
import sqlite3
import threading
import tempfile
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


# ---------------------------------------------------------------------------
# Base62 Encoding & Validation Helpers
# ---------------------------------------------------------------------------

BASE62_ALPHABET = "0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"
ALIAS_RE = re.compile(r"^[A-Za-z0-9_-]{3,32}$")
RESERVED_CODES = {"api", "health", "favicon.ico"}


def encode_base62(num: int) -> str:
    """Convert a positive integer ID into a compact Base62 string."""
    if num <= 0:
        return BASE62_ALPHABET[0]
    chars: List[str] = []
    base = len(BASE62_ALPHABET)
    while num > 0:
        num, rem = divmod(num, base)
        chars.append(BASE62_ALPHABET[rem])
    return "".join(reversed(chars))


def validate_url(raw_url: str) -> str:
    """Ensure the URL uses http/https and has a valid host."""
    url = raw_url.strip()
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError("URL must start with http:// or https:// and include a valid domain.")
    return url


def validate_alias(alias: str) -> str:
    cleaned = alias.strip()
    if cleaned.lower() in RESERVED_CODES:
        raise ValueError(f"Alias '{cleaned}' is reserved.")
    if not ALIAS_RE.match(cleaned):
        raise ValueError("Custom alias must be 3-32 characters (letters, numbers, - or _).")
    return cleaned


# ---------------------------------------------------------------------------
# SQLite Storage Layer
# ---------------------------------------------------------------------------

class URLStore:
    """Thread-safe SQLite store for shortened URLs and click analytics."""

    def __init__(self, db_path: Path | str) -> None:
        self.db_path = str(db_path)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock, self._conn:
            self._conn.execute("PRAGMA foreign_keys = ON")
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS links (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    code TEXT UNIQUE NOT NULL,
                    target_url TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS clicks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    link_id INTEGER NOT NULL,
                    clicked_at TEXT NOT NULL,
                    referrer TEXT NOT NULL,
                    user_agent TEXT NOT NULL,
                    FOREIGN KEY(link_id) REFERENCES links(id) ON DELETE CASCADE
                )
                """
            )
            self._conn.execute("CREATE INDEX IF NOT EXISTS idx_links_code ON links(code)")
            self._conn.execute("CREATE INDEX IF NOT EXISTS idx_clicks_link ON clicks(link_id)")

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def create_link(self, target_url: str, custom_alias: Optional[str] = None) -> Dict[str, Any]:
        url = validate_url(target_url)
        now_iso = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")

        with self._lock, self._conn:
            if custom_alias:
                code = validate_alias(custom_alias)
                try:
                    cur = self._conn.execute(
                        "INSERT INTO links (code, target_url, created_at) VALUES (?, ?, ?)",
                        (code, url, now_iso),
                    )
                    link_id = int(cur.lastrowid)
                except sqlite3.IntegrityError as exc:
                    raise ValueError(f"Alias '{code}' is already in use.") from exc
            else:
                # Insert placeholder, then compute Base62 from auto-increment ID (+ offset for 4-char codes)
                cur = self._conn.execute(
                    "INSERT INTO links (code, target_url, created_at) VALUES (?, ?, ?)",
                    ("__pending__", url, now_iso),
                )
                link_id = int(cur.lastrowid)
                code = encode_base62(link_id + 238328)  # 62^3 -> clean 4-char codes
                while self._conn.execute("SELECT 1 FROM links WHERE code = ?", (code,)).fetchone():
                    code = encode_base62(link_id + 238328 + 1)
                self._conn.execute("UPDATE links SET code = ? WHERE id = ?", (code, link_id))

        return {
            "id": link_id,
            "code": code,
            "target_url": url,
            "created_at": now_iso,
            "clicks": 0,
        }

    def resolve_and_log_click(self, code: str, referrer: str, user_agent: str) -> Optional[str]:
        """Look up target_url for `code`, record click metadata, and return target_url."""
        now_iso = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
        clean_ref = referrer.strip() or "Direct"
        clean_ua = (user_agent.strip() or "Unknown")[:180]

        with self._lock, self._conn:
            row = self._conn.execute(
                "SELECT id, target_url FROM links WHERE code = ?", (code,)
            ).fetchone()
            if not row:
                return None
            self._conn.execute(
                "INSERT INTO clicks (link_id, clicked_at, referrer, user_agent) VALUES (?, ?, ?, ?)",
                (row["id"], now_iso, clean_ref, clean_ua),
            )
            return str(row["target_url"])

    def list_links(self) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT l.id, l.code, l.target_url, l.created_at,
                       COUNT(c.id) AS clicks
                FROM links l
                LEFT JOIN clicks c ON c.link_id = l.id
                GROUP BY l.id
                ORDER BY l.id DESC
                """
            ).fetchall()
        return [dict(r) for r in rows]

    def get_stats(self, code: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            link = self._conn.execute(
                "SELECT id, code, target_url, created_at FROM links WHERE code = ?", (code,)
            ).fetchone()
            if not link:
                return None

            total = self._conn.execute(
                "SELECT COUNT(*) FROM clicks WHERE link_id = ?", (link["id"],)
            ).fetchone()[0]

            top_refs = self._conn.execute(
                """
                SELECT referrer, COUNT(*) AS count
                FROM clicks
                WHERE link_id = ?
                GROUP BY referrer
                ORDER BY count DESC
                LIMIT 5
                """,
                (link["id"],),
            ).fetchall()

            daily = self._conn.execute(
                """
                SELECT SUBSTR(clicked_at, 1, 10) AS day, COUNT(*) AS count
                FROM clicks
                WHERE link_id = ?
                GROUP BY day
                ORDER BY day ASC
                LIMIT 14
                """,
                (link["id"],),
            ).fetchall()

            recent = self._conn.execute(
                """
                SELECT clicked_at, referrer, user_agent
                FROM clicks
                WHERE link_id = ?
                ORDER BY id DESC
                LIMIT 10
                """,
                (link["id"],),
            ).fetchall()

        return {
            "code": link["code"],
            "target_url": link["target_url"],
            "created_at": link["created_at"],
            "total_clicks": int(total),
            "top_referrers": [dict(r) for r in top_refs],
            "daily_clicks": [dict(r) for r in daily],
            "recent_clicks": [dict(r) for r in recent],
        }

    def delete_link(self, code: str) -> bool:
        with self._lock, self._conn:
            cur = self._conn.execute("DELETE FROM links WHERE code = ?", (code,))
            return cur.rowcount > 0


# ---------------------------------------------------------------------------
# Embedded Dashboard UI (served at GET /)
# ---------------------------------------------------------------------------

DASHBOARD_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>ShortPulse — URL Shortener &amp; Click Analytics</title>
<style>
  :root { --bg:#0b1120; --card:#111827; --border:#1f2937; --text:#e2e8f0; --muted:#94a3b8; --accent:#6366f1; --ok:#10b981; --danger:#ef4444; }
  * { box-sizing: border-box; }
  body { margin:0; font-family:-apple-system,BlinkMacSystemFont,'Inter',sans-serif; background:var(--bg); color:var(--text); padding:24px 16px; }
  .wrap { max-width:960px; margin:0 auto; }
  h1 { margin:0 0 4px; font-size:24px; }
  .sub { color:var(--muted); font-size:13px; margin-bottom:20px; }
  .card { background:var(--card); border:1px solid var(--border); border-radius:12px; padding:18px; margin-bottom:18px; }
  .row { display:flex; flex-wrap:wrap; gap:10px; }
  input { background:#0f172a; border:1px solid #334155; color:#fff; border-radius:8px; padding:10px 12px; font-size:14px; }
  input[name="url"] { flex:2 1 280px; }
  input[name="alias"] { flex:1 1 140px; }
  button { background:var(--accent); color:#fff; border:none; border-radius:8px; padding:10px 16px; font-size:14px; font-weight:600; cursor:pointer; }
  button:hover { filter:brightness(1.1); }
  button.sec { background:#1e293b; color:#cbd5e1; padding:6px 10px; font-size:12px; }
  button.del { background:rgba(239,68,68,.15); color:#fca5a5; padding:6px 10px; font-size:12px; }
  .msg { margin-top:10px; font-size:13px; min-height:18px; }
  table { width:100%; border-collapse:collapse; font-size:13px; }
  th, td { text-align:left; padding:10px 8px; border-bottom:1px solid var(--border); }
  th { color:var(--muted); font-weight:600; }
  a { color:#818cf8; text-decoration:none; }
  a:hover { text-decoration:underline; }
  .pill { display:inline-block; background:rgba(16,185,129,.15); color:#34d399; padding:2px 8px; border-radius:999px; font-weight:600; }
  .grid { display:grid; grid-template-columns:repeat(auto-fit,minmax(220px,1fr)); gap:12px; margin-top:12px; }
  .mini { background:#0f172a; border:1px solid var(--border); border-radius:8px; padding:12px; }
  .mini h4 { margin:0 0 8px; font-size:12px; text-transform:uppercase; color:var(--muted); }
</style>
</head>
<body>
<div class="wrap">
  <h1>ShortPulse</h1>
  <div class="sub">URL Shortener with Real-Time Click Analytics (Python + SQLite)</div>

  <div class="card">
    <form id="shorten-form" class="row">
      <input name="url" type="url" required placeholder="https://example.com/very/long/article-link" />
      <input name="alias" type="text" placeholder="Optional alias (e.g. my-cv)" />
      <button type="submit">Shorten URL</button>
    </form>
    <div id="status-msg" class="msg"></div>
  </div>

  <div class="card">
    <h3 style="margin:0 0 12px;font-size:15px;">Your Short Links</h3>
    <div style="overflow-x:auto;">
      <table>
        <thead><tr><th>Short Link</th><th>Destination</th><th>Clicks</th><th>Actions</th></tr></thead>
        <tbody id="links-body"><tr><td colspan="4" style="color:var(--muted);">Loading...</td></tr></tbody>
      </table>
    </div>
  </div>

  <div id="stats-card" class="card" style="display:none;">
    <div style="display:flex;justify-content:space-between;align-items:center;">
      <h3 id="stats-title" style="margin:0;font-size:15px;">Analytics</h3>
      <button type="button" class="sec" onclick="document.getElementById('stats-card').style.display='none'">Close</button>
    </div>
    <div id="stats-content" class="grid"></div>
  </div>
</div>

<script>
async function loadLinks() {
  const res = await fetch('/api/links');
  const data = await res.json();
  const tbody = document.getElementById('links-body');
  if (!data.links.length) {
    tbody.innerHTML = '<tr><td colspan="4" style="color:var(--muted);">No links yet. Create one above!</td></tr>';
    return;
  }
  tbody.innerHTML = data.links.map(l => {
    const shortUrl = `${window.location.origin}/${l.code}`;
    return `<tr>
      <td><a href="/${l.code}" target="_blank" rel="noopener">${shortUrl}</a></td>
      <td style="max-width:300px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${l.target_url}</td>
      <td><span class="pill">${l.clicks}</span></td>
      <td>
        <button class="sec" onclick="copyLink('${l.code}', this)">Copy</button>
        <button class="sec" onclick="viewStats('${l.code}')">Stats</button>
        <button class="del" onclick="deleteLink('${l.code}')">Delete</button>
      </td>
    </tr>`;
  }).join('');
}

async function copyLink(code, btn) {
  const shortUrl = `${window.location.origin}/${code}`;
  try {
    await navigator.clipboard.writeText(shortUrl);
  } catch {
    const ta = document.createElement('textarea');
    ta.value = shortUrl;
    document.body.appendChild(ta);
    ta.select();
    document.execCommand('copy');
    ta.remove();
  }
  const orig = btn.textContent;
  btn.textContent = 'Copied!';
  setTimeout(() => { btn.textContent = orig; }, 1500);
}

async function viewStats(code) {
  const res = await fetch(`/api/stats/${encodeURIComponent(code)}`);
  if (!res.ok) return;
  const s = await res.json();
  document.getElementById('stats-card').style.display = 'block';
  document.getElementById('stats-title').textContent = `Analytics for /${s.code} (${s.total_clicks} total clicks)`;
  const refs = s.top_referrers.length
    ? s.top_referrers.map(r => `<div>${r.referrer}: <strong>${r.count}</strong></div>`).join('')
    : '<div style="color:var(--muted);">No clicks yet</div>';
  const days = s.daily_clicks.length
    ? s.daily_clicks.map(d => `<div>${d.day}: <strong>${d.count}</strong></div>`).join('')
    : '<div style="color:var(--muted);">No clicks yet</div>';
  const recent = s.recent_clicks.length
    ? s.recent_clicks.slice(0, 5).map(c => `<div style="font-size:12px;margin-bottom:4px;">${c.clicked_at} · ${c.referrer}</div>`).join('')
    : '<div style="color:var(--muted);">No clicks yet</div>';
  document.getElementById('stats-content').innerHTML = `
    <div class="mini"><h4>Top Referrers</h4>${refs}</div>
    <div class="mini"><h4>Clicks by Day</h4>${days}</div>
    <div class="mini"><h4>Recent Activity</h4>${recent}</div>`;
}

async function deleteLink(code) {
  await fetch(`/api/links/${encodeURIComponent(code)}`, { method: 'DELETE' });
  document.getElementById('stats-card').style.display = 'none';
  loadLinks();
}

document.getElementById('shorten-form').addEventListener('submit', async (e) => {
  e.preventDefault();
  const fd = new FormData(e.target);
  const msg = document.getElementById('status-msg');
  const res = await fetch('/api/shorten', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ url: fd.get('url'), alias: fd.get('alias') || undefined })
  });
  const body = await res.json();
  if (!res.ok) {
    msg.style.color = '#fca5a5';
    msg.textContent = body.error || 'Could not shorten URL.';
    return;
  }
  msg.style.color = '#34d399';
  msg.textContent = `Created: ${window.location.origin}/${body.code}`;
  e.target.reset();
  loadLinks();
});

loadLinks();
</script>
</body>
</html>
"""


# ---------------------------------------------------------------------------
# HTTP Server & Routing
# ---------------------------------------------------------------------------

def make_handler(store: URLStore):
    class ShortPulseHandler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            # Suppress noisy default stderr logs during tests; override if verbose needed
            if getattr(self.server, "verbose", True):
                super().log_message(format, *args)

        def _send_json(self, payload: Dict[str, Any], status: int = 200) -> None:
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _send_html(self, content: str, status: int = 200) -> None:
            raw = content.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:  # noqa: N802
            path = urllib.parse.urlparse(self.path).path

            if path == "/":
                self._send_html(DASHBOARD_HTML)
                return

            if path == "/api/links":
                self._send_json({"links": store.list_links()})
                return

            if path.startswith("/api/stats/"):
                code = path.removeprefix("/api/stats/").strip("/")
                stats = store.get_stats(code)
                if not stats:
                    self._send_json({"error": "Short link not found."}, status=404)
                    return
                self._send_json(stats)
                return

            # Redirect route: GET /<code>
            code = path.strip("/")
            if not code or "/" in code or code in RESERVED_CODES:
                self._send_json({"error": "Not found."}, status=404)
                return

            target = store.resolve_and_log_click(
                code=code,
                referrer=self.headers.get("Referer", ""),
                user_agent=self.headers.get("User-Agent", ""),
            )
            if not target:
                self._send_json({"error": "Short link not found."}, status=404)
                return

            self.send_response(302)
            self.send_header("Location", target)
            self.send_header("Cache-Control", "no-store")
            self.end_headers()

        def do_POST(self) -> None:  # noqa: N802
            path = urllib.parse.urlparse(self.path).path
            if path != "/api/shorten":
                self._send_json({"error": "Not found."}, status=404)
                return

            try:
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(min(length, 16_384))
                data = json.loads(raw.decode("utf-8"))
                record = store.create_link(
                    target_url=str(data.get("url", "")),
                    custom_alias=data.get("alias"),
                )
            except (json.JSONDecodeError, ValueError) as exc:
                self._send_json({"error": str(exc)}, status=400)
                return

            host = self.headers.get("Host", "127.0.0.1:8000")
            record["short_url"] = f"http://{host}/{record['code']}"
            self._send_json(record, status=201)

        def do_DELETE(self) -> None:  # noqa: N802
            path = urllib.parse.urlparse(self.path).path
            if not path.startswith("/api/links/"):
                self._send_json({"error": "Not found."}, status=404)
                return
            code = path.removeprefix("/api/links/").strip("/")
            deleted = store.delete_link(code)
            if not deleted:
                self._send_json({"error": "Short link not found."}, status=404)
                return
            self._send_json({"deleted": code})

    return ShortPulseHandler


# ---------------------------------------------------------------------------
# Built-In Unit & Live HTTP Integration Tests (--self-test)
# ---------------------------------------------------------------------------

class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class ShortPulseTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="shortpulse_")
        self.store = URLStore(Path(self._tmp.name) / "test.db")
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), make_handler(self.store))
        self.server.verbose = False  # type: ignore[attr-defined]
        self.port = self.server.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.store.close()
        self._tmp.cleanup()

    def test_base62_and_validation(self) -> None:
        self.assertEqual(encode_base62(62), "10")
        self.assertEqual(encode_base62(238328), "1000")
        with self.assertRaises(ValueError):
            validate_url("javascript:alert(1)")

    def test_shorten_redirect_analytics_and_delete(self) -> None:
        # 1. Create short URL with custom alias
        req = urllib.request.Request(
            f"{self.base_url}/api/shorten",
            data=json.dumps({"url": "https://example.com/portfolio", "alias": "my-cv"}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req) as resp:
            self.assertEqual(resp.status, 201)
            created = json.loads(resp.read().decode())
            self.assertEqual(created["code"], "my-cv")

        # 2. Trigger redirect twice with different referrers (don't follow external 302)
        opener = urllib.request.build_opener(_NoRedirectHandler())
        for ref in ("https://linkedin.com", "https://github.com"):
            r_req = urllib.request.Request(
                f"{self.base_url}/my-cv",
                headers={"Referer": ref, "User-Agent": "TestBrowser/1.0"},
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                opener.open(r_req)
            self.assertEqual(ctx.exception.code, 302)
            self.assertEqual(ctx.exception.headers.get("Location"), "https://example.com/portfolio")

        # 3. Verify click analytics
        with urllib.request.urlopen(f"{self.base_url}/api/stats/my-cv") as resp:
            stats = json.loads(resp.read().decode())
            self.assertEqual(stats["total_clicks"], 2)
            refs = {r["referrer"] for r in stats["top_referrers"]}
            self.assertEqual(refs, {"https://linkedin.com", "https://github.com"})

        # 4. Delete link
        del_req = urllib.request.Request(f"{self.base_url}/api/links/my-cv", method="DELETE")
        with urllib.request.urlopen(del_req) as resp:
            self.assertEqual(resp.status, 200)


# ---------------------------------------------------------------------------
# CLI Entry Point
# ---------------------------------------------------------------------------

def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="ShortPulse — URL Shortener with Click Analytics")
    parser.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8000, help="Port to listen on (default: 8000)")
    parser.add_argument("--db", type=Path, default=Path("shortpulse.db"), help="SQLite DB file path")
    parser.add_argument("--self-test", action="store_true", help="Run unit & live HTTP integration tests")

    args = parser.parse_args(argv)

    if args.self_test:
        suite = unittest.defaultTestLoader.loadTestsFromTestCase(ShortPulseTests)
        result = unittest.TextTestRunner(verbosity=2).run(suite)
        return 0 if result.wasSuccessful() else 1

    store = URLStore(args.db)
    server = http.server.ThreadingHTTPServer((args.host, args.port), make_handler(store))
    print(f"ShortPulse running at http://{args.host}:{args.port} (DB: {args.db})")
    print("Press Ctrl+C to stop.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down...")
    finally:
        server.server_close()
        store.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())