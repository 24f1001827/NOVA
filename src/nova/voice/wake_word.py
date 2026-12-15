"""Lightweight wake-word gating ('Hey NOVA') with phonetic tolerance and active follow-up window."""

from __future__ import annotations

import re
import time

# Common Whisper phonetic variations when speaking 'Hey NOVA' quickly
_DEFAULT_WAKE_ALIASES = (
    "hey nova",
    "hi nova",
    "ok nova",
    "okay nova",
    "hello nova",
    "hey noah",
    "hey nava",
)

_SLEEP_PHRASES = {
    "stop",
    "stop listening",
    "never mind",
    "nevermind",
    "cancel",
    "that's all",
    "thats all",
    "bye",
    "goodbye",
    "go to sleep",
    "shut up",
}


_FALSE_POSITIVE_PREFIXES = (
    "nova scotia",
    "nova star",
    "nova launcher",
    "nova pro",
)


def extract_wake_command(
    transcript: str,
    wake_phrase: str = "hey nova",
) -> tuple[bool, str]:
    """Check if a transcript starts with or contains the wake phrase and strip it cleanly.

    Returns:
        (triggered, remaining_command)
        - ("Hey NOVA, open Calculator") -> (True, "open Calculator")
        - ("Hey NOVA")                  -> (True, "")
        - ("Pass me the notebook")      -> (False, "")
    """
    raw = (transcript or "").strip()
    if not raw:
        return False, ""

    low_raw = raw.lower()
    if any(low_raw.startswith(fp) for fp in _FALSE_POSITIVE_PREFIXES):
        return False, ""

    custom = " ".join(re.sub(r"[^\w\s]", " ", wake_phrase.lower()).split())
    candidates = [custom] if custom else []
    for alias in _DEFAULT_WAKE_ALIASES:
        if alias not in candidates:
            candidates.append(alias)
    # Match longer phrases first ('hey nova' before bare 'nova')
    candidates.sort(key=len, reverse=True)

    for phrase in candidates:
        tokens = phrase.split()
        # Allow punctuation/whitespace between wake words (e.g., "Hey, NOVA!")
        pattern = r"^\s*" + r"[\s,!?.-]+".join(re.escape(t) for t in tokens) + r"(?:[\s,!?.-]+|$)"
        match = re.match(pattern, raw, flags=re.IGNORECASE)
        if match:
            remainder = raw[match.end() :].lstrip(" ,.!?-:").strip()
            return True, remainder

    return False, ""


class WakeWordGate:
    """Manages wake-word activation with a natural follow-up grace window."""

    def __init__(
        self,
        *,
        enabled: bool = False,
        wake_phrase: str = "hey nova",
        followup_window_seconds: float = 18.0,
    ) -> None:
        self.enabled = enabled
        self.wake_phrase = wake_phrase
        self.followup_window_seconds = followup_window_seconds
        self._active_until = 0.0

    @property
    def in_followup_window(self) -> bool:
        return time.monotonic() < self._active_until

    def touch_active(self) -> None:
        """Extend the active follow-up conversation window after a completed voice turn."""
        if self.followup_window_seconds <= 0:
            self._active_until = 0.0
            return
        self._active_until = time.monotonic() + self.followup_window_seconds

    def reset(self) -> None:
        self._active_until = 0.0

    def filter_transcript(self, transcript: str) -> tuple[bool, str]:
        """Apply wake-word gating. Returns (should_process, command_text)."""
        if not self.enabled:
            return True, transcript.strip()

        triggered, remainder = extract_wake_command(transcript, self.wake_phrase)
        if triggered:
            self.touch_active()
            return True, remainder

        if self.in_followup_window:
            cleaned_lower = " ".join(re.sub(r"[^\w\s']", " ", transcript.lower()).split())
            if cleaned_lower in _SLEEP_PHRASES:
                self.reset()
                return False, ""
            self.touch_active()
            return True, transcript.strip()

        return False, ""
