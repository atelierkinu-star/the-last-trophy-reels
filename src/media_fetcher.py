from __future__ import annotations

import math
import re
import subprocess
from pathlib import Path

import requests
import yt_dlp
from PIL import Image

from src.tts_gemini import probe_duration

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


def _normalize_game_text(text: str) -> str:
    t = text.lower()
    t = re.sub(r"\bgta\b", "grand theft auto", t)
    roman = {"ii": "2", "iii": "3", "iv": "4", "vi": "6", "vii": "7", "viii": "8", "ix": "9", "v": "5"}
    for r_num, d_num in roman.items():
        t = re.sub(rf"\b{r_num}\b", d_num, t)
    return t


def _extract_sequel_numbers(text: str) -> set[str]:
    norm = _normalize_game_text(text)
    return set(re.findall(r"\b([2-9])\b", norm))


def _game_title_matches(query: str, candidate_name: str) -> bool:
    """Strictly verify candidate game title matches query without sequel/version mismatch."""
    q_norm = _normalize_game_text(query)
    c_norm = _normalize_game_text(candidate_name)

    q_nums = _extract_sequel_numbers(q_norm)
    c_nums = _extract_sequel_numbers(c_norm)
    if q_nums:
        if not (q_nums <= c_nums):
            return False
        other_nums = c_nums - q_nums
        if other_nums:
            return False

    stop = {"the", "and", "of", "for", "edition", "enhanced", "remastered", "definitive", "official", "trailer", "gameplay", "game"}
    q_tokens = {tok for tok in re.findall(r"[a-z0-9]{2,}", q_norm) if tok not in stop}
    c_tokens = {tok for tok in re.findall(r"[a-z0-9]{2,}", c_norm) if tok not in stop}
    if not q_tokens:
        return False
    overlap = len(q_tokens & c_tokens)
    return overlap >= max(1, math.ceil(len(q_tokens) * 0.5))


def _download_steam_trailer_by_appid(appid: int, out_mp4: Path) -> tuple[Path | None, str | None]:
    """Download official HD gameplay/trailer stream for an exact Steam appid."""
    headers = {"User-Agent": USER_AGENT}
    try:
        det = requests.get(
            "https://store.steampowered.com/api/appdetails",
            params={"appids": appid, "l": "english"},
            headers=headers,
            timeout=10,
        )
        if not det.ok:
            return None, None
        app_data = (det.json().get(str(appid)) or {}).get("data") or {}
        movies = app_data.get("movies") or []
        if not movies:
            return None, None
        movies_sorted = sorted(
            movies,
            key=lambda m: (0 if "gameplay" in (m.get("name") or "").lower() else 1),
        )
        hero_url = app_data.get("header_image") or movies_sorted[0].get("thumbnail")
        for mv in movies_sorted[:2]:
            mp4_obj = mv.get("mp4") or {}
            stream_url = mv.get("hls_h264") or mp4_obj.get("max") or mp4_obj.get("480")
            if not stream_url:
                continue
            out_mp4.unlink(missing_ok=True)
            proc = subprocess.run(
                [
                    "ffmpeg", "-y", "-i", stream_url, "-t", "90", "-an",
                    "-vf", "scale=1280:-2:flags=lanczos",
                    "-c:v", "libx264", "-preset", "veryfast", "-crf", "21",
                    "-pix_fmt", "yuv420p", str(out_mp4),
                ],
                capture_output=True,
                text=True,
            )
            if proc.returncode == 0 and out_mp4.exists() and out_mp4.stat().st_size > 150_000:
                if probe_duration(out_mp4) >= 15.0:
                    print(f"[media_fetcher] Steam HD fragman indirildi: {app_data.get('name')} ({appid})")
                    return out_mp4, hero_url
    except Exception as exc:
        print(f"[media_fetcher] Steam appid ({appid}) uyarisi: {exc}")
    return None, None


def _download_steam_trailer(
    steam_queries: list[str],
    out_mp4: Path,
    preferred_appid: int | None = None,
) -> tuple[Path | None, str | None]:
    """Fetch official HD gameplay/trailer stream directly from Steam Store CDN."""
    if preferred_appid:
        mp4, hero = _download_steam_trailer_by_appid(preferred_appid, out_mp4)
        if mp4 is not None:
            return mp4, hero

    queries = [q.strip() for q in (steam_queries or []) if q and q.strip()]
    if not queries:
        return None, None

    headers = {"User-Agent": USER_AGENT}
    seen_appids: set[int] = set()

    for q in queries:
        try:
            sr = requests.get(
                "https://store.steampowered.com/api/storesearch/",
                params={"term": q, "l": "english", "cc": "US"},
                headers=headers,
                timeout=10,
            )
            if not sr.ok:
                continue
            items = sr.json().get("items") or []
            for item in items[:2]:
                appid = item.get("id")
                if not appid or appid in seen_appids:
                    continue
                seen_appids.add(appid)

                det = requests.get(
                    "https://store.steampowered.com/api/appdetails",
                    params={"appids": appid, "l": "english"},
                    headers=headers,
                    timeout=10,
                )
                if not det.ok:
                    continue
                app_data = (det.json().get(str(appid)) or {}).get("data") or {}
                app_name = app_data.get("name") or ""
                if not _game_title_matches(q, app_name):
                    print(f"[media_fetcher] Steam eslesmesi reddedildi: '{app_name}' != '{q}'")
                    continue
                movies = app_data.get("movies") or []
                if not movies:
                    continue

                # Prefer gameplay trailers when available
                movies_sorted = sorted(
                    movies,
                    key=lambda m: (0 if "gameplay" in (m.get("name") or "").lower() else 1),
                )
                hero_url = app_data.get("header_image") or movies_sorted[0].get("thumbnail")

                for mv in movies_sorted[:2]:
                    mp4_obj = mv.get("mp4") or {}
                    stream_url = mv.get("hls_h264") or mp4_obj.get("max") or mp4_obj.get("480")
                    if not stream_url:
                        continue
                    out_mp4.unlink(missing_ok=True)
                    proc = subprocess.run(
                        [
                            "ffmpeg",
                            "-y",
                            "-i",
                            stream_url,
                            "-t",
                            "90",
                            "-an",
                            "-vf",
                            "scale=1280:-2:flags=lanczos",
                            "-c:v",
                            "libx264",
                            "-preset",
                            "veryfast",
                            "-crf",
                            "21",
                            "-pix_fmt",
                            "yuv420p",
                            str(out_mp4),
                        ],
                        capture_output=True,
                        text=True,
                    )
                    if proc.returncode == 0 and out_mp4.exists() and out_mp4.stat().st_size > 150_000:
                        if probe_duration(out_mp4) >= 15.0:
                            print(f"[media_fetcher] Steam HD fragman indirildi: {app_data.get('name')} ({appid})")
                            return out_mp4, hero_url
        except Exception as exc:
            print(f"[media_fetcher] Steam arama uyarisi ({q}): {exc}")
            continue
    return None, None


def download_images(image_urls: list[str], clips_dir: Path) -> list[Path]:
    """Download high-res article images (>= 640px wide) as hero/fallback assets."""
    clips_dir.mkdir(parents=True, exist_ok=True)
    saved: list[Path] = []
    headers = {"User-Agent": USER_AGENT}
    for idx, url in enumerate(image_urls):
        try:
            resp = requests.get(url, headers=headers, timeout=12)
            resp.raise_for_status()
            tmp_path = clips_dir / f"img_{idx:02d}_raw"
            tmp_path.write_bytes(resp.content)
            with Image.open(tmp_path) as im:
                if im.width < 640 or im.height < 360:
                    tmp_path.unlink(missing_ok=True)
                    continue
                out_jpg = clips_dir / (f"hero.jpg" if not saved else f"img_{len(saved):02d}.jpg")
                im.convert("RGB").save(out_jpg, "JPEG", quality=93)
            tmp_path.unlink(missing_ok=True)
            saved.append(out_jpg)
            if len(saved) >= 4:
                break
        except Exception:
            continue
    return saved


def _download_youtube_video(
    youtube_urls: list[str],
    search_queries: list[str],
    out_mp4: Path,
) -> Path | None:
    """Try embedded YouTube URLs first, then yt-dlp search queries."""
    ydl_opts_info = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "noplaylist": True,
    }
    ydl_opts_dl = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "format": "bestvideo[height<=1080][ext=mp4]+bestaudio[ext=m4a]/best[height<=1080][ext=mp4]/best[height<=1080]",
        "merge_output_format": "mp4",
        "outtmpl": str(out_mp4),
    }

    candidates_to_try: list[str] = list(youtube_urls)

    # Search YouTube if no direct URL worked or none provided
    for q in search_queries:
        try:
            with yt_dlp.YoutubeDL(ydl_opts_info) as ydl:
                res = ydl.extract_info(f"ytsearch5:{q}", download=False)
                for entry in (res or {}).get("entries") or []:
                    dur = entry.get("duration") or 0
                    vid_url = entry.get("webpage_url") or entry.get("url")
                    if vid_url and 25 <= dur <= 600 and vid_url not in candidates_to_try:
                        candidates_to_try.append(vid_url)
        except Exception as exc:
            print(f"[media_fetcher] YouTube arama uyarisi ({q}): {exc}")

    for vid_url in candidates_to_try:
        try:
            with yt_dlp.YoutubeDL(ydl_opts_info) as ydl:
                info = ydl.extract_info(vid_url, download=False)
                dur = (info or {}).get("duration") or 0
                if dur < 20 or dur > 900:
                    continue
            out_mp4.unlink(missing_ok=True)
            with yt_dlp.YoutubeDL(ydl_opts_dl) as ydl:
                ydl.download([vid_url])
            if out_mp4.exists() and out_mp4.stat().st_size > 100_000:
                print(f"[media_fetcher] Fragman indirildi: {vid_url}")
                return out_mp4
        except Exception as exc:
            print(f"[media_fetcher] Video indirme atlandi ({vid_url}): {exc}")
            continue
    return None


def _slice_trailer_clips(
    trailer_mp4: Path,
    clips_dir: Path,
    target_total_dur: float,
    clip_count: int,
    frame_w: int,
    frame_h: int,
    fps: int,
) -> list[Path]:
    """Slice dynamic highlight clips from 12%-82% of trailer duration."""
    dur = probe_duration(trailer_mp4)
    start_window = dur * 0.12
    end_window = dur * 0.82
    usable = max(end_window - start_window, 1.0)
    clip_dur = max((target_total_dur + 0.8) / clip_count, 3.0)

    vf = (
        f"scale={frame_w}:{frame_h}:force_original_aspect_ratio=increase,"
        f"crop={frame_w}:{frame_h},fps={fps},format=yuv420p"
    )
    clips: list[Path] = []
    for i in range(clip_count):
        offset = start_window + (usable * i / clip_count)
        if offset + clip_dur > dur:
            offset = max(0.0, dur - clip_dur - 0.5)
        out_clip = clips_dir / f"clip_{i + 1:02d}.mp4"
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-ss",
                f"{offset:.2f}",
                "-i",
                str(trailer_mp4),
                "-t",
                f"{clip_dur:.2f}",
                "-vf",
                vf,
                "-an",
                "-c:v",
                "libx264",
                "-preset",
                "veryfast",
                "-crf",
                "20",
                str(out_clip),
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        clips.append(out_clip)
    return clips


def _ken_burns_from_images(
    images: list[Path],
    clips_dir: Path,
    target_total_dur: float,
    clip_count: int,
    frame_w: int,
    frame_h: int,
    fps: int,
) -> list[Path]:
    """Fallback: generate smooth Ken Burns zoompan clips from downloaded images."""
    if not images:
        raise RuntimeError("Ne YouTube fragmani ne de uygun basin gorseli bulunabildi.")

    clip_dur = (target_total_dur + 0.8) / clip_count
    frames = max(int(math.ceil(clip_dur * fps)), fps * 3)
    clips: list[Path] = []
    for i in range(clip_count):
        img = images[i % len(images)]
        out_clip = clips_dir / f"clip_{i + 1:02d}.mp4"
        # Alternate gentle zoom-in / zoom-out
        if i % 2 == 0:
            z_expr = "min(zoom+0.0012,1.15)"
        else:
            z_expr = "if(lte(zoom,1.0),1.15,max(1.0,zoom-0.0012))"
        vf = (
            f"scale=1920:1080:force_original_aspect_ratio=increase,crop=1920:1080,"
            f"zoompan=z='{z_expr}':d={frames}:x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':s={frame_w}x{frame_h}:fps={fps},"
            f"format=yuv420p"
        )
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-loop",
                "1",
                "-i",
                str(img),
                "-t",
                f"{clip_dur:.2f}",
                "-vf",
                vf,
                "-an",
                "-c:v",
                "libx264",
                "-preset",
                "veryfast",
                "-crf",
                "20",
                str(out_clip),
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        clips.append(out_clip)
    return clips


def _pick_best_dailymotion_variant(m3u8_text: str) -> tuple[str | None, bool]:
    """Parse master m3u8 and return (highest-bandwidth variant URL, is_landscape_360p_plus)."""
    lines = [ln.strip() for ln in m3u8_text.splitlines() if ln.strip()]
    best_bw = -1
    best_url: str | None = None
    best_ok = True
    for idx, line in enumerate(lines):
        if line.startswith("#EXT-X-STREAM-INF") and idx + 1 < len(lines):
            next_line = lines[idx + 1]
            if not next_line.startswith("http"):
                continue
            m = re.search(r"BANDWIDTH=(\d+)", line)
            bw = int(m.group(1)) if m else 0
            rm = re.search(r"RESOLUTION=(\d+)x(\d+)", line)
            is_ok = (int(rm.group(1)) >= int(rm.group(2)) and int(rm.group(2)) >= 360) if rm else True
            if bw > best_bw:
                best_bw = bw
                best_url = next_line
                best_ok = is_ok
    if best_url:
        return best_url, best_ok
    for ln in lines:
        if ln.startswith("http"):
            return ln, True
    return None, True


def _download_dailymotion_video(search_queries: list[str], out_mp4: Path) -> Path | None:
    """Tier 2: Search Dailymotion API for official/real game trailers & gameplay (works on CI)."""
    queries = [q.strip() for q in (search_queries or []) if q and q.strip()]
    if not queries:
        return None

    sess = requests.Session()
    sess.headers.update({"User-Agent": USER_AGENT})

    wanted_nums: set[str] = set()
    query_tokens: set[str] = set()
    generic = {"official", "trailer", "gameplay", "teaser", "reveal", "hd", "4k", "game", "video", "ps5", "xbox", "pc"}
    for q in queries:
        q_norm = _normalize_game_text(q)
        wanted_nums |= _extract_sequel_numbers(q_norm)
        query_tokens |= {tok for tok in re.findall(r"[a-z0-9]{2,}", q_norm) if tok not in generic}

    noise_words = ("hoax", "fake", "fan made", "fan-made", "concept", "parody", "in real life", "reaction")
    candidates_by_id: dict[str, dict] = {}
    for q in queries[:3]:
        try:
            r = sess.get(
                "https://api.dailymotion.com/videos",
                params={"search": q, "fields": "id,title,duration,views_total,private", "sort": "relevance", "limit": 8},
                timeout=12,
            )
            if not r.ok:
                continue
            for v in (r.json().get("list") or []):
                vid_id = v.get("id")
                dur = v.get("duration") or 0
                title = v.get("title") or ""
                if not vid_id or v.get("private") or dur < 35 or dur > 900:
                    continue
                t_norm = _normalize_game_text(title)
                if any(nw in t_norm for nw in noise_words):
                    continue
                if wanted_nums:
                    t_nums = _extract_sequel_numbers(t_norm)
                    if not (wanted_nums <= t_nums) or (t_nums - wanted_nums):
                        continue
                if vid_id not in candidates_by_id:
                    candidates_by_id[vid_id] = v
        except Exception as exc:
            print(f"[media_fetcher] Dailymotion arama uyarisi ({q}): {exc}")

    def _score(v: dict) -> tuple[int, int]:
        t_norm = _normalize_game_text(v.get("title") or "")
        t_tokens = set(re.findall(r"[a-z0-9]{2,}", t_norm))
        overlap = len(query_tokens & t_tokens)
        return (-overlap, -(v.get("views_total") or 0))

    for v in sorted(candidates_by_id.values(), key=_score)[:6]:
        vid_id = v["id"]
        try:
            meta_r = sess.get(f"https://www.dailymotion.com/player/metadata/video/{vid_id}", timeout=12)
            if not meta_r.ok:
                continue
            meta = meta_r.json()
            if "error" in meta:
                continue
            auto_list = (meta.get("qualities") or {}).get("auto") or []
            if not auto_list or not auto_list[0].get("url"):
                continue
            m3_r = sess.get(auto_list[0]["url"], timeout=12)
            if not m3_r.ok:
                continue
            variant_url, is_ok = _pick_best_dailymotion_variant(m3_r.text)
            if not variant_url or not is_ok:
                continue

            out_mp4.unlink(missing_ok=True)
            proc = subprocess.run(
                [
                    "ffmpeg", "-y",
                    "-user_agent", USER_AGENT,
                    "-i", variant_url,
                    "-t", "90",
                    "-an",
                    "-vf", "scale=1280:-2:flags=lanczos",
                    "-c:v", "libx264", "-preset", "veryfast", "-crf", "21",
                    "-pix_fmt", "yuv420p",
                    str(out_mp4),
                ],
                capture_output=True,
                text=True,
                timeout=90,
            )
            if proc.returncode == 0 and out_mp4.exists() and out_mp4.stat().st_size > 150_000:
                if probe_duration(out_mp4) >= 15.0:
                    print(f"[media_fetcher] Dailymotion fragman indirildi: {v.get('title', '')[:60]} ({vid_id})")
                    return out_mp4
        except Exception as exc:
            print(f"[media_fetcher] Dailymotion indirme uyarisi ({vid_id}): {exc}")
            out_mp4.unlink(missing_ok=True)
    return None


def fetch_media_clips(
    youtube_urls: list[str],
    search_queries: list[str],
    image_urls: list[str],
    clips_dir: Path,
    audio_duration: float,
    clip_count: int = 6,
    frame_w: int = 1020,
    frame_h: int = 574,
    fps: int = 30,
    steam_game_queries: list[str] | None = None,
    preferred_appid: int | None = None,
) -> tuple[list[Path], Path | None]:
    """Fetch official Steam/YouTube gameplay clips (or emergency Ken Burns fallback) and hero image."""
    clips_dir.mkdir(parents=True, exist_ok=True)
    images = download_images(image_urls, clips_dir)
    hero_img = images[0] if images else None

    trailer_raw = clips_dir / "trailer_raw.mp4"
    downloaded_trailer, steam_hero_url = _download_steam_trailer(
        steam_game_queries or [], trailer_raw, preferred_appid=preferred_appid
    )
    if downloaded_trailer is None:
        downloaded_trailer = _download_dailymotion_video(search_queries, trailer_raw)
    if downloaded_trailer is None:
        downloaded_trailer = _download_youtube_video(youtube_urls, search_queries, trailer_raw)

    if hero_img is None and steam_hero_url:
        steam_imgs = download_images([steam_hero_url], clips_dir)
        if steam_imgs:
            hero_img = steam_imgs[0]

    if downloaded_trailer:
        clips = _slice_trailer_clips(
            downloaded_trailer, clips_dir, audio_duration, clip_count, frame_w, frame_h, fps
        )
        if hero_img is None:
            extracted_hero = clips_dir / "hero.jpg"
            subprocess.run(
                [
                    "ffmpeg",
                    "-y",
                    "-ss",
                    "2.0",
                    "-i",
                    str(clips[min(1, len(clips) - 1)]),
                    "-frames:v",
                    "1",
                    "-q:v",
                    "2",
                    str(extracted_hero),
                ],
                capture_output=True,
                text=True,
                check=True,
            )
            hero_img = extracted_hero
        return clips, hero_img

    print("[media_fetcher] Fragman bulunamadi, acil Ken Burns gorsel fallback kullaniliyor.")
    clips = _ken_burns_from_images(images, clips_dir, audio_duration, clip_count, frame_w, frame_h, fps)
    return clips, hero_img
