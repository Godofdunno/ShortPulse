# ShortPulse

Create short links with custom aliases and inspect clicks by day and referrer. The local server uses Python’s standard library and SQLite.

**[Try the interactive demo](https://godofdunno.github.io/ShortPulse/)** · [Run locally](#run-locally)

[![ShortPulse demo with example aliases, click counts and a breakdown of simulated activity](./preview.png)](https://godofdunno.github.io/ShortPulse/)

## Try a link

1. Enter `https://example.com/article` and choose an alias such as `reading`.
2. Select **Shorten URL**, then click **go.example/reading** to simulate a visit.
3. Select **Stats** to see the updated count. Delete the example or reload to reset.

The demo uses fictional links and simulated analytics. It keeps changes in memory and never redirects visitors. Run the Python app for working redirects and persistent history.

## Run locally

Use Python 3.9 or newer. No packages need to be installed.

```bash
python url_shortener.py
```

Open [http://127.0.0.1:8000](http://127.0.0.1:8000) to create and manage links. The dashboard lets you create links with optional custom aliases, view click statistics, and delete links. Short links redirect to their destination and record the click time, referrer, and user agent.

By default, data is stored in `shortpulse.db` in the current directory. The server binds to `127.0.0.1` on port `8000`. Configure these options when starting the server:

```bash
python url_shortener.py --host 127.0.0.1 --port 8000 --db shortpulse.db
```

Use `python url_shortener.py --help` to see all options. Custom aliases must be 3–32 characters and contain only letters, numbers, hyphens, or underscores.

Links on `127.0.0.1` work only on the machine running the server. Keep the dashboard local because it has no login.

## HTTP API

| Method | Path | Description |
| --- | --- | --- |
| `GET` | `/` | Serve the dashboard |
| `POST` | `/api/shorten` | Create a short link; accepts JSON with `url` and optional `alias` |
| `GET` | `/api/links` | List links and click totals |
| `GET` | `/api/stats/{code}` | Get click totals, top referrers, daily clicks, and recent clicks |
| `DELETE` | `/api/links/{code}` | Delete a link |
| `GET` | `/{code}` | Redirect to the destination and record the click |

Create a link from a terminal with the server running.

```bash
curl -X POST http://127.0.0.1:8000/api/shorten \
  -H "Content-Type: application/json" \
  -d "{\"url\":\"https://example.com/article\",\"alias\":\"article\"}"
```

## Tests

Run the unit and HTTP integration tests.

```bash
python url_shortener.py --self-test
```
