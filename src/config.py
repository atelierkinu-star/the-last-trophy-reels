from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def load_config(config_path: Path | None = None) -> dict[str, Any]:
    """Load config.yaml and .env, resolving project-relative paths."""
    load_dotenv(PROJECT_ROOT / ".env", override=True)
    cfg_file = config_path or (PROJECT_ROOT / "config.yaml")
    with cfg_file.open("r", encoding="utf-8") as f:
        cfg: dict[str, Any] = yaml.safe_load(f)

    cfg["project_root"] = PROJECT_ROOT
    cfg["output_dir_abs"] = PROJECT_ROOT / cfg["output_dir"]
    cfg["db_path_abs"] = PROJECT_ROOT / cfg["db_path"]
    cfg["watermark_path_abs"] = PROJECT_ROOT / cfg["brand"]["watermark_path"]
    cfg["music_dir_abs"] = PROJECT_ROOT / "assets" / "music"
    return cfg


def get_gemini_api_key(required: bool = True) -> str:
    """Return GEMINI_API_KEY from environment/.env with clear Turkish validation."""
    load_dotenv(PROJECT_ROOT / ".env", override=True)
    key = (os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY") or "").strip().strip('"').strip("'")
    if not key or key == "BURAYA_API_ANAHTARINI_YAPISTIR":
        if required:
            raise RuntimeError(
                "GEMINI_API_KEY bulunamadi veya hala varsayilan metin duruyor. "
                f"Lutfen {PROJECT_ROOT / '.env'} dosyasini acip API anahtarini yapistirin ve Ctrl+S ile kaydedin."
            )
        return ""
    return key
