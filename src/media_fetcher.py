from __future__ import annotations

import math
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


def fetch_media_clips(
    youtube_urls: list[str],
    search_queries: list[str],
    image_urls: list[str],
    clips_dir: Path,
    audio_duration: float,
    clip_count: int = 5,
    frame_w: int = 1020,
    frame_h: int = 574,
    fps: int = 30,
) -> tuple[list[Path], Path | None]:
    """Fetch trailer clips (or Ken Burns fallback) and hero image."""
    clips_dir.mkdir(parents=True, exist_ok=True)
    images = download_images(image_urls, clips_dir)
    hero_img = images[0] if images else None

    trailer_raw = clips_dir / "trailer_raw.mp4"
    downloaded_trailer = _download_youtube_video(youtube_urls, search_queries, trailer_raw)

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
                    str(clips[0]),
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

    print("[media_fetcher] Fragman bulunamadi, Ken Burns gorsel fallback kullaniliyor.")
    clips = _ken_burns_from_images(images, clips_dir, audio_duration, clip_count, frame_w, frame_h, fps)
    return clips, hero_img
