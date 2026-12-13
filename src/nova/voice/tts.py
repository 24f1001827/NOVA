"""Provider-agnostic Text-to-Speech (TTS) with sentence pipelining and offline fallback."""

from __future__ import annotations

import base64
import re
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Protocol

from nova.config import NovaSettings
from nova.voice.audio_io import BargeInAudioPlayer


def clean_text_for_speech(markdown_text: str) -> str:
    """Convert markdown-formatted LLM responses into natural spoken prose."""
    text = markdown_text or ""
    # Replace fenced code blocks with a brief spoken note
    text = re.sub(r"```[\s\S]*?```", " I've displayed the code snippet on your screen. ", text)
    # Convert markdown links [label](url) -> label
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
    # Strip markdown table separator lines (e.g. |---|---|)
    text = re.sub(r"^\s*\|?[\s:=-]+\|[\s|:=-]*$", " ", text, flags=re.MULTILINE)
    text = re.sub(r"─{2,}", " ", text)
    # Strip inline code backticks, bold/italic markers, heading hashes, and table pipes
    text = text.replace("`", "")
    text = re.sub(r"\*{1,3}([^*]+)\*{1,3}", r"\1", text)
    text = re.sub(r"^#{1,6}\s*", "", text, flags=re.MULTILINE)
    text = re.sub(r"^\s*[-*•]\s+", "", text, flags=re.MULTILINE)
    text = text.replace("|", " ")
    # Collapse excess whitespace
    text = re.sub(r"\s+", " ", text).strip()
    return text


def split_into_speech_chunks(
    text: str,
    max_chars: int = 320,
    first_chunk_max_chars: int = 185,
) -> list[str]:
    """Split cleaned prose into natural chunks: fast first sentence, packed follow-up chunks.

    Keeping chunk 0 short preserves low time-to-first-audio, while merging subsequent short
    sentences up to `max_chars` cuts cloud TTS API calls in half (avoiding mid-reply rate limits).
    """
    cleaned = clean_text_for_speech(text)
    if not cleaned:
        return []

    raw_sentences = re.split(r"(?<=[.!?])\s+", cleaned)
    atomic: list[str] = []

    for sentence in raw_sentences:
        sentence = sentence.strip()
        if not sentence:
            continue
        limit = first_chunk_max_chars if not atomic else max_chars
        if len(sentence) <= limit:
            atomic.append(sentence)
            continue

        # Further split very long sentences along commas/semicolons/spaces
        clauses = re.split(r"(?<=[,;:])\s+", sentence)
        current = ""
        for clause in clauses:
            if not current:
                current = clause
            elif len(current) + 1 + len(clause) <= limit:
                current = f"{current} {clause}"
            else:
                atomic.append(current)
                current = clause
                limit = max_chars

        while len(current) > limit:
            split_at = current.rfind(" ", 0, limit)
            if split_at <= 0:
                split_at = limit
            atomic.append(current[:split_at].strip())
            current = current[split_at:].strip()
            limit = max_chars
        if current:
            atomic.append(current)

    if len(atomic) <= 1:
        return [c for c in atomic if c]

    # Keep chunk 0 fast; pack subsequent chunks up to max_chars to minimize API calls
    packed: list[str] = [atomic[0]]
    buf = ""
    for piece in atomic[1:]:
        if not buf:
            buf = piece
        elif len(buf) + 1 + len(piece) <= max_chars:
            buf = f"{buf} {piece}"
        else:
            packed.append(buf)
            buf = piece
    if buf:
        packed.append(buf)

    return [c for c in packed if c]


class TTSProvider(Protocol):
    """Protocol implemented by all NOVA Text-to-Speech engines."""

    provider_name: str
    model_name: str

    def synthesize_wav(self, text: str) -> bytes:
        """Synthesize a single spoken text chunk into 16-bit PCM RIFF WAV bytes."""
        ...


class GeminiSpeechTTS:
    """Google Gemini 3.8 TTS (`gemini-3.8-flash-lite-tts`) cloud adapter."""

    provider_name = "gemini"

    def __init__(
        self,
        *,
        api_key: str,
        model: str = "gemini-3.8-flash-lite-tts",
        voice: str = "Kore",
    ) -> None:
        from google import genai

        self._client = genai.Client(
            api_key=api_key,
            http_options={
                "api_version": "v1beta",
                "timeout": 5000,
                "retry_options": {"attempts": 1},
            },
        )
        self.model_name = f"{model}/{voice}"
        self._model = model
        self._voice = voice

    def synthesize_wav(self, text: str) -> bytes:
        interaction = self._client.interactions.create(
            model=self._model,
            store=False,
            input=[
                {
                    "type": "user_input",
                    "content": [{"type": "text", "text": text}],
                }
            ],
            response_format={"type": "audio"},
            generation_config={
                "speech_config": [{"voice": self._voice}],
            },
        )
        out_audio = getattr(interaction, "output_audio", None)
        if out_audio is None or not getattr(out_audio, "data", None):
            raise RuntimeError("Gemini TTS returned empty audio data.")
        return base64.b64decode(out_audio.data)


class GroqOrpheusTTS:
    """Groq Orpheus (`canopylabs/orpheus-v1-english`) expressive neural TTS adapter."""

    provider_name = "groq"

    def __init__(
        self,
        *,
        api_key: str,
        model: str = "canopylabs/orpheus-v1-english",
        voice: str = "troy",
    ) -> None:
        from groq import Groq

        # max_retries=0 prevents the Groq SDK from sleeping 20-40s on HTTP 429 Retry-After;
        # 9.0s timeout gives Orpheus enough headroom for longer chunks without premature fallback.
        self._client = Groq(api_key=api_key, max_retries=0, timeout=9.0)
        self.model_name = f"{model}/{voice}"
        self._model = model
        self._voice = voice

    def synthesize_wav(self, text: str) -> bytes:
        response = self._client.audio.speech.create(
            model=self._model,
            voice=self._voice,
            input=text,
            response_format="wav",
        )
        return response.read()


class WindowsSapiTTS:
    """100% local offline Windows SAPI5 synthesizer (zero extra RAM, zero network)."""

    provider_name = "local"
    model_name = "windows-sapi5"

    def synthesize_wav(self, text: str) -> bytes:
        if sys.platform != "win32":
            raise RuntimeError("WindowsSapiTTS is only available on Windows.")

        import pythoncom
        import win32com.client

        pythoncom.CoInitialize()
        try:
            voice = win32com.client.Dispatch("SAPI.SpVoice")
            stream = win32com.client.Dispatch("SAPI.SpFileStream")
            with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
                tmp_path = Path(tmp.name)
            try:
                # SSFMCreateForWrite = 3
                stream.Open(str(tmp_path), 3, False)
                voice.AudioOutputStream = stream
                voice.Rate = 1  # Slightly brisk, natural assistant cadence
                voice.Speak(text)
                stream.Close()
                return tmp_path.read_bytes()
            finally:
                tmp_path.unlink(missing_ok=True)
        finally:
            pythoncom.CoUninitialize()


class ResilientTTSProvider:
    """Wraps a primary cloud TTS with circuit-breaker failover to local offline TTS."""

    def __init__(
        self,
        primary: TTSProvider,
        fallback: TTSProvider | None = None,
    ) -> None:
        self._primary = primary
        self._fallback = fallback
        self._primary_disabled = False
        self.fallback_notice: str | None = None
        self.provider_name = primary.provider_name
        self.model_name = primary.model_name

    def synthesize_wav(self, text: str) -> bytes:
        if self._primary_disabled and self._fallback is not None:
            return self._fallback.synthesize_wav(text)

        last_exc: Exception | None = None
        for attempt in range(2):
            try:
                return self._primary.synthesize_wav(text)
            except Exception as exc:  # noqa: BLE001
                last_exc = exc
                err_txt = str(exc)
                is_transient = any(
                    tok in err_txt for tok in ("timed out", "Timeout", "429", "502", "503")
                )
                # Retry once briefly on transient timeout/burst rate-limit before switching voices
                if attempt == 0 and is_transient and "RESOURCE_EXHAUSTED" not in err_txt:
                    time.sleep(1.1)
                    continue
                break

        assert last_exc is not None
        if self._fallback is not None:
            err_txt = str(last_exc)
            if any(
                code in err_txt
                for code in (
                    "model_terms_required",
                    "401",
                    "403",
                    "404",
                    "429",
                    "RESOURCE_EXHAUSTED",
                    "model_not_found",
                )
            ):
                self._primary_disabled = True
                self.provider_name = f"{self._fallback.provider_name} (fallback)"
                self.model_name = self._fallback.model_name
                if "model_terms_required" in err_txt:
                    self.fallback_notice = (
                        "Groq Orpheus TTS requires one-time terms acceptance at "
                        "https://console.groq.com/playground?model=canopylabs%2Forpheus-v1-english "
                        f"— switched automatically to {self._fallback.provider_name} TTS."
                    )
                else:
                    self.fallback_notice = (
                        f"Primary TTS quota/auth error ({err_txt[:90]}) — "
                        f"switched automatically to {self._fallback.provider_name}/{self._fallback.model_name}."
                    )
            return self._fallback.synthesize_wav(text)
        raise last_exc


class _DaemonSynthJob:
    """Runs TTS synthesis on a daemon thread so Ctrl+C / Python exit never blocks on atexit."""

    def __init__(self, fn: Callable[[str], bytes], chunk: str) -> None:
        self._done = threading.Event()
        self._result: bytes = b""
        self._error: BaseException | None = None
        self._thread = threading.Thread(
            target=self._run,
            args=(fn, chunk),
            daemon=True,
            name="nova-tts-synth",
        )
        self._thread.start()

    def _run(self, fn: Callable[[str], bytes], chunk: str) -> None:
        try:
            self._result = fn(chunk)
        except BaseException as exc:  # noqa: BLE001
            self._error = exc
        finally:
            self._done.set()

    def done(self) -> bool:
        return self._done.is_set()

    def result(self) -> bytes:
        self._done.wait()
        if self._error is not None:
            raise self._error
        return self._result


def speak_text_pipelined(
    text: str,
    *,
    tts: TTSProvider,
    player: BargeInAudioPlayer,
    interrupt_check: Callable[[], bool] | None = None,
) -> bool:
    """Synthesize and play text sentence-by-sentence, prefetching sentence N+1 on a daemon thread.

    Returns True if playback finished naturally, or False if interrupted via barge-in.
    """
    chunks = split_into_speech_chunks(text)
    if not chunks:
        return True

    try:
        next_job = _DaemonSynthJob(tts.synthesize_wav, chunks[0])

        for idx in range(len(chunks)):
            # Poll in 15ms ticks so playback starts & barge-in responds almost instantaneously
            while not next_job.done():
                if interrupt_check is not None and interrupt_check():
                    player.stop()
                    return False
                time.sleep(0.015)

            wav_bytes = next_job.result()

            # Immediately kick off daemon prefetch of the next sentence while current one plays!
            if idx + 1 < len(chunks):
                next_job = _DaemonSynthJob(tts.synthesize_wav, chunks[idx + 1])

            completed = player.play_wav_bytes(
                wav_bytes,
                interrupt_check=interrupt_check,
                lead_in_ms=40 if idx == 0 else 0,
            )
            if not completed:
                return False

        return True
    finally:
        player.stop()


def build_tts_provider(settings: NovaSettings) -> TTSProvider:
    """Instantiate the configured TTSProvider with fast multi-tier fallback (Cloud -> Local)."""
    selected = settings.resolve_tts_provider()
    local_fallback: TTSProvider | None = WindowsSapiTTS() if sys.platform == "win32" else None

    if selected == "gemini":
        assert settings.gemini_api_key is not None
        gemini_tts: TTSProvider = GeminiSpeechTTS(
            api_key=settings.gemini_api_key,
            model=settings.gemini_tts_model,
            voice=settings.gemini_tts_voice,
        )
        # If Groq key is also present in 'auto' mode, chain Gemini -> Groq Orpheus -> Local SAPI!
        next_fallback: TTSProvider | None = local_fallback
        if settings.tts_provider == "auto" and settings.has_groq_key:
            assert settings.groq_api_key is not None
            groq_tts = GroqOrpheusTTS(
                api_key=settings.groq_api_key,
                model=settings.groq_tts_model,
                voice=settings.groq_tts_voice,
            )
            next_fallback = ResilientTTSProvider(groq_tts, fallback=local_fallback)
        return ResilientTTSProvider(gemini_tts, fallback=next_fallback)

    if selected == "groq":
        assert settings.groq_api_key is not None
        primary: TTSProvider = GroqOrpheusTTS(
            api_key=settings.groq_api_key,
            model=settings.groq_tts_model,
            voice=settings.groq_tts_voice,
        )
        next_fb: TTSProvider | None = local_fallback
        if settings.tts_provider == "auto" and settings.has_gemini_key:
            assert settings.gemini_api_key is not None
            gem_fb = GeminiSpeechTTS(
                api_key=settings.gemini_api_key,
                model=settings.gemini_tts_model,
                voice=settings.gemini_tts_voice,
            )
            next_fb = ResilientTTSProvider(gem_fb, fallback=local_fallback)
        return ResilientTTSProvider(primary, fallback=next_fb)

    if local_fallback is None:
        raise RuntimeError("No local offline TTS backend available on this platform.")
    return local_fallback
