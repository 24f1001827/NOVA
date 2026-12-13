"""Provider-agnostic Speech-to-Text (STT) adapters: Gemini, Groq, and Local Offline."""

from __future__ import annotations

import base64
import io
from typing import Protocol

from nova.config import NovaSettings

_COMMON_SILENCE_HALLUCINATIONS = {
    "",
    ".",
    "..",
    "...",
    "you",
    "you.",
    "thank you",
    "thank you.",
    "thanks for watching",
    "thanks for watching!",
    "thanks for watching.",
    "subtitles by the amara.org community",
    "bye.",
}


def clean_transcript(raw_text: str) -> str:
    """Normalize STT output and filter common silence hallucinations."""
    cleaned = " ".join((raw_text or "").strip().split())
    if cleaned.lower() in _COMMON_SILENCE_HALLUCINATIONS:
        return ""
    return cleaned


class STTProvider(Protocol):
    """Protocol implemented by all NOVA Speech-to-Text engines."""

    provider_name: str
    model_name: str

    def transcribe(self, wav_bytes: bytes, *, language: str = "en") -> str:
        """Transcribe 16 kHz mono WAV audio bytes into plain text."""
        ...


class GeminiTranscribeSTT:
    """Google Gemini (`gemini-3.5-transcribe`) adapter via inline WAV Interactions API."""

    provider_name = "gemini"

    def __init__(self, *, api_key: str, model: str = "gemini-3.5-transcribe") -> None:
        from google import genai

        self._client = genai.Client(
            api_key=api_key,
            http_options={
                "api_version": "v1beta",
                "timeout": 8000,
                "retry_options": {"attempts": 1},
            },
        )
        self.model_name = model

    def transcribe(self, wav_bytes: bytes, *, language: str = "en") -> str:
        del language  # Gemini 3.5 Transcribe auto-detects spoken language
        b64_audio = base64.b64encode(wav_bytes).decode("utf-8")
        interaction = self._client.interactions.create(
            model=self.model_name,
            store=False,
            input=[
                {
                    "type": "audio",
                    "data": b64_audio,
                    "mime_type": "audio/wav",
                }
            ],
        )
        return clean_transcript(getattr(interaction, "output_text", "") or "")


class GroqWhisperSTT:
    """Groq LPU Whisper (`whisper-large-v3-turbo`) cloud adapter."""

    provider_name = "groq"

    def __init__(self, *, api_key: str, model: str = "whisper-large-v3-turbo") -> None:
        from groq import Groq

        self._client = Groq(api_key=api_key, max_retries=0, timeout=8.0)
        self.model_name = model

    def transcribe(self, wav_bytes: bytes, *, language: str = "en") -> str:
        kwargs: dict[str, object] = {
            "model": self.model_name,
            "file": ("utterance.wav", wav_bytes, "audio/wav"),
            "response_format": "text",
        }
        if language and language.strip():
            kwargs["language"] = language.strip()
        transcript = self._client.audio.transcriptions.create(**kwargs)  # type: ignore[arg-type]
        raw = transcript if isinstance(transcript, str) else getattr(transcript, "text", "")
        return clean_transcript(str(raw))


class LocalFasterWhisperSTT:
    """100% offline CPU Speech-to-Text adapter powered by `faster-whisper` (int8)."""

    provider_name = "local"

    def __init__(self, *, model_size: str = "base.en") -> None:
        self.model_name = f"faster-whisper/{model_size}"
        self._model_size = model_size
        self._model: object | None = None

    def _ensure_loaded(self) -> object:
        if self._model is None:
            try:
                from faster_whisper import WhisperModel  # type: ignore[import-not-found]
            except ImportError as exc:
                raise RuntimeError(
                    "Local offline STT requires 'faster-whisper'. "
                    "Install it with: uv pip install faster-whisper"
                ) from exc
            self._model = WhisperModel(
                self._model_size,
                device="cpu",
                compute_type="int8",
            )
        return self._model

    def transcribe(self, wav_bytes: bytes, *, language: str = "en") -> str:
        model = self._ensure_loaded()
        segments, _ = model.transcribe(  # type: ignore[attr-defined]
            io.BytesIO(wav_bytes),
            language=language or None,
            beam_size=1,
            vad_filter=True,
        )
        joined = " ".join(seg.text.strip() for seg in segments)
        return clean_transcript(joined)


class ResilientSTTProvider:
    """Multi-tier Speech-to-Text failover chain (e.g. Groq Whisper -> Gemini -> Local)."""

    def __init__(self, chain: list[STTProvider]) -> None:
        self._chain = list(chain)
        self._active_idx = 0
        self.provider_name = self._chain[0].provider_name
        self.model_name = self._chain[0].model_name

    def transcribe(self, wav_bytes: bytes, *, language: str = "en") -> str:
        first_err: Exception | None = None
        for idx in range(self._active_idx, len(self._chain)):
            candidate = self._chain[idx]
            try:
                text = candidate.transcribe(wav_bytes, language=language)
                if idx != self._active_idx:
                    self._active_idx = idx
                    self.provider_name = f"{candidate.provider_name} (fallback)"
                    self.model_name = candidate.model_name
                return text
            except Exception as exc:  # noqa: BLE001
                if first_err is None:
                    first_err = exc
                continue
        assert first_err is not None
        raise first_err


def _is_faster_whisper_installed() -> bool:
    import importlib.util

    return importlib.util.find_spec("faster_whisper") is not None


def build_stt_provider(settings: NovaSettings) -> STTProvider:
    """Instantiate the configured STTProvider with automatic failover in 'auto' mode."""
    selected = settings.resolve_stt_provider()
    if selected == "local":
        return LocalFasterWhisperSTT(model_size=settings.local_whisper_model)

    chain: list[STTProvider] = []
    if selected == "groq":
        assert settings.groq_api_key is not None
        chain.append(
            GroqWhisperSTT(
                api_key=settings.groq_api_key,
                model=settings.groq_stt_model,
            )
        )
        if settings.stt_provider == "auto" and settings.has_gemini_key:
            assert settings.gemini_api_key is not None
            chain.append(
                GeminiTranscribeSTT(
                    api_key=settings.gemini_api_key,
                    model=settings.gemini_stt_model,
                )
            )
    elif selected == "gemini":
        assert settings.gemini_api_key is not None
        chain.append(
            GeminiTranscribeSTT(
                api_key=settings.gemini_api_key,
                model=settings.gemini_stt_model,
            )
        )
        if settings.stt_provider == "auto" and settings.has_groq_key:
            assert settings.groq_api_key is not None
            chain.append(
                GroqWhisperSTT(
                    api_key=settings.groq_api_key,
                    model=settings.groq_stt_model,
                )
            )

    if _is_faster_whisper_installed():
        chain.append(LocalFasterWhisperSTT(model_size=settings.local_whisper_model))

    if len(chain) == 1:
        return chain[0]
    return ResilientSTTProvider(chain)
