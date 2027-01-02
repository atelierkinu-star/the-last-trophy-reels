from __future__ import annotations

import json
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from google import genai
from google.genai import types

from src.news_fetcher import NewsCandidate


def _load_growth_block() -> str:
    """Load latest data-driven growth rules from data/growth_rules.json if available."""
    try:
        rules_path = Path(__file__).resolve().parent.parent / "data" / "growth_rules.json"
        if not rules_path.exists():
            return ""
        data = json.loads(rules_path.read_text(encoding="utf-8"))
        lines = []
        if data.get("prompt_tuning_rule"):
            lines.append(f"- Ana Strateji Kuralı: {data['prompt_tuning_rule']}")
        for pat in (data.get("winning_patterns") or [])[:2]:
            lines.append(f"- Kazanan Kalıp: {pat}")
        for imp in (data.get("top_improvements") or [])[:3]:
            lines.append(f"- İyileştirme: {imp}")
        if not lines:
            return ""
        return "\nVERİYE DAYALI OTOMATİK BÜYÜME KURALLARI (son performans analizinden):\n" + "\n".join(lines) + "\n"
    except Exception:
        return ""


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
    recent_types: list[str] | None = None,
) -> NewsCandidate:
    """Ask Gemini to pick the #1 highest-viral-potential story or hype indie spotlight."""
    if len(candidates) == 1:
        return candidates[0]

    cand_payload = [
        {
            "index": i,
            "type": c.content_type,
            "source": c.source,
            "title": c.title,
            "summary": c.summary[:280],
        }
        for i, c in enumerate(candidates)
    ]

    last_type = recent_types[0] if recent_types else "news"
    variety_hint = (
        "Son paylaşılan içerik bir HABER ('news') olduğu için bu turda özellikle yüksek hype potansiyelli, "
        "yaratıcı veya görsel olarak çarpıcı bir 'indie_spotlight' (bağımsız/yeni oyun tanıtımı) seçmeye öncelik ver!"
        if last_type == "news"
        else "Son içerik bağımsız oyun tanıtımı olduğu için büyük bir haber ('news') varsa onu, yoksa en dikkat çekici 'indie_spotlight' oyununu seç."
    )

    today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    prompt = (
        f"Bugünün tarihi: {today_str}.\n"
        "Sen 'The Last Trophy' adlı Türkçe Instagram Reels / TikTok / YouTube Shorts oyun sayfasının baş editörüsün.\n"
        "Görevin: Aşağıdaki adaylar arasından izleyicinin kaydırmayı durduracağı, en yüksek izlenme ve yorum potansiyeline sahip TEK bir içeriği seçmek.\n\n"
        "Seçim Kriterleri:\n"
        "1. SIKICI, sıradan, kurumsal veya küçük/niş haberleri ASLA seçme! Eğer haberler sıkıcıysa kesinlikle 'indie_spotlight' (yeni/yaklaşan bağımsız oyun tanıtımı) seç.\n"
        f"2. Çeşitlilik Kuralı: {variety_hint}\n"
        "3. Bağımsız oyunlarda görsel olarak etkileyici, ilginç mekanikli veya 'bunu kesin denemeliyim' dedirten hype oyunları öne çıkar.\n"
        "4. Eski eğitim hafızandaki çıkış tarihlerini değil, adayların başlık ve özetindeki güncel gerçekleri esas al.\n"
        "5. Daha önce işlenmiş şu başlıklarla aynı konuyu tekrar seçme:\n"
        f"{json.dumps(recent_titles, ensure_ascii=False)}\n\n"
        "Adaylar:\n"
        f"{json.dumps(cand_payload, ensure_ascii=False)}\n"
        f"{_load_growth_block()}\n"
        "Sadece JSON dön: {\"selected_index\": <int>, \"reason\": \"<kısa Türkçe açıklama>\"}"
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
    """Generate punchy 30-45s Turkish Reels script (news or hype indie spotlight)."""
    today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    grounding_rule = (
        f"BUGÜNÜN TARİHİ: {today_str}.\n"
        "KRİTİK GERÇEKLİK KURALI: Kendi eski eğitim hafızandaki çıkış tarihlerini veya varsayımlarını KESİNLİKLE kullanma! "
        "Haberin başlığı ve metnindeki gerçeklere ve zaman kipine %100 sadık kal. Örneğin bir oyunun satış rakamı "
        "('sold / sattı') veriliyorsa o oyun ÇIKMIŞTIR — asla 'çıkmadan önce' veya 'yakında çıkacak' gibi çelişkili "
        "ifadeler uydurma. Metinde olmayan detay veya tarih ekleme.\n\n"
    )
    if story.content_type == "indie_spotlight":
        role_block = (
            grounding_rule +
            "Sen 'The Last Trophy' Türkçe oyun sayfasının yaratıcı editörüsün.\n"
            "Aşağıdaki YENİ / BAĞIMSIZ OYUN için izleyicide merak ve HYPE uyandıran 30-45 saniyelik bir oyun tanıtımı Reels senaryosu yaz.\n\n"
            f"Oyun Adı: {story.title}\n"
            f"Steam Linki: {story.url}\n"
            f"Oyun Detayları: {enriched_text}\n\n"
            "İçerik Kuralları:\n"
            "- 'headline': Videonun üstünde duracak BÜYÜK HARF Türkçe manşet. En fazla 44 karakter, 1 veya 2 satır (satır bölmek için \\n kullan). Örnek: 'BU BAĞIMSIZ OYUN\\nHERKESİ ŞAŞIRTIYOR!'\n"
            "- 'narration': 85-110 kelimelik enerjik, samimi Türkçe erkek oyuncu dili. İlk cümle ilk 2 saniyede 'bunu kesin görmelisin' dedirten güçlü bir hype kancası olsun. Oyunun türünü, atmosferini, benzersiz oynanış mekaniğini ve çıkış durumunu (çıktı mı, yakında mı) heyecanlı anlat. Son cümlede 'İstek listene ekler misin?' gibi yoruma çeken bir soru sor. Emoji, hashtag, markdown (*, #) veya URL içermesin.\n"
            "- 'caption': Instagram/TikTok/Shorts açıklaması. Oyunun adı, kısa hype özeti, yorum sorusu ve #indieoyun #yenioyun #oyunönerisi #steam #thelasttrophy #gamingturkiye hashtagleri.\n"
        )
    else:
        role_block = (
            grounding_rule +
            "Sen 'The Last Trophy' Türkçe Instagram oyun haberleri sayfasının senaristisin.\n"
            "Aşağıdaki haberden 30-45 saniyelik enerjik, samimi ve viral bir Instagram Reels senaryosu yaz.\n\n"
            f"Kaynak: {story.source}\n"
            f"Başlık: {story.title}\n"
            f"URL: {story.url}\n"
            f"Detay Metni: {enriched_text}\n\n"
            "İçerik Kuralları:\n"
            "- 'headline': Videonun üstünde duracak BÜYÜK HARF Türkçe manşet. En fazla 44 karakter, 1 veya 2 satır (satır bölmek için \\n kullan). Örnek: 'DEV RPG OYUNUNDA\\nREKOR SATIŞ BAŞARISI!'\n"
            "- 'narration': Gemini TTS ile seslendirilecek 85-110 kelimelik doğal, enerjik, samimi Türkçe erkek oyuncu diliyle metin. İlk cümle ilk 2 saniyede dikkat çeken güçlü bir kanca (hook) olsun. Ardından haberin net gerçeklerini ver. Son cümlede mutlaka izleyiciyi yoruma çeken kısa bir soru (CTA) sor. KESİNLİKLE emoji, hashtag, markdown (*, #), parantez içi yönerge veya URL içermesin.\n"
            "- 'caption': Instagram açıklaması. Kısa özet + yorum sorusu + en altta Türkçe ve global oyun hashtagleri (#thelasttrophy #oyunhaberleri #gamingturkiye ...).\n"
        )

    prompt = (
        f"{role_block}"
        "- KRİTİK: Tüm Türkçe alanlarda (headline, narration, caption) eksiksiz ve doğru Türkçe karakterler (ç, ğ, ı, İ, ö, ş, ü) kullan. Asla Türkçe karakterleri İngilizce karşılıklarıyla (İ yerine I, Ğ yerine G, Ş yerine S, Ç yerine C, Ö yerine O, Ü yerine U) değiştirme.\n"
        "- 'steam_game_queries': SADECE haberdeki oyunun TAM İngilizce adını içeren liste (oyun Steam'de yoksa veya henüz çıkmadıysa boş liste [] döndür; ASLA eski bir devam oyununu örn. GTA 6 yerine Grand Theft Auto V yazma).\n"
        "- 'youtube_search_queries': Haberdeki oyunun resmi fragmanı veya oynanış videosunu bulmak için 3 adet net İngilizce arama sorgusu listesi (örn: ['Grand Theft Auto VI Trailer 1', 'GTA 6 official trailer', 'Grand Theft Auto 6 gameplay']).\n"
        "- 'game_name': Oyunun veya konunun kısa adı.\n"
        "- 'source_credit': Kaynak adı (örn: 'Steam Indie', 'IGN', 'VGC').\n"
        f"{_load_growth_block()}\n"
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
