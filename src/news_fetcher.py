from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import urljoin

import feedparser
import requests
from bs4 import BeautifulSoup

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
YOUTUBE_RE = re.compile(
    r"(?:https?:)?//(?:www\.)?(?:youtube\.com/(?:watch\?v=|embed/|shorts/)|youtu\.be/)([A-Za-z0-9_-]{11})"
)


@dataclass
class NewsCandidate:
    title: str
    url: str
    source: str
    lang: str
    summary: str
    published_at: datetime | None = None
    image_urls: list[str] = field(default_factory=list)
    youtube_urls: list[str] = field(default_factory=list)


def _parse_date(entry: Any) -> datetime | None:
    for key in ("published", "updated"):
        raw = entry.get(key)
        if raw:
            try:
                dt = parsedate_to_datetime(raw)
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                return dt.astimezone(timezone.utc)
            except Exception:
                pass
    for key in ("published_parsed", "updated_parsed"):
        st = entry.get(key)
        if st:
            try:
                return datetime(*st[:6], tzinfo=timezone.utc)
            except Exception:
                pass
    return None


def _extract_youtube_urls(text: str) -> list[str]:
    ids = []
    seen = set()
    for m in YOUTUBE_RE.finditer(text or ""):
        vid = m.group(1)
        if vid not in seen:
            seen.add(vid)
            ids.append(f"https://www.youtube.com/watch?v={vid}")
    return ids


def _clean_html(raw_html: str) -> str:
    if not raw_html:
        return ""
    soup = BeautifulSoup(raw_html, "html.parser")
    return " ".join(soup.get_text(" ", strip=True).split())


def fetch_candidates(
    feeds: list[dict[str, str]],
    max_age_hours: int = 48,
    max_candidates: int = 25,
) -> list[NewsCandidate]:
    """Fetch and normalize gaming news candidates from configured RSS feeds."""
    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(hours=max_age_hours)
    all_items: list[NewsCandidate] = []
    headers = {"User-Agent": USER_AGENT}

    for feed_cfg in feeds:
        name = feed_cfg["name"]
        url = feed_cfg["url"]
        lang = feed_cfg.get("lang", "en")
        try:
            resp = requests.get(url, headers=headers, timeout=12)
            resp.raise_for_status()
            parsed = feedparser.parse(resp.content)
        except Exception as exc:
            print(f"[news_fetcher] Feed hatasi ({name}): {exc}")
            continue

        for entry in parsed.entries[:15]:
            link = (entry.get("link") or "").strip()
            title = _clean_html(entry.get("title") or "")
            if not link or not title:
                continue

            raw_summary = entry.get("summary") or entry.get("description") or ""
            content_list = entry.get("content") or []
            raw_content = content_list[0].get("value", "") if content_list else ""
            combined_html = f"{raw_summary} {raw_content}"

            summary = _clean_html(raw_summary)[:600]
            pub_dt = _parse_date(entry)

            img_urls: list[str] = []
            for m in entry.get("media_content", []) + entry.get("media_thumbnail", []):
                u = m.get("url")
                if u and u not in img_urls:
                    img_urls.append(u)
            for enc in entry.get("enclosures", []):
                if (enc.get("type") or "").startswith("image/") and enc.get("href"):
                    if enc["href"] not in img_urls:
                        img_urls.append(enc["href"])

            yt_urls = _extract_youtube_urls(combined_html)

            all_items.append(
                NewsCandidate(
                    title=title,
                    url=link,
                    source=name,
                    lang=lang,
                    summary=summary,
                    published_at=pub_dt,
                    image_urls=img_urls,
                    youtube_urls=yt_urls,
                )
            )

    # Prefer recent items, fallback to all if too few
    recent = [c for c in all_items if c.published_at is None or c.published_at >= cutoff]
    pool = recent if len(recent) >= 5 else all_items
    pool.sort(key=lambda c: c.published_at or datetime.min.replace(tzinfo=timezone.utc), reverse=True)
    return pool[:max_candidates]


def enrich_article(candidate: NewsCandidate) -> tuple[str, list[str], list[str]]:
    """Fetch full article page for text, og:image/gallery images, and YouTube trailer links."""
    headers = {"User-Agent": USER_AGENT}
    text = candidate.summary
    images = list(candidate.image_urls)
    youtubes = list(candidate.youtube_urls)

    try:
        resp = requests.get(candidate.url, headers=headers, timeout=15)
        resp.raise_for_status()
        html = resp.text
        soup = BeautifulSoup(html, "html.parser")

        for meta_prop in ("og:image", "twitter:image"):
            tag = soup.find("meta", attrs={"property": meta_prop}) or soup.find(
                "meta", attrs={"name": meta_prop}
            )
            if tag and tag.get("content"):
                img_u = urljoin(candidate.url, tag["content"].strip())
                if img_u not in images:
                    images.insert(0, img_u)

        for yt in _extract_youtube_urls(html):
            if yt not in youtubes:
                youtubes.append(yt)

        paragraphs = [p.get_text(" ", strip=True) for p in soup.find_all("p")]
        body = " ".join(p for p in paragraphs if len(p) > 40)
        if body:
            text = body[:3500]
    except Exception as exc:
        print(f"[news_fetcher] Makale detay uyarisi ({candidate.url}): {exc}")

    return text, images[:6], youtubes[:4]
