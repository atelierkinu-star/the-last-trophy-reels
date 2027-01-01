from __future__ import annotations

import argparse
import json
import re
from datetime import datetime
from pathlib import Path

from google import genai

from src.config import get_gemini_api_key, load_config
from src.db import get_recent_content_types, get_recent_titles, init_db, is_processed, record_reel
from src.media_fetcher import fetch_media_clips
from src.news_fetcher import NewsCandidate, enrich_article, fetch_candidates, fetch_indie_spotlights
from src.script_writer import generate_reel_script, select_best_story
from src.subtitle_aligner import align_subtitles
from src.tts_gemini import generate_test_audio, synthesize_tts
from src.video_renderer import build_overlay_png, render_cover_jpg, render_reel_mp4


def _slugify(text: str) -> str:
    tr_map = str.maketrans("çğıöşüÇĞİÖŞÜ", "cgiosuCGIOSU")
    cleaned = text.translate(tr_map).lower()
    cleaned = re.sub(r"[^a-z0-9]+", "-", cleaned).strip("-")
    return cleaned[:48] or "gaming-news"


def _pick_music(music_dir: Path) -> Path | None:
    if not music_dir.exists() or not list(music_dir.glob("*.wav")):
        gen_script = music_dir.parent.parent / "scripts" / "generate_music.py"
        if gen_script.exists():
            import subprocess, sys

            print("[pipeline] Arka plan muzigi uretiliyor...")
            subprocess.run([sys.executable, str(gen_script)], check=True)
    if not music_dir.exists():
        return None
    tracks = sorted(music_dir.glob("*.wav"))
    return tracks[0] if tracks else None


def produce_one(
    cfg: dict,
    client: genai.Client | None,
    dry_run_render: bool = False,
    custom_url: str | None = None,
    voice_override: str | None = None,
    mode: str = "auto",
) -> Path:
    db_path: Path = cfg["db_path_abs"]
    init_db(db_path)

    if custom_url:
        story = NewsCandidate(
            title="Ozel Oyun Haberi",
            url=custom_url,
            source="Ozel Kaynak",
            lang="tr",
            summary="",
        )
    else:
        candidates: list[NewsCandidate] = []
        if mode in ("auto", "news"):
            candidates.extend(
                fetch_candidates(
                    feeds=cfg["news"]["feeds"],
                    max_age_hours=int(cfg["news"].get("max_age_hours", 48)),
                    max_candidates=int(cfg["news"].get("max_candidates", 25)),
                )
            )
        if mode in ("auto", "indie"):
            candidates.extend(fetch_indie_spotlights(max_items=10))

        fresh = [c for c in candidates if not is_processed(db_path, c.url, c.title)]
        if not fresh:
            fresh = candidates
        if not fresh:
            raise RuntimeError("Hicbir kaynaktan haber veya bagimsiz oyun cekilemedi.")

        if dry_run_render:
            story = fresh[0]
        else:
            assert client is not None
            recent_titles = get_recent_titles(db_path, limit=20)
            recent_types = get_recent_content_types(db_path, limit=5)
            story = select_best_story(client, cfg["gemini"]["text_model"], fresh, recent_titles, recent_types)

    enriched_text, images, youtubes = enrich_article(story)

    if dry_run_render:
        script = {
            "game_name": story.title[:30],
            "category_badge": "OYUN HABERI",
            "headline": story.title[:40].upper(),
            "narration": (
                "Oyun dunyasindan sicak gelisme! Bu goruntuler The Last Trophy "
                "otomatik Reels sablonunun cevirimdisi test onizlemesidir. "
                "Sizce bu yeni gelisme nasil gorunuyor?"
            ),
            "youtube_search_queries": [f"{story.title} official trailer"],
            "caption": f"{story.title}\n\n#thelasttrophy #oyunhaberleri #gamingturkiye",
            "source_credit": story.source,
        }
    else:
        assert client is not None
        script = generate_reel_script(client, cfg["gemini"]["text_model"], story, enriched_text)

    date_str = datetime.now().strftime("%Y-%m-%d")
    slug = _slugify(script.get("game_name") or story.title)
    reel_dir: Path = cfg["output_dir_abs"] / date_str / slug
    suffix = 1
    while reel_dir.exists():
        suffix += 1
        reel_dir = cfg["output_dir_abs"] / date_str / f"{slug}-{suffix}"
    reel_dir.mkdir(parents=True, exist_ok=True)

    (reel_dir / "script.json").write_text(
        json.dumps({"story": {"title": story.title, "url": story.url, "source": story.source}, "script": script}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    (reel_dir / "caption.txt").write_text(script["caption"], encoding="utf-8")

    audio_wav = reel_dir / "audio.wav"
    if dry_run_render:
        audio_dur = generate_test_audio(audio_wav, duration_sec=10.0)
    else:
        assert client is not None
        voice_name = voice_override or cfg["gemini"]["tts_voice"]
        audio_dur = synthesize_tts(
            client=client,
            model_name=cfg["gemini"]["tts_model"],
            voice_name=voice_name,
            style_prompt=cfg["gemini"]["tts_style_prompt"],
            narration=script["narration"],
            out_wav=audio_wav,
        )

    clips, hero_img = fetch_media_clips(
        youtube_urls=youtubes,
        search_queries=script.get("youtube_search_queries") or [f"{story.title} trailer"],
        image_urls=images,
        clips_dir=reel_dir / "clips",
        audio_duration=audio_dur,
        clip_count=int(cfg["video"].get("clip_count", 6)),
        frame_w=int(cfg["video"]["frame_width"]),
        frame_h=int(cfg["video"]["frame_height"]),
        fps=int(cfg["video"]["fps"]),
        steam_game_queries=script.get("steam_game_queries") or [script.get("game_name") or story.title],
        preferred_appid=story.steam_appid,
    )

    out_srt = reel_dir / "subtitles.srt"
    out_ass = reel_dir / "subtitles.ass"
    align_subtitles(
        audio_wav=audio_wav,
        narration=script["narration"],
        audio_duration=audio_dur,
        out_srt=out_srt,
        out_ass=out_ass,
        model_size=cfg["whisper"]["model_size"],
        compute_type=cfg["whisper"]["compute_type"],
        language=cfg["whisper"]["language"],
        ass_font_name=cfg["video"]["ass_font_name"],
    )

    overlay_png = build_overlay_png(
        out_png=reel_dir / "overlay.png",
        cfg=cfg,
        category_badge=script.get("category_badge", ""),
        headline=script["headline"],
        source_credit=script.get("source_credit") or story.source,
    )

    music_wav = _pick_music(cfg["music_dir_abs"])
    out_mp4 = render_reel_mp4(
        reel_dir=reel_dir,
        clips=clips,
        audio_wav=audio_wav,
        overlay_png=overlay_png,
        ass_path=out_ass,
        music_wav=music_wav,
        audio_duration=audio_dur,
        cfg=cfg,
    )
    render_cover_jpg(hero_img=hero_img, overlay_png=overlay_png, out_cover=reel_dir / "cover.jpg", cfg=cfg)

    if not dry_run_render:
        record_reel(
            db_path=db_path,
            url=story.url,
            title=story.title,
            game_name=script.get("game_name", ""),
            slug=reel_dir.name,
            output_dir=reel_dir,
            status="done",
            content_type=story.content_type,
        )

    print(f"[pipeline] TAMAMLANDI -> {out_mp4}")
    return reel_dir


def main() -> None:
    parser = argparse.ArgumentParser(description="The Last Trophy Automated Reels Pipeline")
    parser.add_argument("--count", type=int, default=1, help="Uretilecek Reels adedi")
    parser.add_argument("--url", type=str, default=None, help="Belirli bir haber linkinden uret")
    parser.add_argument("--voice", type=str, default=None, help="Gemini TTS ses adi (Charon, Fenrir, Puck)")
    parser.add_argument("--dry-run-render", action="store_true", help="Gemini API olmadan sablon testi yap")
    parser.add_argument("--mode", choices=["auto", "news", "indie"], default="auto", help="Icerik modu")
    parser.add_argument("--output-meta", type=str, default=None, help="Son uretilen Reels metadata JSON yolu")
    args = parser.parse_args()

    cfg = load_config()
    client = (
        None
        if args.dry_run_render
        else genai.Client(
            api_key=get_gemini_api_key(required=True),
            http_options={"api_version": "v1beta"},
        )
    )

    last_dir: Path | None = None
    for idx in range(args.count):
        print(f"\n=== Reels Uretimi {idx + 1}/{args.count} ===")
        last_dir = produce_one(
            cfg=cfg,
            client=client,
            dry_run_render=args.dry_run_render,
            custom_url=args.url if idx == 0 else None,
            voice_override=args.voice,
            mode=args.mode,
        )

    if args.output_meta and last_dir is not None:
        script_data = json.loads((last_dir / "script.json").read_text(encoding="utf-8"))
        meta = {
            "reel_dir": str(last_dir),
            "reel_mp4": str(last_dir / "reel.mp4"),
            "cover_jpg": str(last_dir / "cover.jpg"),
            "caption_txt": str(last_dir / "caption.txt"),
            "headline": script_data["script"]["headline"],
            "source_url": script_data["story"]["url"],
        }
        Path(args.output_meta).write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
