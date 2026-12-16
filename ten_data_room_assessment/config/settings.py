"""Application settings loaded from environment variables (and an optional .env file).

Credentials are never hardcoded. Every value has a safe default so the application
runs locally without modifying source code.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CONFIG_DIR = PROJECT_ROOT / "config"

load_dotenv(PROJECT_ROOT / ".env", override=False)


def _env_bool(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value is None or value.strip() == "":
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, "").strip() or default)
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, "").strip() or default)
    except ValueError:
        return default


def _env_path(name: str, default: Path) -> Path:
    value = os.getenv(name, "").strip()
    if not value:
        return default
    path = Path(value)
    return path if path.is_absolute() else PROJECT_ROOT / path


@dataclass(frozen=True)
class Settings:
    # --- AI provider -------------------------------------------------------
    api_key_present: bool
    model: str = "claude-opus-5-5"
    effort: str = "high"
    max_output_tokens: int = 32000
    request_timeout_seconds: float = 600.0
    sdk_max_retries: int = 3
    validation_max_attempts: int = 3
    use_structured_outputs: bool = True
    use_server_fallback: bool = True
    force_demo_mode: bool = False

    # --- Hosting -------------------------------------------------------------
    # True when running on a hosted platform (Railway sets RAILWAY_ENVIRONMENT).
    hosted: bool = False

    # --- Email notifications (Resend) ---------------------------------------
    resend_api_key: str = field(default="", repr=False)
    email_enabled: bool = True
    email_to: tuple[str, ...] = ("Info@tencapital.group",)
    email_from: str = "TEN Data Room Assessment <assessments@tencapital.group>"
    email_reply_to: str = ""
    email_demo_runs: bool = False
    email_attach_json: bool = True
    email_timeout_seconds: float = 30.0

    # --- Document handling -------------------------------------------------
    max_file_size_mb: int = 300
    max_supporting_documents: int = 15
    # Total uncompressed size read out of all ZIP uploads in one run (zip-bomb guard)
    max_archive_total_mb: int = 1000
    max_prompt_characters: int = 600_000
    max_images: int = 40
    low_text_threshold_chars: int = 80
    store_uploads: bool = False
    libreoffice_path: str = ""

    # --- Paths & branding --------------------------------------------------
    output_dir: Path = field(default_factory=lambda: PROJECT_ROOT / "output")
    logo_path: Path = field(default_factory=lambda: PROJECT_ROOT / "assets" / "logo.png")
    font_regular_path: Path | None = None
    font_bold_path: Path | None = None
    font_extrabold_path: Path | None = None
    scoring_config_path: Path = field(default_factory=lambda: CONFIG_DIR / "scoring_weights.json")
    requirements_config_path: Path = field(
        default_factory=lambda: CONFIG_DIR / "assessment_requirements.json"
    )

    @property
    def demo_mode(self) -> bool:
        """Demo mode runs when forced or when no API credential is configured."""
        return self.force_demo_mode or not self.api_key_present

    @property
    def email_configured(self) -> bool:
        """Emails go out only when enabled, a Resend key is set, and there is at least one recipient."""
        return self.email_enabled and bool(self.resend_api_key) and bool(self.email_to)

    @property
    def max_file_size_bytes(self) -> int:
        return self.max_file_size_mb * 1024 * 1024

    @property
    def max_archive_total_bytes(self) -> int:
        return self.max_archive_total_mb * 1024 * 1024


def _optional_font(name: str, default_file: str) -> Path | None:
    candidate = _env_path(name, PROJECT_ROOT / "assets" / "fonts" / default_file)
    return candidate if candidate.exists() else None


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings(
        api_key_present=bool(os.getenv("ANTHROPIC_API_KEY", "").strip()),
        model=os.getenv("ANTHROPIC_MODEL", "").strip() or "claude-opus-5-5",
        effort=os.getenv("ANTHROPIC_EFFORT", "").strip() or "high",
        max_output_tokens=_env_int("ANTHROPIC_MAX_OUTPUT_TOKENS", 32000),
        request_timeout_seconds=_env_float("ANTHROPIC_TIMEOUT_SECONDS", 600.0),
        sdk_max_retries=_env_int("ANTHROPIC_SDK_MAX_RETRIES", 3),
        validation_max_attempts=max(1, _env_int("AI_VALIDATION_MAX_ATTEMPTS", 3)),
        use_structured_outputs=_env_bool("ANTHROPIC_STRUCTURED_OUTPUTS", True),
        use_server_fallback=_env_bool("ANTHROPIC_SERVER_FALLBACK", True),
        force_demo_mode=_env_bool("DEMO_MODE", False),
        hosted=bool(os.getenv("RAILWAY_ENVIRONMENT", "").strip()) or _env_bool("HOSTED", False),
        resend_api_key=os.getenv("RESEND_API_KEY", "").strip(),
        email_enabled=_env_bool("EMAIL_NOTIFICATIONS", True),
        email_to=tuple(
            addr.strip()
            for addr in (os.getenv("NOTIFY_EMAIL_TO", "").strip() or "Info@tencapital.group").split(",")
            if addr.strip()
        ),
        email_from=os.getenv("NOTIFY_EMAIL_FROM", "").strip()
        or "TEN Data Room Assessment <assessments@tencapital.group>",
        email_reply_to=os.getenv("NOTIFY_EMAIL_REPLY_TO", "").strip(),
        email_demo_runs=_env_bool("EMAIL_DEMO_RUNS", False),
        email_attach_json=_env_bool("EMAIL_ATTACH_JSON", True),
        email_timeout_seconds=_env_float("EMAIL_TIMEOUT_SECONDS", 30.0),
        max_file_size_mb=_env_int("MAX_FILE_SIZE_MB", 300),
        max_supporting_documents=_env_int("MAX_SUPPORTING_DOCUMENTS", 15),
        max_archive_total_mb=_env_int("MAX_ARCHIVE_TOTAL_MB", 1000),
        max_prompt_characters=_env_int("MAX_PROMPT_CHARACTERS", 600_000),
        max_images=_env_int("MAX_VISION_IMAGES", 40),
        low_text_threshold_chars=_env_int("LOW_TEXT_THRESHOLD_CHARS", 80),
        store_uploads=_env_bool("STORE_UPLOADS", False),
        libreoffice_path=os.getenv("LIBREOFFICE_PATH", "").strip(),
        output_dir=_env_path("OUTPUT_DIR", PROJECT_ROOT / "output"),
        logo_path=_env_path("BRAND_LOGO_PATH", PROJECT_ROOT / "assets" / "logo.png"),
        font_regular_path=_optional_font("BRAND_FONT_REGULAR", "Inter-Regular.ttf"),
        font_bold_path=_optional_font("BRAND_FONT_BOLD", "Inter-Bold.ttf"),
        font_extrabold_path=_optional_font("BRAND_FONT_EXTRABOLD", "Inter-ExtraBold.ttf"),
    )
