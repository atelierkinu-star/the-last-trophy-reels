from __future__ import annotations

import json
import re
import time
from typing import Any

from google import genai
from google.genai import types

from src.news_fetcher import NewsCandidate


def _parse_json_response(text: str) -> dict[str, Any]:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    return json.loads(cleaned)


def _is_transient_gemini_error(exc: Exception) -> bool:
    msg = str(exc).upper()
    return any(code in msg for code in ("503", "UNAVAILABLE", "429", "RESOURCE_EXHAUSTED", "500", "INTERNAL"))


def _generate_with_retry(
    client: genai.Client,
    model_name: str,
    contents: str,
    config: types.GenerateContentConfig,
    fallback_models: tuple[str, ...] = ("gemini-3.5-flash-lite", "gemini-3.1-flash-lite"),
):
    """Call Gemini generate_content with exponential-backoff retries and fallback models."""
    models_to_try = [model_name] + [m for m in fallback_models if m != model_name]
    delays = (6, 15)
    last_exc: Exception | None = None

    for m in models_to_try:
        for attempt in range(3):
            try:
                return client.models.generate_content(model=m, contents=contents, config=config)
            except Exception as exc:
                last_exc = exc
                if not _is_transient_gemini_error(exc):
                    raise
                if attempt < len(delays):
                    wait_s = delays[attempt]
                    print(f"[script_writer] Gemini gecici hata ({m}, deneme {attempt + 1}/3), {wait_s}s bekleniyor...")
                    time.sleep(wait_s)
                else:
                    print(f"[script_writer] {m} yanit vermedi, sonraki yedek modele geciliyor...")

    assert last_exc is not None
    raise last_exc


def select_best_story(
    client: genai.Client,
    model_name: str,
    candidates: list[NewsCandidate],
    recent_titles: list[str],
) -> NewsCandidate:
    """Ask Gemini to pick the #1 highest-viral-potential gaming news story."""
    if len(candidates) == 1:
        return candidates[0]

    cand_payload = [
        {
            "index": i,
            "source": c.source,
            "lang": c.lang,
            "title": c.title,
            "summary": c.summary[:280],
        }
        for i, c in enumerate(candidates)
    ]

    prompt = (
        "Sen 'The Last Trophy' adli Turkce Instagram oyun haberleri sayfasinin bas editorusun.\n"
        "Gorevin: Asagidaki guncel oyun haberleri listesinden Instagram Reels olarak en yuksek "
        "izlenme ve yorum potansiyeline sahip TEK bir haberi secmek.\n\n"
        "Secim Kriterleri:\n"
        "1. Buyuk AAA duyurulari, cikis tarihleri, ucretsiz oyunlar, buyuk guncellemeler, PlayStation/Xbox/PC/Nintendo "
        "gundemi veya Turk oyuncularin cok ilgisini cekecek haberlere oncelik ver.\n"
        "2. Donanim incelemesi, basit rehber/walkthrough veya cok dar/niş mobil reklamlardan kacin.\n"
        "3. Daha once islenmis su basliklarla ayni konuyu tekrar secme:\n"
        f"{json.dumps(recent_titles, ensure_ascii=False)}\n\n"
        "Aday Haberler:\n"
        f"{json.dumps(cand_payload, ensure_ascii=False)}\n\n"
        "Sadece JSON don: {\"selected_index\": <int>, \"reason\": \"<kisa Turkce aciklama>\"}"
    )

    resp = _generate_with_retry(
        client=client,
        model_name=model_name,
        contents=prompt,
        config=types.GenerateContentConfig(
            response_mime_type="application/json",
            temperature=0.3,
        ),
    )
    data = _parse_json_response(resp.text)
    idx = int(data.get("selected_index", 0))
    if idx < 0 or idx >= len(candidates):
        idx = 0
    print(f"[script_writer] Secilen haber [{idx}]: {candidates[idx].title} ({data.get('reason', '')})")
    return candidates[idx]


def generate_reel_script(
    client: genai.Client,
    model_name: str,
    story: NewsCandidate,
    enriched_text: str,
) -> dict[str, Any]:
    """Generate punchy 30-45s Turkish Reels script, headline, YouTube queries, and Instagram caption."""
    prompt = (
        "Sen 'The Last Trophy' Türkçe Instagram oyun haberleri sayfasının senaristisin.\n"
        "Aşağıdaki haberden 30-45 saniyelik enerjik, samimi ve viral bir Instagram Reels senaryosu yaz.\n\n"
        f"Kaynak: {story.source}\n"
        f"Başlık: {story.title}\n"
        f"URL: {story.url}\n"
        f"Detay Metni: {enriched_text}\n\n"
        "Kurallar:\n"
        "- KRİTİK: Tüm Türkçe alanlarda (headline, narration, caption) eksiksiz ve doğru Türkçe karakterler (ç, ğ, ı, İ, ö, ş, ü) kullan. Asla Türkçe karakterleri İngilizce karşılıklarıyla (İ yerine I, Ğ yerine G, Ş yerine S, Ç yerine C, Ö yerine O, Ü yerine U) değiştirme.\n"
        "- 'headline': Videonun üstünde duracak BÜYÜK HARF Türkçe manşet. En fazla 44 karakter, 1 veya 2 satır (satır bölmek için \\n kullanabilirsin). Örnek: 'GTA 6 İÇİN YENİ\\nÇIKIŞ TARİHİ SIZDI!'\n"
        "- 'narration': Gemini TTS ile seslendirilecek 85-110 kelimelik doğal, enerjik, samimi Türkçe erkek oyuncu diliyle metin. "
        "İlk cümle ilk 2 saniyede dikkat çeken güçlü bir kanca (hook) olsun. Ardından haberin net gerçeklerini ver. "
        "Son cümlede mutlaka izleyiciyi yoruma çeken kısa bir soru (CTA) sor. "
        "KESİNLİKLE emoji, hashtag, markdown (*, #), parantez içi yönerge veya URL içermesin; sadece akıcı konuşma metni olsun.\n"
        "- 'steam_game_queries': Steam mağazasında resmi oynanış fragmanı bulunan, haberle en alakalı 3 adet İngilizce oyun adı listesi. (Haberdeki oyun henüz Steam'de yoksa — örn. GTA 6 veya Metro 2039 — aynı serinin ana oyununu yaz: 'Grand Theft Auto V', 'Metro Exodus'. Genel PlayStation/Xbox/sektör haberi ise o platformun öne çıkan AAA oyunlarını yaz: 'God of War Ragnarök', 'Marvel\\'s Spider-Man 2', 'Halo Infinite').\n"
        "- 'youtube_search_queries': Haberdeki oyunun resmi fragmanı veya oynanış videosunu YouTube'da bulmak için 3 adet İngilizce arama sorgusu listesi.\n"
        "- 'caption': Instagram açıklaması. Kısa özet + yorum sorusu + en altta Türkçe ve global oyun hashtagleri (#thelasttrophy #oyunhaberleri #gamingturkiye ...).\n"
        "- 'game_name': Haberin odaklandığı oyunun veya konunun kısa adı.\n"
        "- 'source_credit': Kaynak adı (örn: 'IGN', 'VGC', 'PlayStation Blog').\n\n"
        "Sadece geçerli JSON formatında yanıt ver."
    )

    resp = _generate_with_retry(
        client=client,
        model_name=model_name,
        contents=prompt,
        config=types.GenerateContentConfig(
            response_mime_type="application/json",
            temperature=0.65,
        ),
    )
    script = _parse_json_response(resp.text)
    required_keys = {
        "game_name",
        "headline",
        "narration",
        "youtube_search_queries",
        "caption",
        "source_credit",
    }
    missing = required_keys - set(script.keys())
    if missing:
        raise ValueError(f"Gemini script JSON eksik alanlar iceriyor: {missing}")
    return script
