# ShortPulse

ShortPulse is a lightweight URL shortener with a browser-based dashboard and click analytics. It is built with Python's standard library and SQLite; no third-party packages are required.

## Requirements

- Python 3.9 or later

## Run

```bash
python url_shortener.py
```

Open [http://127.0.0.1:8000](http://127.0.0.1:8000) to create and manage links. The dashboard lets you create links with optional custom aliases, view click statistics, and delete links. Short links redirect to their destination and record the click time, referrer, and user agent.

By default, data is stored in `shortpulse.db` in the current directory. The server binds to `127.0.0.1` on port `8000`. Configure these options when starting the server:

```bash
python url_shortener.py --host 127.0.0.1 --port 8000 --db shortpulse.db
```

Use `python url_shortener.py --help` to see all options. Custom aliases must be 3–32 characters and contain only letters, numbers, hyphens, or underscores.

## HTTP API

| Method | Path | Description |
| --- | --- | --- |
| `GET` | `/` | Serve the dashboard |
| `POST` | `/api/shorten` | Create a short link; accepts JSON with `url` and optional `alias` |
| `GET` | `/api/links` | List links and click totals |
| `GET` | `/api/stats/{code}` | Get click totals, top referrers, daily clicks, and recent clicks |
| `DELETE` | `/api/links/{code}` | Delete a link |
| `GET` | `/{code}` | Redirect to the destination and record the click |

Example:

```bash
curl -X POST http://127.0.0.1:8000/api/shorten \
  -H "Content-Type: application/json" \
  -d "{\"url\":\"https://example.com/article\",\"alias\":\"article\"}"
```

## Tests

Run the built-in unit and HTTP integration tests with:

```bash
python url_shortener.py --self-test
```
