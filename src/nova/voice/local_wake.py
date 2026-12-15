"""100% on-device local wake-word gatekeeper powered by faster-whisper tiny.en (int8 CPU).

Prevents background room conversations from being uploaded to cloud STT APIs or burning
free-tier rate limits until the wake phrase is actually detected locally on the laptop.
"""

from __future__ import annotations

import importlib.util
import io
from typing import Any

from nova.voice.wake_word import extract_wake_command


def is_local_wake_available() -> bool:
    """Return True if faster-whisper is installed for 100% offline wake-word gating."""
    return importlib.util.find_spec("faster_whisper") is not None


class LocalWakeWordVerifier:
    """Checks captured room utterances locally on CPU before any cloud STT call is made."""

    def __init__(self, model_size: str = "tiny.en") -> None:
        self._model_size = model_size
        self._model: Any | None = None
        self._load_failed = False

    @property
    def active(self) -> bool:
        return is_local_wake_available() and not self._load_failed

    def _ensure_model(self) -> Any | None:
        if self._load_failed or not is_local_wake_available():
            return None
        if self._model is None:
            try:
                from faster_whisper import WhisperModel  # type: ignore[import-not-found]

                self._model = WhisperModel(
                    self._model_size,
                    device="cpu",
                    compute_type="int8",
                )
            except Exception:  # noqa: BLE001
                self._load_failed = True
                return None
        return self._model

    def verify_wake_phrase(
        self,
        wav_bytes: bytes,
        *,
        wake_phrase: str = "hey nova",
    ) -> tuple[bool, str, bool]:
        """Run local tiny.en wake-word check.

        Returns:
            (triggered, local_transcript, verified_locally)
            - If faster-whisper is unavailable, returns (True, "", False) so caller can fall back.
            - If verified locally and NO wake word is present, returns (False, local_text, True)
              so the caller drops the audio immediately with ZERO cloud API calls!
        """
        model = self._ensure_model()
        if model is None:
            return True, "", False

        try:
            segments, _ = model.transcribe(
                io.BytesIO(wav_bytes),
                language="en",
                beam_size=1,
                vad_filter=False,
            )
            local_text = " ".join(seg.text.strip() for seg in segments).strip()
        except Exception:  # noqa: BLE001
            return True, "", False

        if not local_text:
            return False, "", True

        triggered, _remainder = extract_wake_command(local_text, wake_phrase)
        return triggered, local_text, True
