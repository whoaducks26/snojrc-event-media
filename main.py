"""SNOJRC Event Media — upload event photos into folders, let anyone browse and download them.

Folders on disk map directly to pages on the site, e.g.

    media/SNOJRC 2026/SSRS/IMG_0001.jpg  ->  /browse/SNOJRC 2026/SSRS
"""

import os
import re
import secrets
import shutil
import sqlite3
import tempfile
import time
import zipfile
from functools import wraps
from pathlib import Path

from flask import (
    Flask,
    abort,
    flash,
    g,
    jsonify,
    redirect,
    render_template,
    request,
    send_file,
    session,
    url_for,
)
from PIL import Image, ImageOps
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.utils import secure_filename

BASE_DIR = Path(__file__).resolve().parent
MEDIA_ROOT = Path(os.environ.get("MEDIA_ROOT", BASE_DIR / "media")).resolve()
CACHE_ROOT = Path(os.environ.get("CACHE_ROOT", BASE_DIR / "cache")).resolve()
# Kept next to the photos (hidden from the site) so backing up media/ also backs up the tags.
TAGS_DB = Path(os.environ.get("TAGS_DB", MEDIA_ROOT / ".tags.db")).resolve()
SITE_NAME = os.environ.get("SITE_NAME", "SNOJRC Event Media")
# Photos with one of these tags are left out of folder pages, counts, "Download all" and ordinary
# searches, and only show up when someone searches for the tag itself. Admins always see them.
HIDDEN_TAGS = [t.strip() for t in os.environ.get("HIDDEN_TAGS", "SG-Hidden").split(",") if t.strip()]

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".gif", ".webp"}
SIZES = {"thumb": 480, "preview": 1800}  # longest edge in px for generated copies
INVALID_FOLDER_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')

app = Flask(__name__)
app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY") or secrets.token_hex(32)
# Per request. The upload page sends photos in small batches, so this only needs to fit a few photos.
app.config["MAX_CONTENT_LENGTH"] = int(os.environ.get("MAX_UPLOAD_MB", "200")) * 1024 * 1024
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
# Set on the server (which only serves HTTPS) so the login cookie is never sent unencrypted.
app.config["SESSION_COOKIE_SECURE"] = os.environ.get("SECURE_COOKIES") == "1"
if os.environ.get("BEHIND_PROXY") == "1":
    # Behind a web server like Caddy: trust its X-Forwarded-* headers for the visitor's real IP.
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

# Wrong admin passwords per IP, to slow down password guessing.
LOGIN_LIMIT, LOGIN_WINDOW = 10, 15 * 60
failed_logins: dict[str, list[float]] = {}

ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD")
if not ADMIN_PASSWORD:
    ADMIN_PASSWORD = secrets.token_urlsafe(12)
    print(f"[!] ADMIN_PASSWORD is not set. Temporary admin password for this run: {ADMIN_PASSWORD}")

MEDIA_ROOT.mkdir(parents=True, exist_ok=True)
CACHE_ROOT.mkdir(parents=True, exist_ok=True)
TAGS_DB.parent.mkdir(parents=True, exist_ok=True)

with sqlite3.connect(TAGS_DB) as _conn:
    _conn.execute("PRAGMA journal_mode=WAL")  # lets several server workers read while one writes
    _conn.execute(
        "CREATE TABLE IF NOT EXISTS photo_tags ("
        " path TEXT NOT NULL,"  # photo path relative to MEDIA_ROOT, e.g. 'SNOJRC 2026/SSRS/IMG_1.jpg'
        " tag TEXT NOT NULL COLLATE NOCASE,"  # 'china' and 'China' are the same tag
        " PRIMARY KEY (path, tag))"
    )
    _conn.execute("CREATE INDEX IF NOT EXISTS photo_tags_tag ON photo_tags (tag)")
    # Every tag that exists: added on Manage tags, or ever put on a photo. A tag stays here (and keeps
    # being suggested) when its last photo loses it, until an admin deletes it on Manage tags.
    _conn.execute("CREATE TABLE IF NOT EXISTS saved_tags (tag TEXT PRIMARY KEY COLLATE NOCASE)")
    _conn.execute("INSERT OR IGNORE INTO saved_tags (tag) SELECT DISTINCT tag FROM photo_tags")
_conn.close()


# ---------------------------------------------------------------- helpers


def resolve(rel: str) -> Path:
    """Turn a URL path into a real path inside MEDIA_ROOT, refusing anything that escapes it."""
    path = (MEDIA_ROOT / rel).resolve()
    if path != MEDIA_ROOT and MEDIA_ROOT not in path.parents:
        abort(404)
    if any(part.startswith(".") for part in path.relative_to(MEDIA_ROOT).parts):
        abort(404)
    return path


def rel_of(path: Path) -> str:
    return "" if path == MEDIA_ROOT else path.relative_to(MEDIA_ROOT).as_posix()


def is_image(path: Path) -> bool:
    return path.suffix.lower() in IMAGE_EXTS and path.is_file()


def is_hidden(path: Path, root: Path) -> bool:
    return any(part.startswith(".") for part in path.relative_to(root).parts)


def natural_key(name: str):
    """Sort 'IMG_2' before 'IMG_10'."""
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", name)]


def list_dir(folder: Path):
    folders, images = [], []
    for entry in folder.iterdir():
        if entry.name.startswith("."):
            continue
        if entry.is_dir():
            folders.append(entry)
        elif is_image(entry):
            images.append(entry)
    # Newest year first on the home page; everything else A-Z.
    folders.sort(key=lambda p: natural_key(p.name), reverse=folder == MEDIA_ROOT)
    images.sort(key=lambda p: natural_key(p.name))
    return folders, images


def images_under(folder: Path, skip=frozenset()):
    """Every photo in folder and its subfolders, except those whose path is in skip."""
    return sorted(
        (
            p
            for p in folder.rglob("*")
            if is_image(p) and not is_hidden(p, folder) and rel_of(p) not in skip
        ),
        key=lambda p: [natural_key(part) for part in p.relative_to(folder).parts],
    )


def find_cover(folder: Path, skip=frozenset()):
    for root, dirs, files in os.walk(folder):
        dirs[:] = sorted((d for d in dirs if not d.startswith(".")), key=natural_key)
        for name in sorted(files, key=natural_key):
            path = Path(root) / name
            if path.suffix.lower() in IMAGE_EXTS and rel_of(path) not in skip:
                return path
    return None


def resized(src: Path, size: str) -> Path:
    """Return a cached, downscaled JPEG of src, generating it if missing or stale."""
    out = CACHE_ROOT / size / (rel_of(src) + ".jpg")
    if out.exists() and out.stat().st_mtime >= src.stat().st_mtime:
        return out
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(f"{out.name}.{secrets.token_hex(4)}.tmp")
    with Image.open(src) as im:
        im = ImageOps.exif_transpose(im)  # respect phone/camera rotation
        im.thumbnail((SIZES[size], SIZES[size]))
        if im.mode != "RGB":
            im = im.convert("RGB")
        im.save(tmp, "JPEG", quality=85, optimize=True)
    os.replace(tmp, out)  # atomic, so a half-written thumbnail is never served
    return out


def clear_cache(path: Path):
    rel = rel_of(path)
    for size in SIZES:
        cached = CACHE_ROOT / size / rel
        if cached.is_dir():
            shutil.rmtree(cached, ignore_errors=True)
        Path(f"{cached}.jpg").unlink(missing_ok=True)


def unique_path(folder: Path, filename: str) -> Path:
    stem, ext = os.path.splitext(filename)
    candidate, n = folder / filename, 1
    while candidate.exists():
        candidate = folder / f"{stem}_{n}{ext}"
        n += 1
    return candidate


def clean_folder_name(name: str):
    name = INVALID_FOLDER_CHARS.sub("", name).strip().rstrip(".")
    if not name or name.startswith("."):
        return None
    return name[:100]


def zip_name(rel: str) -> str:
    return secure_filename("-".join(Path(rel).parts)) or "photos"


def sort_key(path: Path):
    return [natural_key(part) for part in path.relative_to(MEDIA_ROOT).parts]


def safe_next(url: str, fallback: str) -> str:
    """Only allow redirects back into this site."""
    return url if url.startswith("/") and not url.startswith("//") else fallback


# ---------------------------------------------------------------- tags


def db() -> sqlite3.Connection:
    if "db" not in g:
        g.db = sqlite3.connect(TAGS_DB)
    return g.db


@app.teardown_appcontext
def close_db(_):
    conn = g.pop("db", None)
    if conn is not None:
        conn.close()


def parse_tags(text: str) -> list[str]:
    """'Singapore, china ,Day 1' -> ['Singapore', 'china', 'Day 1'] (deduplicated, case-insensitive)."""
    tags, seen = [], set()
    for raw in re.split(r"[,\n]", text or ""):
        tag = " ".join(raw.split())[:50]
        if tag and tag.lower() not in seen:
            seen.add(tag.lower())
            tags.append(tag)
    return tags[:20]


def in_scope(rel: str):
    """SQL condition limiting photos to a folder and its subfolders ('' = everything)."""
    if not rel:
        return "1", []
    prefix = rel + "/"
    return "substr(path, 1, ?) = ?", [len(prefix), prefix]


def tags_for(rels: list[str]) -> dict[str, list[str]]:
    found = {rel: [] for rel in rels}
    for i in range(0, len(rels), 500):
        chunk = rels[i : i + 500]
        rows = db().execute(
            f"SELECT path, tag FROM photo_tags WHERE path IN ({','.join('?' * len(chunk))})"
            " ORDER BY tag",
            chunk,
        )
        for path, tag in rows:
            found[path].append(tag)
    return found


def popular_tags(rel: str, limit: int = 500) -> list[tuple[str, int]]:
    where, params = in_scope(rel)
    if HIDDEN_TAGS and not is_admin():
        # Don't advertise the hidden tag, and don't count hidden photos under other tags.
        marks = ",".join("?" * len(HIDDEN_TAGS))
        where += (
            f" AND tag NOT IN ({marks})"
            f" AND path NOT IN (SELECT path FROM photo_tags WHERE tag IN ({marks}))"
        )
        params = [*params, *HIDDEN_TAGS, *HIDDEN_TAGS]
    return db().execute(
        f"SELECT tag, COUNT(*) AS n FROM photo_tags WHERE {where}"
        " GROUP BY tag ORDER BY n DESC, tag LIMIT ?",
        [*params, limit],
    ).fetchall()


def is_hidden_tag(tag: str) -> bool:
    return tag.lower() in {t.lower() for t in HIDDEN_TAGS}


def hidden_from_visitors(rel: str) -> set[str]:
    """Paths of hidden photos in this folder and its subfolders, or nothing for admins."""
    if not HIDDEN_TAGS or is_admin():
        return set()
    where, params = in_scope(rel)
    rows = db().execute(
        f"SELECT DISTINCT path FROM photo_tags WHERE tag IN ({','.join('?' * len(HIDDEN_TAGS))}) AND {where}",
        [*HIDDEN_TAGS, *params],
    )
    return {path for (path,) in rows}


def existing_spelling(conn: sqlite3.Connection, tag: str):
    """How a tag is already written (on photos, or in the saved list), or None if it's new."""
    row = conn.execute(
        "SELECT tag FROM photo_tags WHERE tag = ? UNION ALL SELECT tag FROM saved_tags WHERE tag = ? LIMIT 1",
        [tag, tag],
    ).fetchone()
    return row[0] if row else None


def add_tags(rels: list[str], tags: list[str]) -> list[str]:
    """Tag photos; returns the tags as actually stored."""
    with db() as conn:
        # Reuse the spelling already in use, so 'china' added later still shows as 'China'.
        tags = [existing_spelling(conn, t) or t for t in tags]
        conn.executemany(
            "INSERT OR IGNORE INTO photo_tags (path, tag) VALUES (?, ?)",
            [(rel, tag) for rel in rels for tag in tags],
        )
        conn.executemany("INSERT OR IGNORE INTO saved_tags (tag) VALUES (?)", [(t,) for t in tags])
    return tags


def remove_tags(rels: list[str], tags: list[str]):
    with db() as conn:
        conn.executemany(
            "DELETE FROM photo_tags WHERE path = ? AND tag = ?",
            [(rel, tag) for rel in rels for tag in tags],
        )


def forget_tags(rel: str):
    """Drop tags for a deleted photo, or for everything inside a deleted folder."""
    where, params = in_scope(rel)
    with db() as conn:
        conn.execute(f"DELETE FROM photo_tags WHERE path = ? OR {where}", [rel, *params])


def photo_cards(paths: list[Path]) -> list[dict]:
    rels = [rel_of(p) for p in paths]
    tags = tags_for(rels)
    return [
        {
            "name": p.name,
            "rel": rel,
            "folder": rel_of(p.parent),
            "tags": tags[rel],
            "hidden": any(is_hidden_tag(t) for t in tags[rel]),
        }
        for p, rel in zip(paths, rels)
    ]


def selected_photos(field: str = "files") -> list[Path]:
    """Photos ticked in a form, given as paths relative to MEDIA_ROOT."""
    paths = []
    for rel in request.form.getlist(field):
        path = resolve(rel)
        if path != MEDIA_ROOT and is_image(path):
            paths.append(path)
    return paths


# ---------------------------------------------------------------- admin auth


def is_admin() -> bool:
    return session.get("admin") is True


def admin_required(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        if not is_admin():
            return redirect(url_for("login", next=request.path))
        if request.method == "POST" and not secrets.compare_digest(
            request.form.get("csrf", ""), session.get("csrf", "")
        ):
            abort(400)
        return view(*args, **kwargs)

    return wrapper


@app.context_processor
def inject_globals():
    return {
        "site_name": SITE_NAME,
        "is_admin": is_admin(),
        "csrf": session.get("csrf", ""),
        "all_tags": all_tags,
        "hidden_tags": HIDDEN_TAGS,
    }


def all_tags() -> list[str]:
    """Suggestions for tag boxes. Admins also get saved tags not used yet, and the hidden tag;
    visitors only get tags that will actually find photos."""
    tags = [tag for tag, _ in popular_tags("", limit=500)]
    if is_admin():
        saved = [tag for (tag,) in db().execute("SELECT tag FROM saved_tags ORDER BY tag")]
        seen = {t.lower() for t in tags}
        for t in saved + HIDDEN_TAGS:
            if t.lower() not in seen:
                seen.add(t.lower())
                tags.append(t)
    return tags


@app.route("/admin/login", methods=["GET", "POST"])
def login():
    next_url = safe_next(request.args.get("next", ""), url_for("browse"))
    if request.method == "POST":
        ip, now = request.remote_addr or "?", time.time()
        recent = [t for t in failed_logins.get(ip, []) if now - t < LOGIN_WINDOW]
        if len(recent) >= LOGIN_LIMIT:
            flash("Too many wrong passwords. Please wait 15 minutes and try again.", "error")
            return render_template("login.html"), 429
        if secrets.compare_digest(request.form.get("password", ""), ADMIN_PASSWORD):
            failed_logins.pop(ip, None)
            session.clear()
            session["admin"] = True
            session["csrf"] = secrets.token_urlsafe(32)
            return redirect(next_url)
        if len(failed_logins) > 10_000:  # keep memory bounded
            failed_logins.clear()
        failed_logins[ip] = [*recent, now]
        flash("Wrong password.", "error")
    return render_template("login.html")


@app.route("/admin/logout", methods=["POST"])
@admin_required
def logout():
    session.clear()
    return redirect(url_for("browse"))


# ---------------------------------------------------------------- public pages


@app.route("/")
@app.route("/browse/<path:rel>")
def browse(rel=""):
    folder = resolve(rel)
    if not folder.is_dir():
        abort(404)
    rel = rel_of(folder)
    folders, images = list_dir(folder)
    skip = hidden_from_visitors(rel)
    images = [p for p in images if rel_of(p) not in skip]

    folder_cards = []
    for f in folders:
        cover = find_cover(f, skip)
        folder_cards.append(
            {
                "name": f.name,
                "rel": rel_of(f),
                "cover": rel_of(cover) if cover else None,
                "count": len(images_under(f, skip)),
            }
        )

    return render_template(
        "browse.html",
        rel=rel,
        title=folder.name if rel else "Events",
        crumbs=breadcrumbs(rel),
        folders=folder_cards,
        images=photo_cards(images),
        total=sum(f["count"] for f in folder_cards) + len(images),
        popular=popular_tags(rel),
        # Shown whenever anything is tagged, so hidden-only folders can still be searched.
        searchable=db().execute("SELECT 1 FROM photo_tags LIMIT 1").fetchone() is not None,
    )


def breadcrumbs(rel: str):
    parts = Path(rel).parts
    return [(part, "/".join(parts[: i + 1])) for i, part in enumerate(parts)]


@app.route("/search")
def search():
    """Photos that have every tag in ?q=, inside ?folder= and its subfolders (default: all events)."""
    folder = resolve(request.args.get("folder", ""))
    if not folder.is_dir():
        abort(404)
    rel = rel_of(folder)
    tags = parse_tags(request.args.get("q", ""))

    images = []
    if tags:
        where, params = in_scope(rel)
        rows = db().execute(
            f"SELECT path FROM photo_tags WHERE tag IN ({','.join('?' * len(tags))}) AND {where}"
            " GROUP BY path HAVING COUNT(DISTINCT tag) = ?",
            [*tags, *params, len(tags)],
        )
        # Hidden photos only come up when the search itself names a hidden tag.
        skip = set() if any(is_hidden_tag(t) for t in tags) else hidden_from_visitors(rel)
        # Also skip anything removed from disk outside the site.
        paths = [p for (r,) in rows if r not in skip and is_image(p := MEDIA_ROOT / r)]
        images = photo_cards(sorted(paths, key=sort_key))

    return render_template(
        "search.html",
        rel=rel,
        title=folder.name if rel else "All events",
        crumbs=breadcrumbs(rel),
        query=", ".join(tags),
        tags=tags,
        images=images,
        popular=popular_tags(rel),
    )


@app.route("/photo/<path:rel>")
def original(rel):
    path = resolve(rel)
    if not is_image(path):
        abort(404)
    return send_file(
        path, as_attachment=request.args.get("dl") == "1", download_name=path.name, max_age=86400
    )


@app.route("/thumb/<size>/<path:rel>")
def thumb(size, rel):
    if size not in SIZES:
        abort(404)
    path = resolve(rel)
    if not is_image(path):
        abort(404)
    try:
        out = resized(path, size)
    except Exception:  # unreadable/corrupt image: fall back to the original file
        app.logger.exception("Could not resize %s", path)
        return send_file(path, max_age=3600)
    return send_file(out, mimetype="image/jpeg", max_age=86400)


def send_zip(files: list[Path], base: Path):
    # Photos are already compressed, so store them as-is (much faster than deflating).
    tmp = tempfile.TemporaryFile()
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_STORED, allowZip64=True) as zf:
        for path in files:
            zf.write(path, path.relative_to(base).as_posix())
    tmp.seek(0)
    return send_file(
        tmp,
        mimetype="application/zip",
        as_attachment=True,
        download_name=f"{zip_name(rel_of(base))}.zip",
    )


@app.route("/zip/<path:rel>")
def download_zip(rel):
    """Every photo in this folder and its subfolders."""
    folder = resolve(rel)
    if not folder.is_dir() or folder == MEDIA_ROOT:
        abort(404)
    files = images_under(folder, hidden_from_visitors(rel_of(folder)))
    if not files:
        flash("This folder has no photos yet.", "error")
        return redirect(url_for("browse", rel=rel_of(folder)))
    return send_zip(files, folder)


@app.route("/zip-selected", methods=["POST"])
def download_selected():
    """Only the ticked photos. They may come from different folders (e.g. tag search results),
    so files keep their folder path inside the zip, relative to the page's folder ('base')."""
    base = resolve(request.form.get("base", ""))
    files = [p for p in selected_photos() if base in p.parents]
    if not files:
        flash("No photos selected.", "error")
        return redirect(safe_next(request.form.get("next", ""), url_for("browse")))
    return send_zip(files, base)


# ---------------------------------------------------------------- admin actions


@app.route("/admin/upload/<path:rel>", methods=["POST"])
@admin_required
def upload(rel):
    folder = resolve(rel)
    if not folder.is_dir() or folder == MEDIA_ROOT:
        abort(404)

    tags = parse_tags(request.form.get("tags", ""))
    saved, skipped = [], []
    for file in request.files.getlist("photos"):
        if not file or not file.filename:
            continue
        ext = Path(file.filename).suffix.lower()
        if ext not in IMAGE_EXTS:
            skipped.append(f"{file.filename} (not a supported image type)")
            continue
        try:
            with Image.open(file.stream) as im:
                im.verify()
        except Exception:
            skipped.append(f"{file.filename} (not a valid image)")
            continue
        file.stream.seek(0)

        name = secure_filename(file.filename)
        if Path(name).suffix.lower() != ext:  # e.g. a name made only of non-Latin characters
            name = f"photo-{secrets.token_hex(4)}{ext}"
        dest = unique_path(folder, name)
        file.save(dest)
        saved.append(rel_of(dest))

    if tags:
        add_tags(saved, tags)

    if request.headers.get("X-Requested-With") == "XMLHttpRequest":
        return jsonify(saved=len(saved), skipped=skipped)
    flash(f"Uploaded {len(saved)} photo{'' if len(saved) == 1 else 's'}.", "ok")
    for msg in skipped:
        flash(f"Skipped {msg}", "error")
    return redirect(url_for("browse", rel=rel_of(folder)))


@app.route("/admin/tags", methods=["POST"])
@admin_required
def edit_tags():
    """Add or remove tags on one or more photos (bulk from the grid, or one from the viewer)."""
    photos = [rel_of(p) for p in selected_photos()]
    tags = parse_tags(request.form.get("tags", ""))
    action = request.form.get("action")
    if action not in ("add", "remove"):
        abort(400)

    if photos and tags:
        if action == "add":
            tags = add_tags(photos, tags)
        else:
            remove_tags(photos, tags)

    if request.headers.get("X-Requested-With") == "XMLHttpRequest":
        return jsonify(tags=tags_for(photos))
    if not photos:
        flash("Tick some photos first.", "error")
    elif not tags:
        flash("Type at least one tag.", "error")
    else:
        verb = "Added" if action == "add" else "Removed"
        flash(f"{verb} “{', '.join(tags)}” on {len(photos)} photo{'' if len(photos) == 1 else 's'}.", "ok")
    return redirect(safe_next(request.form.get("next", ""), url_for("browse")))


def photos_text(n: int) -> str:
    return f"{n} photo{'' if n == 1 else 's'}"


def on_photos(n: int) -> str:
    return f" on {photos_text(n)}" if n else ""


@app.route("/admin/manage-tags")
@admin_required
def manage_tags():
    # Tags on photos, plus saved tags that no photo has yet (count 0).
    rows = db().execute(
        "SELECT tag, SUM(n) FROM ("
        " SELECT tag, COUNT(*) AS n FROM photo_tags GROUP BY tag"
        " UNION ALL SELECT tag, 0 FROM saved_tags"
        ") GROUP BY tag ORDER BY tag"
    ).fetchall()
    tags = [{"name": tag, "count": n, "hidden": is_hidden_tag(tag)} for tag, n in rows]
    return render_template(
        "manage_tags.html",
        used=[t for t in tags if t["count"]],
        unused=[t for t in tags if not t["count"]],
    )


@app.route("/admin/manage-tags/add", methods=["POST"])
@admin_required
def add_saved_tags():
    """Set up tags ahead of time so they're suggested (with consistent spelling) when tagging."""
    tags = parse_tags(request.form.get("tags", ""))
    if not tags:
        flash("Type at least one tag.", "error")
        return redirect(url_for("manage_tags"))
    added, existed = [], []
    with db() as conn:
        for tag in tags:
            spelling = existing_spelling(conn, tag)
            conn.execute("INSERT OR IGNORE INTO saved_tags (tag) VALUES (?)", [spelling or tag])
            (existed if spelling else added).append(spelling or tag)
    if added:
        flash(f"Added {', '.join(f'“{t}”' for t in added)}.", "ok")
    if existed:
        flash(f"Already in the list: {', '.join(f'“{t}”' for t in existed)}.", "ok")
    return redirect(url_for("manage_tags"))


@app.route("/admin/manage-tags/rename", methods=["POST"])
@admin_required
def rename_tag():
    """Rename a tag on every photo (and in the saved list). Renaming onto an existing tag merges the two."""
    old = request.form.get("old", "")
    new = parse_tags(request.form.get("new", ""))
    if not old or len(new) != 1:
        flash("Type exactly one new name (no commas).", "error")
        return redirect(url_for("manage_tags"))
    new = new[0]

    with db() as conn:
        if new.lower() == old.lower():  # only the capitalisation changes
            n = conn.execute("UPDATE photo_tags SET tag = ? WHERE tag = ?", [new, old]).rowcount
            conn.execute("UPDATE saved_tags SET tag = ? WHERE tag = ?", [new, old])
            flash(f"Renamed “{old}” to “{new}”{on_photos(n)}.", "ok")
        else:
            existing = existing_spelling(conn, new)
            new = existing or new
            # Photos that already have the new tag keep it; their copy of the old tag is dropped.
            n = conn.execute("UPDATE OR IGNORE photo_tags SET tag = ? WHERE tag = ?", [new, old]).rowcount
            conn.execute("DELETE FROM photo_tags WHERE tag = ?", [old])
            conn.execute("UPDATE OR IGNORE saved_tags SET tag = ? WHERE tag = ?", [new, old])
            conn.execute("DELETE FROM saved_tags WHERE tag = ?", [old])
            if existing:
                flash(f"Merged “{old}” into “{new}”{on_photos(n)}.", "ok")
            else:
                flash(f"Renamed “{old}” to “{new}”{on_photos(n)}.", "ok")

    if n and is_hidden_tag(old) and not is_hidden_tag(new):
        flash(f"Photos that were hidden by “{old}” are now visible to everyone.", "error")
    elif n and is_hidden_tag(new) and not is_hidden_tag(old):
        flash(f"Those photos are now hidden, because “{new}” hides photos.", "ok")
    return redirect(url_for("manage_tags"))


@app.route("/admin/manage-tags/delete", methods=["POST"])
@admin_required
def delete_tag():
    """Remove a tag from every photo and from the saved list (the photos themselves are kept)."""
    tag = request.form.get("tag", "")
    with db() as conn:
        n = conn.execute("DELETE FROM photo_tags WHERE tag = ?", [tag]).rowcount
        conn.execute("DELETE FROM saved_tags WHERE tag = ?", [tag])
    flash(f"Deleted the tag “{tag}”" + (f" from {photos_text(n)}." if n else "."), "ok")
    if is_hidden_tag(tag) and n:
        flash("Those photos are no longer hidden.", "error")
    return redirect(url_for("manage_tags"))


@app.route("/admin/mkdir/", defaults={"rel": ""}, methods=["POST"])
@app.route("/admin/mkdir/<path:rel>", methods=["POST"])
@admin_required
def make_folder(rel):
    parent = resolve(rel)
    if not parent.is_dir():
        abort(404)
    name = clean_folder_name(request.form.get("name", ""))
    if not name:
        flash("Please enter a valid folder name.", "error")
    elif (parent / name).exists():
        flash(f"“{name}” already exists.", "error")
    else:
        (parent / name).mkdir()
        flash(f"Created “{name}”.", "ok")
    return redirect(url_for("browse", rel=rel_of(parent)))


@app.route("/admin/delete/<path:rel>", methods=["POST"])
@admin_required
def delete(rel):
    path = resolve(rel)
    if path == MEDIA_ROOT or not path.exists():
        abort(404)
    try:
        if path.is_dir():
            shutil.rmtree(path)
        else:
            path.unlink()
    except OSError:  # e.g. on Windows, a file someone is downloading right now is locked
        app.logger.exception("Could not delete %s", path)
        flash(f"Could not fully delete “{path.name}” (in use?). Try again in a moment.", "error")
        return redirect(url_for("browse", rel=rel_of(path if path.exists() else path.parent)))
    clear_cache(path)
    forget_tags(rel_of(path))
    flash(f"Deleted “{path.name}”.", "ok")
    next_url = request.form.get("next", "")
    if next_url and not next_url.startswith(url_for("browse", rel=rel_of(path))):
        return redirect(safe_next(next_url, url_for("browse")))  # e.g. back to search results
    return redirect(url_for("browse", rel=rel_of(path.parent)))


@app.errorhandler(413)
def too_large(_):
    msg = f"Upload too large (limit {app.config['MAX_CONTENT_LENGTH'] // (1024 * 1024)} MB per batch)."
    if request.headers.get("X-Requested-With") == "XMLHttpRequest":
        return jsonify(error=msg), 413
    flash(msg, "error")
    return redirect(request.referrer or url_for("browse"))


if __name__ == "__main__":
    app.run(
        host=os.environ.get("HOST", "127.0.0.1"),
        port=int(os.environ.get("PORT", "5000")),
        debug=os.environ.get("FLASK_DEBUG") == "1",
    )
