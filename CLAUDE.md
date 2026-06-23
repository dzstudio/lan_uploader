# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What This Is

A zero-dependency Python LAN file upload service with an admin approval workflow. The entire backend lives in a single file (`app.py`, ~600 lines) using only the Python standard library. No Flask, no pip install, no build step.

## Commands

```bash
# Run the server (the only command you need)
python app.py
# Starts on 0.0.0.0:8088, auto-opens admin page in browser
```

There are no tests, no linter, no build system.

## Architecture

**Single-file monolith** (`app.py`): HTTP server, routing, multipart parser, QR code generator, and state management all in one file. The server is `http.server.HTTPServer` + `ThreadingMixIn` (class `ThreadedHTTPServer` at the bottom of the file).

**Key sections in `app.py`:**
- Lines 50-117: Hand-written streaming multipart parser (`parse_multipart`) — writes file data directly to disk to handle files up to 20GB without loading into memory
- Lines 124-362: Pure-Python QR code encoder (Version 3-L, Reed-Solomon error correction, BMP output) — no libraries
- Lines 396-570: HTTP request handler with all route logic
- Line 41: State persistence (`save_state` / `load_state`) to `data/state.json`

**Templates** use `{{CLIENT_URL}}` and `{{QR_URL}}` placeholders replaced via `str.replace()` before serving. All UI is in Chinese (zh-CN).

**Routes:**

| Path | Method | Purpose |
|------|--------|---------|
| `/` | GET | Admin dashboard (serves `admin.html` with injected LAN URL + QR) |
| `/c` | GET | Client upload page |
| `/upload` | POST | Multipart file upload |
| `/api/pending` | GET | Pending uploads list |
| `/api/uploads` | GET | All uploads (optional `?status=` filter) |
| `/api/approve` | POST | Approve upload `{"id":"..."}` |
| `/api/reject` | POST | Reject upload `{"id":"..."}` |
| `/api/block` | POST | Block IP `{"ip":"..."}` |
| `/api/unblock` | POST | Unblock IP `{"ip":"..."}` |
| `/api/settings` | GET/POST | Get/set `{"auto_approve": bool}` |
| `/api/client_ip` | GET | Returns caller's IP |
| `/api/blocked` | GET | List blocked IPs |

**State model** (`data/state.json`): Contains `settings` (auto_approve), `blocked_ips` (list), and `uploads` (dict keyed by upload ID with status, IP, filename, timestamp). Saved after every mutation.

## Key Constants (hardcoded in `app.py`)

- `MAX_UPLOAD = 20 * 1024 * 1024 * 1024` (20GB)
- `CHUNK_SIZE = 10 * 1024 * 1024` (10MB)
- Port `8088` (in `__main__` block)

## Runtime Directories (created automatically, do not commit)

- `uploads/` — stored files (renamed to `uuid4().hex + ext`)
- `data/state.json` — persisted application state
