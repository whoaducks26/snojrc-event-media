# snojrc-event-media

A small website for sharing event photos. Admins create folders and upload photos; anyone with the link can browse, view, and download single photos, a selection, or a whole folder as a ZIP.

```
SNOJRC 2027/            <- newest year shown first
SNOJRC 2026/
  SSRS/
  SRDU/
  SRIF/
  SRPF/
```

Folders can be nested as deep as you like. Photos live on disk under `media/`, with the same folder structure you see on the site. Thumbnails are generated automatically into `cache/`, which is safe to delete at any time.

### Tags

Photos can have tags (e.g. `Singapore`, `China`, `Day 1`) so people can find them across folders:

- **Adding tags (admin):** type tags in the upload box to tag a whole batch, tick photos and use **Add tags** / **Remove tags**, or edit one photo's tags in the full-size viewer. Separate tags with commas.
- **Searching:** use the search box (shown once something is tagged) to search the current folder and its subfolders, or all events. Click a tag chip for a quick search. Searching `Singapore, Day 1` finds photos with *both* tags. Matching ignores upper/lower case.

- **Hidden photos:** tag a photo `SG-Hidden` to keep it off folder pages, photo counts, folder covers, "Download all" and ordinary searches. It only shows up when someone searches `SG-Hidden` (optionally with other tags, e.g. `SG-Hidden, China`). Admins always see hidden photos, marked with a yellow **Hidden** label. This keeps photos out of sight, but it isn't access control: anyone with a photo's direct link can still open it.

Tags are stored in `media/.tags.db` (a SQLite file), so backing up `media/` backs up the tags too.

## Run locally (Windows)

```powershell
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
$env:ADMIN_PASSWORD = "set-your-pw"
.venv\Scripts\python main.py
```

Open http://127.0.0.1:5000, click **Admin login** at the bottom of the page, then create folders and upload photos.

## Configuration (environment variables)

| Variable | Default | Purpose |
|---|---|---|
| `ADMIN_PASSWORD` | random, printed at startup | Password for uploading, creating and deleting |
| `SECRET_KEY` | random per start | Signs login cookies. Set a fixed value in production so admins stay logged in across restarts |
| `MEDIA_ROOT` | `./media` | Where photos are stored |
| `CACHE_ROOT` | `./cache` | Where thumbnails are stored |
| `TAGS_DB` | `<MEDIA_ROOT>/.tags.db` | Where photo tags are stored |
| `HIDDEN_TAGS` | `SG-Hidden` | Tag(s), comma-separated, that hide a photo until searched for |
| `SECURE_COOKIES` | off | Set to `1` when the site is served over HTTPS |
| `BEHIND_PROXY` | off | Set to `1` behind a web server like Caddy or nginx, so visitor IPs are read correctly |
| `SITE_NAME` | `SNOJRC Event Media` | Title in the header |
| `MAX_UPLOAD_MB` | `200` | Max size of one upload request (the page uploads 5 photos per request) |

## Deploying

**Oracle Cloud (free):** follow [DEPLOY.md](DEPLOY.md). `deploy/setup.sh` sets up the whole server, including HTTPS.

Other hosts work too, as long as they give you a **persistent disk**, such as a small VPS, or Railway or Render with a volume. Hosts with temporary filesystems (for example, Heroku dynos) will lose uploaded photos.

On a Linux server:

```bash
gunicorn -w 3 -b 0.0.0.0:8000 main:app
```

On Windows: `waitress-serve --port=8000 main:app`

Put it behind HTTPS (most hosts do this for you), and set `ADMIN_PASSWORD` and `SECRET_KEY`.
