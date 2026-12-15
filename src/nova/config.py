"""Centralized configuration and provider-agnostic runtime profiles for NOVA."""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

_PLACEHOLDER_KEYS = {
    "",
    "your_gemini_api_key_here",
    "your_groq_api_key_here",
}


def _is_valid_key(value: str | None) -> bool:
    return bool(value and value.strip() not in _PLACEHOLDER_KEYS)


def is_frozen_app() -> bool:
    """Return True when running inside a PyInstaller-packaged Windows .exe."""
    return bool(getattr(sys, "frozen", False))


def get_user_app_dir() -> Path:
    """Return persistent per-user config/data directory (%APPDATA%\\NOVA when frozen, repo root in dev)."""
    if is_frozen_app():
        base = Path(os.environ.get("APPDATA", str(Path.home() / "AppData" / "Roaming")))
        app_dir = base / "NOVA"
        app_dir.mkdir(parents=True, exist_ok=True)
        return app_dir
    return Path(__file__).resolve().parents[2]


def get_env_file_path() -> Path:
    """Return the active .env path, seeding from .env.example on first launch of a frozen .exe."""
    app_dir = get_user_app_dir()
    env_path = app_dir / ".env"
    if is_frozen_app() and not env_path.exists():
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            example = Path(meipass) / ".env.example"
            if example.exists():
                shutil.copy2(example, env_path)
    return env_path


class NovaSettings(BaseSettings):
    """Typed environment & runtime settings for NOVA (LLM, STT, TTS, Safety)."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        populate_by_name=True,
    )

    # API Keys
    gemini_api_key: str | None = Field(default=None, alias="GEMINI_API_KEY")
    groq_api_key: str | None = Field(default=None, alias="GROQ_API_KEY")

    # Cognitive Brain (LLM)
    gemini_model: str = Field(default="gemini-4-hydrogen", alias="NOVA_GEMINI_MODEL")
    groq_model: str = Field(default="openai/gpt-oss-120b", alias="NOVA_GROQ_MODEL")
    local_llm_model: str = Field(default="qwen2.5:3b", alias="NOVA_LOCAL_LLM_MODEL")
    ollama_base_url: str = Field(
        default="http://localhost:11434/v1", alias="NOVA_OLLAMA_BASE_URL"
    )
    provider: Literal["auto", "gemini", "groq", "local"] = Field(
        default="auto", alias="NOVA_PROVIDER"
    )

    # Voice — Speech-to-Text (Provider-Agnostic: gemini | groq | local | auto)
    stt_provider: Literal["auto", "gemini", "groq", "local"] = Field(
        default="auto", alias="NOVA_STT_PROVIDER"
    )
    stt_language: str = Field(default="en", alias="NOVA_STT_LANGUAGE")
    gemini_stt_model: str = Field(
        default="gemini-3.5-transcribe", alias="NOVA_GEMINI_STT_MODEL"
    )
    groq_stt_model: str = Field(
        default="whisper-large-v3-turbo", alias="NOVA_GROQ_STT_MODEL"
    )
    local_whisper_model: str = Field(
        default="base.en", alias="NOVA_LOCAL_WHISPER_MODEL"
    )

    # Voice — Text-to-Speech (Provider-Agnostic: gemini | groq | local | auto)
    tts_provider: Literal["auto", "gemini", "groq", "local"] = Field(
        default="auto", alias="NOVA_TTS_PROVIDER"
    )
    gemini_tts_model: str = Field(
        default="gemini-3.8-flash-lite-tts", alias="NOVA_GEMINI_TTS_MODEL"
    )
    gemini_tts_voice: str = Field(default="Kore", alias="NOVA_GEMINI_TTS_VOICE")
    groq_tts_model: str = Field(
        default="canopylabs/orpheus-v1-english", alias="NOVA_GROQ_TTS_MODEL"
    )
    groq_tts_voice: str = Field(default="troy", alias="NOVA_GROQ_TTS_VOICE")

    # Voice Activation & Global Hotkey
    ptt_hotkey: str = Field(default="ctrl+space", alias="NOVA_PTT_HOTKEY")
    vad_energy_threshold: float = Field(default=0.012, alias="NOVA_VAD_THRESHOLD")
    audio_output_device: str = Field(default="", alias="NOVA_AUDIO_OUTPUT")
    handsfree_enabled: bool = Field(default=True, alias="NOVA_HANDSFREE_ENABLED")
    wake_word: str = Field(default="hey nova", alias="NOVA_WAKE_WORD")
    show_floating_orb: bool = Field(default=True, alias="NOVA_SHOW_FLOATING_ORB")
    voice_barge_in: bool = Field(default=True, alias="NOVA_VOICE_BARGE_IN")
    conversation_timeout_seconds: float = Field(
        default=8.0, alias="NOVA_CONVERSATION_TIMEOUT"
    )

    # Safety & Storage
    data_dir: Path = Field(default=Path(".nova_data"), alias="NOVA_DATA_DIR")
    auto_approve_reversible: bool = Field(
        default=True, alias="NOVA_AUTO_APPROVE_REVERSIBLE"
    )
    max_steps: int = Field(default=12, alias="NOVA_MAX_STEPS")

    @property
    def has_gemini_key(self) -> bool:
        return _is_valid_key(self.gemini_api_key)

    @property
    def has_groq_key(self) -> bool:
        return _is_valid_key(self.groq_api_key)

    @property
    def resolved_data_dir(self) -> Path:
        path = self.data_dir
        if not path.is_absolute():
            path = get_user_app_dir() / path
        path.mkdir(parents=True, exist_ok=True)
        return path

    @property
    def db_path(self) -> Path:
        return self.resolved_data_dir / "nova.sqlite3"

    def resolve_provider(self) -> Literal["gemini", "groq", "local"]:
        """Select the active LLM reasoning provider."""
        if self.provider == "gemini":
            if not self.has_gemini_key:
                raise ValueError(
                    "NOVA_PROVIDER is set to 'gemini', but GEMINI_API_KEY is missing in .env."
                )
            return "gemini"
        if self.provider == "groq":
            if not self.has_groq_key:
                raise ValueError(
                    "NOVA_PROVIDER is set to 'groq', but GROQ_API_KEY is missing in .env."
                )
            return "groq"
        if self.provider == "local":
            return "local"

        if self.has_gemini_key:
            return "gemini"
        if self.has_groq_key:
            return "groq"
        return "local"

    def resolve_stt_provider(self) -> Literal["gemini", "groq", "local"]:
        """Select the active Speech-to-Text provider."""
        if self.stt_provider == "gemini":
            if not self.has_gemini_key:
                raise ValueError("NOVA_STT_PROVIDER='gemini' requires GEMINI_API_KEY.")
            return "gemini"
        if self.stt_provider == "groq":
            if not self.has_groq_key:
                raise ValueError("NOVA_STT_PROVIDER='groq' requires GROQ_API_KEY.")
            return "groq"
        if self.stt_provider == "local":
            return "local"

        # Auto: Groq Whisper (~200ms, 0 local RAM) -> Gemini Transcribe -> Local faster-whisper
        if self.has_groq_key:
            return "groq"
        if self.has_gemini_key:
            return "gemini"
        return "local"

    def resolve_tts_provider(self) -> Literal["gemini", "groq", "local"]:
        """Select the active Text-to-Speech provider."""
        if self.tts_provider == "gemini":
            if not self.has_gemini_key:
                raise ValueError("NOVA_TTS_PROVIDER='gemini' requires GEMINI_API_KEY.")
            return "gemini"
        if self.tts_provider == "groq":
            if not self.has_groq_key:
                raise ValueError("NOVA_TTS_PROVIDER='groq' requires GROQ_API_KEY.")
            return "groq"
        if self.tts_provider == "local":
            return "local"

        # Auto: Groq Orpheus (~300ms low-latency) -> Gemini TTS -> native offline Windows SAPI
        if self.has_groq_key:
            return "groq"
        if self.has_gemini_key:
            return "gemini"
        return "local"


def load_settings(env_file: Path | str | None = None) -> NovaSettings:
    """Load settings from %APPDATA%\\NOVA\\.env (frozen .exe) or project root .env (dev)."""
    if env_file is not None:
        return NovaSettings(_env_file=env_file)
    default_env = get_env_file_path()
    if default_env.exists():
        return NovaSettings(_env_file=default_env)
    return NovaSettings()
