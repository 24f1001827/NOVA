"""Unit & integration tests for NOVA's provider-agnostic voice pipeline."""

from __future__ import annotations

import sys

import numpy as np
import pytest

from nova.config import NovaSettings
from nova.voice.audio_io import (
    BargeInAudioPlayer,
    VoiceActivityDetector,
    is_speech_like_attempt,
    normalize_wav_for_playback,
    pcm16_to_wav_bytes,
    wav_bytes_duration_seconds,
)
from nova.voice.session import parse_spoken_confirmation
from nova.voice.stt import clean_transcript
from nova.voice.tts import (
    ResilientTTSProvider,
    WindowsSapiTTS,
    clean_text_for_speech,
    speak_text_pipelined,
    split_into_speech_chunks,
)


def test_provider_agnostic_stt_and_tts_resolution() -> None:
    # No cloud keys -> automatically resolves both STT and TTS to 100% local offline
    offline = NovaSettings(_env_file=None, gemini_api_key=None, groq_api_key=None)
    assert offline.resolve_stt_provider() == "local"
    assert offline.resolve_tts_provider() == "local"

    # Gemini key only -> resolves STT and TTS to Gemini
    gem_only = NovaSettings(_env_file=None, gemini_api_key="AIza_test_key", groq_api_key=None)
    assert gem_only.resolve_stt_provider() == "gemini"
    assert gem_only.resolve_tts_provider() == "gemini"

    # Explicit override works even when multiple keys exist
    both_forced_local = NovaSettings(
        _env_file=None,
        gemini_api_key="AIza_test",
        groq_api_key="gsk_test",
        stt_provider="gemini",
        tts_provider="local",
    )
    assert both_forced_local.resolve_stt_provider() == "gemini"
    assert both_forced_local.resolve_tts_provider() == "local"


def test_wav_encoding_and_adaptive_vad() -> None:
    silence = np.zeros(16000, dtype=np.int16)
    wav_buf = pcm16_to_wav_bytes(silence.tobytes(), sample_rate=16000)
    assert abs(wav_bytes_duration_seconds(wav_buf) - 1.0) < 0.01

    # Simulate Groq Orpheus streaming WAV header (RIFF size & data size = 0xFFFFFFFF)
    streaming_wav = bytearray(wav_buf)
    streaming_wav[4:8] = b"\xff\xff\xff\xff"
    streaming_wav[40:44] = b"\xff\xff\xff\xff"
    assert abs(wav_bytes_duration_seconds(bytes(streaming_wav)) - 1.0) < 0.01
    fixed_wav, dur = normalize_wav_for_playback(bytes(streaming_wav), lead_in_ms=100)
    assert fixed_wav[4:8] != b"\xff\xff\xff\xff"
    assert abs(dur - 1.1) < 0.02

    vad = VoiceActivityDetector(base_threshold=0.015)
    quiet_frame = np.zeros(480, dtype=np.int16)
    loud_tone = (np.sin(np.linspace(0, 40, 480)) * 12000).astype(np.int16)

    assert not vad.is_speech(quiet_frame)
    assert vad.is_speech(loud_tone)

    # Simulate a boosted Windows laptop microphone array with 0.022 ambient room noise:
    # VAD must calibrate upward so 0.022 ambient hum is NOT treated as continuous speech!
    noisy_vad = VoiceActivityDetector(base_threshold=0.012)
    ambient_hum = (np.sin(np.linspace(0, 40, 480)) * (0.022 * 32768 * np.sqrt(2))).astype(np.int16)
    human_speech = (np.sin(np.linspace(0, 40, 480)) * (0.12 * 32768 * np.sqrt(2))).astype(np.int16)

    for _ in range(12):
        noisy_vad._recent_rms.append(0.022)

    is_voice_hum, _ = noisy_vad.observe_idle_frame(ambient_hum)
    assert not is_voice_hum
    is_voice_talk, talk_rms = noisy_vad.observe_idle_frame(human_speech)
    assert is_voice_talk
    # Once speaking (peak=talk_rms), dropping back to ambient_hum must register as silence!
    assert not noisy_vad.is_speech(ambient_hum, peak_rms=talk_rms)


def test_transcript_cleaning_and_spoken_confirmation_parser() -> None:
    assert clean_transcript("Thank you.") == ""
    assert clean_transcript("   Open   Notepad  and snap right ") == "Open Notepad and snap right"

    assert parse_spoken_confirmation("Yes, go ahead and do it.") is True
    assert parse_spoken_confirmation("yep!") is True
    assert parse_spoken_confirmation("No, cancel that right now.") is False
    assert parse_spoken_confirmation("hmm wait what folder is that") is None


def test_speech_like_mumble_distinguished_from_cough_or_hum() -> None:
    sr = 16000
    # 1. Short 0.15s loud door slam / cough -> must NOT trigger "Did you say something?"
    cough = np.zeros(sr, dtype=np.int16)
    cough[1000:3400] = (np.sin(np.linspace(0, 200, 2400)) * 18000).astype(np.int16)
    assert not is_speech_like_attempt(pcm16_to_wav_bytes(cough.tobytes(), sr), noise_floor=0.018)

    # 2. Steady unmodulated 1.2s fan hum -> must NOT trigger
    t_hum = np.linspace(0, 1.2, int(sr * 1.2))
    steady_hum = (np.sin(2 * np.pi * 120 * t_hum) * 3500).astype(np.int16)
    assert not is_speech_like_attempt(
        pcm16_to_wav_bytes(steady_hum.tobytes(), sr), noise_floor=0.018
    )

    # 3. Multi-syllable 1.2s mumbled speech envelope (3 vocal bursts separated by dips) -> MUST trigger!
    mumble = np.zeros(int(sr * 1.3), dtype=np.int16)
    for start_s in (0.1, 0.45, 0.85):
        s_idx = int(start_s * sr)
        e_idx = s_idx + int(0.25 * sr)
        mumble[s_idx:e_idx] = (np.sin(np.linspace(0, 400, e_idx - s_idx)) * 7500).astype(np.int16)
    assert is_speech_like_attempt(pcm16_to_wav_bytes(mumble.tobytes(), sr), noise_floor=0.018)


def test_markdown_speech_cleaning_and_sentence_chunking() -> None:
    md = (
        "### System Status\n"
        "- **CPU**: `32.4%` active\n"
        "```python\nprint('hello')\n```\n"
        "Check [Downloads](file:///C:/Downloads) for your report. "
        "This is a second longer sentence with commas, clauses, and extra details so we verify "
        "that chunk splitting keeps every piece comfortably under the character ceiling."
    )
    chunks = split_into_speech_chunks(md, max_chars=120)
    assert len(chunks) >= 3
    assert all(len(c) <= 120 for c in chunks)
    cleaned = clean_text_for_speech(md)
    assert "```" not in cleaned
    assert "**" not in cleaned
    assert "`" not in cleaned


def test_resilient_tts_fallback_and_pipelined_barge_in() -> None:
    tone_pcm = (np.sin(np.linspace(0, 20, 1600)) * 4000).astype(np.int16).tobytes()
    dummy_wav = pcm16_to_wav_bytes(tone_pcm, sample_rate=16000)

    class FailingCloudTTS:
        provider_name = "cloud"
        model_name = "failing-v1"

        def synthesize_wav(self, text: str) -> bytes:
            raise RuntimeError(f"Rate limit on: {text}")

    class MockLocalTTS:
        provider_name = "local"
        model_name = "mock-local"

        def __init__(self) -> None:
            self.calls: list[str] = []

        def synthesize_wav(self, text: str) -> bytes:
            self.calls.append(text)
            return dummy_wav

    class FakePlayer(BargeInAudioPlayer):
        def __init__(self, interrupt_on_chunk: int | None = None) -> None:
            super().__init__()
            self.played_count = 0
            self._interrupt_on = interrupt_on_chunk

        def play_wav_bytes(
            self,
            wav_bytes: bytes,
            *,
            interrupt_check=None,
            lead_in_ms: int = 0,
        ) -> bool:  # type: ignore[override]
            del wav_bytes, interrupt_check, lead_in_ms
            self.played_count += 1
            return self._interrupt_on is None or self.played_count < self._interrupt_on

    fallback = MockLocalTTS()
    resilient = ResilientTTSProvider(FailingCloudTTS(), fallback=fallback)

    # 1. Full completion via fallback
    player_ok = FakePlayer()
    done = speak_text_pipelined(
        "First sentence here. Second sentence follows. Third wraps up.",
        tts=resilient,
        player=player_ok,
    )
    assert done is True
    # Chunk 0 stays short (first sentence); remaining short sentences pack into 1 follow-up chunk
    assert player_ok.played_count == 2
    assert len(fallback.calls) == 2

    # 2. Mid-speech barge-in interruption stops after chunk 1
    player_barge = FakePlayer(interrupt_on_chunk=1)
    done_interrupted = speak_text_pipelined(
        "Sentence one. Sentence two. Sentence three.",
        tts=resilient,
        player=player_barge,
    )
    assert done_interrupted is False
    assert player_barge.played_count == 1


@pytest.mark.skipif(sys.platform != "win32", reason="Windows SAPI5 offline TTS test")
def test_windows_sapi_offline_tts_synthesizes_valid_wav() -> None:
    sapi = WindowsSapiTTS()
    wav_bytes = sapi.synthesize_wav("NOVA offline voice ready.")
    assert wav_bytes[:4] == b"RIFF"
    assert wav_bytes_duration_seconds(wav_bytes) > 0.2


def test_echo_adaptive_voice_barge_in_ignores_echo_and_triggers_on_user_speech() -> None:
    from nova.voice.audio_io import VoiceBargeInDetector

    detector = VoiceBargeInDetector(grace_frames=10, onset_frames=5, min_trigger_rms=0.06)
    # 1. Steady speaker echo (~0.035 RMS) should calibrate cleanly and never self-trigger
    echo_frame = (np.sin(np.linspace(0, 12, 480)) * 1600).astype(np.int16)
    for _ in range(25):
        assert detector.observe_frame(echo_frame) is False
    assert detector.triggered is False

    # 2. Single transient pop/cough (< 5 frames) should not trigger
    loud_frame = (np.sin(np.linspace(0, 12, 480)) * 7500).astype(np.int16)
    assert detector.observe_frame(loud_frame) is False
    assert detector.observe_frame(echo_frame) is False

    # 3. Sustained user speech over speaker echo triggers cleanly on frame 5
    triggered = False
    for _ in range(6):
        if detector.observe_frame(loud_frame):
            triggered = True
            break
    assert triggered is True

