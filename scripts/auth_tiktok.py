from __future__ import annotations

import argparse
import os
import subprocess
import urllib.parse
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import requests
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
GH_CMD = r"C:\Users\Samotorius\.gemini\config\plugins\github\skills\github\scripts\gh.cmd"
REPO = "atelierkinu-star/the-last-trophy-reels"
REDIRECT_URI = "http://localhost:8766/callback"


def _upsert_env(env_path: Path, updates: dict[str, str]) -> None:
    lines = env_path.read_text(encoding="utf-8").splitlines() if env_path.exists() else []
    out: list[str] = []
    seen: set[str] = set()
    for ln in lines:
        key = ln.split("=", 1)[0].strip() if "=" in ln else ""
        if key in updates:
            out.append(f"{key}={updates[key]}")
            seen.add(key)
        else:
            out.append(ln)
    for k, v in updates.items():
        if k not in seen:
            out.append(f"{k}={v}")
    env_path.write_text("\n".join(out) + "\n", encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description="One-time TikTok OAuth setup for The Last Trophy")
    parser.add_argument("--push-github", action="store_true", help="Also push TIKTOK_* secrets to GitHub Actions")
    args = parser.parse_args()

    load_dotenv(ROOT / ".env", override=True)
    client_key = (os.getenv("TIKTOK_CLIENT_KEY") or "").strip()
    client_secret = (os.getenv("TIKTOK_CLIENT_SECRET") or "").strip()
    if not (client_key and client_secret):
        raise RuntimeError(".env icinde TIKTOK_CLIENT_KEY ve TIKTOK_CLIENT_SECRET tanimli olmali.")

    auth_code: dict[str, str] = {}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            if "code" in q:
                auth_code["code"] = q["code"][0]
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write(b"<h2>TikTok baglantisi tamamlandi! Bu pencereyi kapatabilirsiniz.</h2>")
            else:
                self.send_response(400)
                self.end_headers()

        def log_message(self, *_args) -> None:
            pass

    params = urllib.parse.urlencode(
        {
            "client_key": client_key,
            "scope": "video.upload,video.publish",
            "response_type": "code",
            "redirect_uri": REDIRECT_URI,
            "state": "thelasttrophy",
        }
    )
    url = f"https://www.tiktok.com/v2/auth/authorize/?{params}"
    print("Tarayicida TikTok yetkilendirme sayfasi aciliyor...")
    webbrowser.open(url)

    server = HTTPServer(("localhost", 8766), Handler)
    while "code" not in auth_code:
        server.handle_request()

    tok_resp = requests.post(
        "https://open.tiktokapis.com/v2/oauth/token/",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        data={
            "client_key": client_key,
            "client_secret": client_secret,
            "code": auth_code["code"],
            "grant_type": "authorization_code",
            "redirect_uri": REDIRECT_URI,
        },
        timeout=20,
    )
    tok_resp.raise_for_status()
    refresh_token = tok_resp.json().get("refresh_token", "")
    if not refresh_token:
        raise RuntimeError(f"TikTok refresh_token alinamadi: {tok_resp.text}")

    updates = {
        "TIKTOK_CLIENT_KEY": client_key,
        "TIKTOK_CLIENT_SECRET": client_secret,
        "TIKTOK_REFRESH_TOKEN": refresh_token,
    }
    _upsert_env(ROOT / ".env", updates)
    print("TikTok credentials saved to .env (hidden).")

    if args.push_github:
        for k, v in updates.items():
            subprocess.run([GH_CMD, "secret", "set", k, "-R", REPO], input=v, text=True, check=True)
            print(f"GitHub secret updated: {k}")


if __name__ == "__main__":
    main()
