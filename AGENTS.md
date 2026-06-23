# AGENTS.md

## Overview

Single-file Python app (`app.py`) serving a LAN file upload service on port 8088. Two HTML templates (admin + client), zero third-party dependencies, zero build steps.

## Run

```bash
python app.py
```

Listens on `0.0.0.0:8088`. Auto-opens admin page in browser on startup. No env vars, no pip install.

## Structure

- `app.py` — all routes, HTTP server, multipart parser, QR code generator, state management (stdlib only)
- `templates/admin.html` — admin dashboard: upload approval, IP blocking, settings, QR code
- `templates/upload.html` — client upload page: file upload + personal history
- `uploads/` — created at runtime, stores uploaded files. Do not commit.
- `data/state.json` — created at runtime, persists settings/blocked IPs/upload records. Do not commit.

## Routes

| Path | Method | Description |
|------|--------|-------------|
| `/` | GET | Admin page |
| `/c` | GET | Client upload page |
| `/upload` | POST | File upload (multipart) |
| `/api/pending` | GET | Pending uploads |
| `/api/uploads` | GET | All uploads (optional `?status=` filter) |
| `/api/approve` | POST | Approve upload `{"id":"..."}` |
| `/api/reject` | POST | Reject upload `{"id":"..."}` |
| `/api/block` | POST | Block IP `{"ip":"..."}` |
| `/api/unblock` | POST | Unblock IP `{"ip":"..."}` |
| `/api/settings` | GET/POST | Get/set `{"auto_approve": bool}` |
| `/api/client_ip` | GET | Returns caller's IP |
| `/api/blocked` | GET | List blocked IPs |

## Key details

- Max upload size: 20GB (`MAX_UPLOAD` in `app.py`)
- Streaming multipart parser — file data goes directly to disk, never fully in memory
- Files saved with `uuid4` names; original filename returned in response only
- Uses `http.server` + `ThreadingMixIn` for concurrent uploads
- QR code generated as pure Python bitmap (no libs) — Version 3-L, supports LAN URLs up to ~35 chars
- State persisted to `data/state.json` after every mutation
- Admin page polls `/api/pending` and `/api/uploads` every 3 seconds
- Client page shows upload status: pending → approved/rejected, filtered by caller IP
- Blocked IPs: uploads rejected immediately, pending uploads from that IP auto-rejected
- All UI strings are in Chinese (zh-CN)
