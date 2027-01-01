from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse, urlunparse


def normalize_url(url: str) -> str:
    """Strip query/fragment and trailing slash for reliable URL deduplication."""
    parsed = urlparse(url.strip())
    clean_path = parsed.path.rstrip("/") or "/"
    return urlunparse((parsed.scheme.lower(), parsed.netloc.lower(), clean_path, "", "", ""))


def title_hash(title: str) -> str:
    """Normalized lowercase hash of an article title."""
    norm = " ".join(title.lower().strip().split())
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()


def _json_path(db_path: Path) -> Path:
    return db_path if db_path.suffix == ".json" else db_path.with_suffix(".json")


def _load_records(json_file: Path) -> list[dict]:
    if not json_file.exists():
        return []
    try:
        data = json.loads(json_file.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def _save_records(json_file: Path, records: list[dict]) -> None:
    json_file.parent.mkdir(parents=True, exist_ok=True)
    json_file.write_text(json.dumps(records, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def init_db(db_path: Path) -> None:
    """Initialize JSON deduplication store (migrating from legacy SQLite .db if present)."""
    jpath = _json_path(db_path)
    jpath.parent.mkdir(parents=True, exist_ok=True)
    if jpath.exists():
        return

    records: list[dict] = []
    legacy_db = db_path.with_suffix(".db")
    if legacy_db.exists():
        try:
            with sqlite3.connect(legacy_db) as conn:
                rows = conn.execute(
                    "SELECT url_norm, title_hash, raw_url, title, game_name, slug, output_dir, status, created_at FROM reels_history ORDER BY id ASC"
                ).fetchall()
            for r in rows:
                records.append(
                    {
                        "url_norm": r[0],
                        "title_hash": r[1],
                        "raw_url": r[2],
                        "title": r[3],
                        "game_name": r[4],
                        "slug": r[5],
                        "output_dir": r[6],
                        "status": r[7],
                        "created_at": r[8],
                    }
                )
        except Exception:
            pass
    _save_records(jpath, records)


def is_processed(db_path: Path, url: str, title: str) -> bool:
    """Return True if URL or title has already been processed."""
    u_norm = normalize_url(url)
    t_hash = title_hash(title)
    records = _load_records(_json_path(db_path))
    return any(r.get("url_norm") == u_norm or r.get("title_hash") == t_hash for r in records)


def get_recent_titles(db_path: Path, limit: int = 20) -> list[str]:
    """Return recent processed titles so Gemini avoids semantic duplicates."""
    records = _load_records(_json_path(db_path))
    return [r["title"] for r in reversed(records[-limit:]) if r.get("title")]


def get_recent_content_types(db_path: Path, limit: int = 5) -> list[str]:
    """Return recent content types ('news' or 'indie_spotlight') to balance feed variety."""
    records = _load_records(_json_path(db_path))
    return [r.get("content_type", "news") for r in reversed(records[-limit:])]


def record_reel(
    db_path: Path,
    url: str,
    title: str,
    game_name: str,
    slug: str,
    output_dir: Path,
    status: str = "done",
    content_type: str = "news",
) -> None:
    """Record a generated Reel in history JSON."""
    jpath = _json_path(db_path)
    records = _load_records(jpath)
    u_norm = normalize_url(url)
    t_hash = title_hash(title)
    if any(r.get("url_norm") == u_norm or r.get("title_hash") == t_hash for r in records):
        return
    records.append(
        {
            "url_norm": u_norm,
            "title_hash": t_hash,
            "raw_url": url,
            "title": title,
            "game_name": game_name,
            "slug": slug,
            "output_dir": str(output_dir),
            "status": status,
            "content_type": content_type,
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
    )
    _save_records(jpath, records)
