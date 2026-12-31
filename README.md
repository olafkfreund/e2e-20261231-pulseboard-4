# Pulseboard

An uptime monitor with a web dashboard. Pulseboard calls each configured address in
the background, shows what is up and what is down, and keeps a record of every outage.

It is meant for one trusted network: there is no login, and addresses in the private
network and on the same machine are allowed.

## Requirements

Python 3.12 or newer.

## Install

```bash
python -m venv .venv
source .venv/bin/activate
pip install -e ".[test]"
```

Leave out `[test]` if you do not need the test tools.

## Start

```bash
python -m pulseboard --host 127.0.0.1 --port 8000 --db pulseboard.db
```

All three options are optional and the values above are the defaults:

| Option   | Default          | Meaning                                              |
|----------|------------------|------------------------------------------------------|
| `--host` | `127.0.0.1`      | Address to listen on. The default accepts connections from this machine only. Use `0.0.0.0` to make the service reachable from the network. |
| `--port` | `8000`           | Port to listen on.                                   |
| `--db`   | `pulseboard.db`  | SQLite database file. It is created when missing.    |

Open <http://127.0.0.1:8000/> for the dashboard. It lets you add, pause, resume and
delete monitors, shows their state and the open incidents, and refreshes itself every
few seconds. Monitors, checks and incidents are kept in the database file, so they
survive a restart, and the checks continue by themselves.

## How checks work

- Each monitor that is not paused is checked with one `GET` request: the first time
  within 2 seconds after it was added or resumed, then every `interval_seconds`.
- A check is ok when a response with status 200 to 399 arrives within
  `timeout_seconds`. Redirects are not followed.
- An ok check sets the state to `up`. Two failed checks in a row set it to `down` and
  open an incident that starts at the first failed check. The next ok check ends it.

## API

All times are UTC, like `2027-03-01T09:00:00Z`. Every error response is JSON with a
`detail` field.

| Method and path                      | Description |
|--------------------------------------|-------------|
| `GET /health`                        | `{"status": "ok"}` |
| `POST /api/monitors`                 | Add a monitor from `name`, `url`, optional `interval_seconds` (1 to 3600, default 60) and `timeout_seconds` (1 to 30, default 5). Returns 201; 409 for a duplicate name; 422 for invalid input. |
| `GET /api/monitors`                  | All monitors, sorted by name. |
| `GET /api/monitors/{id}`             | One monitor, or 404. |
| `DELETE /api/monitors/{id}`          | Delete a monitor with its checks and incidents. Returns 204. |
| `POST /api/monitors/{id}/pause`      | Stop checking the monitor. |
| `POST /api/monitors/{id}/resume`     | Continue checking the monitor. |
| `GET /api/monitors/{id}/checks`      | Checks, newest first. Optional `limit` (1 to 100, default 50). |
| `GET /api/incidents`                 | Incidents, newest first. `?open=true` returns only open ones. |
| `GET /api/summary`                   | `{"total", "up", "down", "unknown", "paused"}` |

Example:

```bash
curl -X POST http://127.0.0.1:8000/api/monitors \
  -H 'Content-Type: application/json' \
  -d '{"name": "Website", "url": "https://example.com", "interval_seconds": 30}'
```

## Test

```bash
pytest
```
