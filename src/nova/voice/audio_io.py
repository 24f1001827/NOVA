"""Low-latency microphone capture, percentile-calibrated VAD, WAV helpers, and barge-in playback."""

from __future__ import annotations

import collections
import contextlib
import io
import queue
import sys
import tempfile
import threading
import time
import wave
from collections.abc import Callable
from pathlib import Path
from typing import Self

import numpy as np


def pcm16_to_wav_bytes(pcm_bytes: bytes, sample_rate: int = 16000, channels: int = 1) -> bytes:
    """Wrap raw 16-bit signed little-endian PCM bytes into an in-memory RIFF WAV buffer."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm_bytes)
    return buf.getvalue()


def wav_bytes_duration_seconds(wav_bytes: bytes) -> float:
    """Compute true duration in seconds of a WAV buffer (safe for 0xFFFFFFFF streaming headers)."""
    if not wav_bytes:
        return 0.0
    try:
        with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
            rate = wf.getframerate()
            channels = wf.getnchannels()
            sampwidth = wf.getsampwidth()
            raw = wf.readframes(wf.getnframes())
    except (wave.Error, EOFError, ValueError, OSError):
        return 0.0
    bytes_per_sec = rate * channels * sampwidth
    return (len(raw) / float(bytes_per_sec)) if bytes_per_sec else 0.0


def normalize_wav_for_playback(wav_bytes: bytes, *, lead_in_ms: int = 0) -> tuple[bytes, float]:
    """Rewrite streaming (0xFFFFFFFF) or mono WAVs into a standard fixed-header RIFF WAV + duration."""
    if not wav_bytes:
        return b"", 0.0
    try:
        with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
            channels = wf.getnchannels()
            sampwidth = wf.getsampwidth()
            samplerate = wf.getframerate()
            raw_frames = wf.readframes(wf.getnframes())
    except (wave.Error, EOFError, ValueError, OSError):
        return b"", 0.0

    if sampwidth != 2:
        raise ValueError(f"Unsupported WAV sample width: {sampwidth * 8}-bit (expected 16-bit).")

    samples = np.frombuffer(raw_frames, dtype=np.int16)
    if samples.size == 0:
        return b"", 0.0

    if channels > 1:
        samples = samples.reshape(-1, channels)
        out_channels = channels
    else:
        # Stereo 2-channel layout ensures smooth Windows Bluetooth A2DP playback
        samples = np.repeat(samples.reshape(-1, 1), 2, axis=1)
        out_channels = 2

    if lead_in_ms > 0:
        lead_pad = np.zeros(
            (int(samplerate * (lead_in_ms / 1000.0)), out_channels),
            dtype=np.int16,
        )
        samples = np.vstack((lead_pad, samples))

    duration_s = samples.shape[0] / float(samplerate)
    clean_wav = pcm16_to_wav_bytes(
        samples.tobytes(),
        sample_rate=samplerate,
        channels=out_channels,
    )
    return clean_wav, duration_s


def frame_rms_normalized(pcm16_frame: np.ndarray) -> float:
    """Calculate normalized [0.0, 1.0] root-mean-square energy of an int16 audio frame."""
    if pcm16_frame.size == 0:
        return 0.0
    float_samples = pcm16_frame.astype(np.float32) / 32768.0
    return float(np.sqrt(np.mean(np.square(float_samples))))


def is_speech_like_attempt(wav_bytes: bytes, noise_floor: float = 0.015) -> bool:
    """Distinguish a multi-syllable mumbled human utterance from a short cough, knock, or hum.

    Requires >= ~0.55s of active energy above the room floor with syllable-like modulation,
    so single impulsive noises (pen drop, cough, door click) are ignored silently.
    """
    if not wav_bytes:
        return False

    try:
        with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
            rate = wf.getframerate()
            raw = wf.readframes(wf.getnframes())
    except (wave.Error, EOFError, ValueError, OSError):
        return False

    samples = np.frombuffer(raw, dtype=np.int16)
    frame_len = max(160, int(rate * 0.03))
    n_frames = samples.size // frame_len
    if n_frames < 18:
        return False

    frames = samples[: n_frames * frame_len].reshape(n_frames, frame_len)
    rms_series = [frame_rms_normalized(f) for f in frames]

    active_bar = max(0.012, noise_floor * 1.75 + 0.006)
    dip_bar = max(0.009, active_bar * 0.72)

    active_frames = sum(1 for r in rms_series if r >= active_bar)
    active_seconds = active_frames * 0.03
    if active_seconds < 0.54 or active_seconds > 7.0:
        return False

    # Count distinct vocal bursts / syllable peaks separated by brief dips
    bursts = 0
    in_burst = False
    for r in rms_series:
        if not in_burst and r >= active_bar:
            bursts += 1
            in_burst = True
        elif in_burst and r < dip_bar:
            in_burst = False

    # Multi-syllable mumbles have >= 2 bursts (or >= 0.8s sustained modulation with variance)
    if bursts >= 2:
        return True
    active_vals = [r for r in rms_series if r >= active_bar]
    if len(active_vals) >= 26:
        mean_r = float(np.mean(active_vals))
        std_r = float(np.std(active_vals))
        # Reject flat steady fan/hum (very low coefficient of variation)
        return mean_r > 0 and (std_r / mean_r) > 0.18
    return False


class VoiceActivityDetector:
    """Adaptive percentile noise-floor VAD handling both quiet headsets and +20dB laptop arrays."""

    def __init__(self, base_threshold: float = 0.015) -> None:
        self.base_threshold = max(0.006, base_threshold)
        self._recent_rms: collections.deque[float] = collections.deque(maxlen=70)
        self._noise_floor = self.base_threshold

    @property
    def noise_floor(self) -> float:
        if len(self._recent_rms) >= 6:
            # 30th percentile tracks ambient room/fan hum reliably upward AND downward
            return float(np.percentile(np.fromiter(self._recent_rms, dtype=np.float32), 30))
        return self._noise_floor

    @property
    def onset_threshold(self) -> float:
        """Energy required to initiate a new speech segment."""
        floor = self.noise_floor
        return max(self.base_threshold, floor * 2.1 + 0.012)

    def offset_threshold(self, utterance_peak_rms: float) -> float:
        """Hysteresis threshold below which trailing frames count as end-of-speech silence."""
        floor = self.noise_floor
        ambient_ceiling = floor * 1.55 + 0.006
        peak_drop = utterance_peak_rms * 0.28
        return max(ambient_ceiling, min(self.onset_threshold * 0.85, peak_drop))

    def observe_idle_frame(self, pcm16_frame: np.ndarray) -> tuple[bool, float]:
        """Update ambient estimator during idle listening and check for speech onset."""
        rms = frame_rms_normalized(pcm16_frame)
        threshold = self.onset_threshold
        is_voice = rms >= threshold
        if not is_voice or len(self._recent_rms) < 10:
            self._recent_rms.append(rms)
            self._noise_floor = self.noise_floor
        return is_voice, rms

    def is_speech(self, pcm16_frame: np.ndarray, *, peak_rms: float | None = None) -> bool:
        """Classify a frame as speech (using hysteresis offset threshold once speaking)."""
        if peak_rms is None:
            is_voice, _ = self.observe_idle_frame(pcm16_frame)
            return is_voice
        rms = frame_rms_normalized(pcm16_frame)
        if rms < self.offset_threshold(peak_rms):
            self._recent_rms.append(rms)
            return False
        return True


_BLUETOOTH_OUTPUT_HINTS = (
    "bluetooth",
    "headphones",
    "headset",
    "earbuds",
    "airpods",
    "buds",
    "duopods",
    "wireless",
    "hands-free",
)


def is_bluetooth_audio_device(device_name: str) -> bool:
    """Detect Bluetooth output endpoints that need A2DP wake-up padding and HFP mic avoidance."""
    low = (device_name or "").lower()
    return any(hint in low for hint in _BLUETOOTH_OUTPUT_HINTS)


def resolve_input_device() -> int | None:
    """Select the best microphone, avoiding Bluetooth HFP mics that mute Windows A2DP stereo output."""
    try:
        import sounddevice as sd

        default_in = sd.query_devices(kind="input")
        default_name = str(default_in.get("name", ""))
        if not is_bluetooth_audio_device(default_name):
            return None  # Default laptop/USB mic is already safe for Bluetooth A2DP playback!

        # Default mic is a Bluetooth Hands-Free AG mic; prefer built-in laptop mic so A2DP stays alive
        devices = sd.query_devices()
        for idx, dev in enumerate(devices):
            if dev.get("max_input_channels", 0) <= 0:
                continue
            name = str(dev.get("name", ""))
            low = name.lower()
            if not is_bluetooth_audio_device(name) and any(
                k in low for k in ("microphone array", "realtek", "internal", "mic")
            ):
                return idx
    except Exception:  # noqa: BLE001
        return None
    return None


class MicrophoneRecorder:
    """Captures 16 kHz mono 16-bit PCM audio for Push-to-Talk and Hands-Free VAD modes."""

    SAMPLE_RATE = 16000
    FRAME_MS = 30
    FRAME_SAMPLES = int(SAMPLE_RATE * FRAME_MS / 1000)  # 480 samples per 30ms frame

    def __init__(self, vad_threshold: float = 0.015) -> None:
        self.vad = VoiceActivityDetector(base_threshold=vad_threshold)

    def record_push_to_talk(
        self,
        *,
        is_key_down: Callable[[], bool],
        force_toggle: bool = False,
        manual_stop_check: Callable[[], bool] | None = None,
        max_seconds: float = 30.0,
        silence_stop_seconds: float = 1.1,
    ) -> bytes | None:
        """Record audio via Hold-to-Talk OR Quick-Tap-to-Toggle (auto-stops on silence or 2nd tap)."""
        import sounddevice as sd

        audio_q: queue.Queue[np.ndarray] = queue.Queue()

        def _callback(indata: np.ndarray, _frames: int, _time_info: object, _status: object) -> None:
            audio_q.put(indata.copy().reshape(-1))

        captured: list[np.ndarray] = []
        start_time = time.monotonic()
        toggle_mode = force_toggle
        released_once = force_toggle
        speech_seen = False
        peak_rms = 0.0
        silent_frames = 0
        max_silent_frames = int((silence_stop_seconds * 1000) / self.FRAME_MS)

        with sd.InputStream(
            device=resolve_input_device(),
            samplerate=self.SAMPLE_RATE,
            channels=1,
            dtype="int16",
            blocksize=self.FRAME_SAMPLES,
            callback=_callback,
        ):
            while (time.monotonic() - start_time) < max_seconds:
                elapsed = time.monotonic() - start_time
                key_down = is_key_down()

                if not released_once and not key_down:
                    released_once = True
                    if elapsed < 0.40:
                        toggle_mode = True
                    else:
                        break

                if (
                    toggle_mode
                    and released_once
                    and elapsed > 0.50
                    and (key_down or (manual_stop_check is not None and manual_stop_check()))
                ):
                    while is_key_down():
                        time.sleep(0.02)
                    break

                try:
                    frame = audio_q.get(timeout=0.05)
                except queue.Empty:
                    continue

                captured.append(frame)
                if toggle_mode:
                    rms = frame_rms_normalized(frame)
                    # Calibrate ambient noise over the first 5 frames (~150ms) if needed
                    if elapsed < 0.18 and not speech_seen:
                        self.vad.observe_idle_frame(frame)
                        continue

                    if not speech_seen:
                        is_voice, _ = self.vad.observe_idle_frame(frame)
                        if is_voice:
                            speech_seen = True
                            peak_rms = rms
                    else:
                        peak_rms = max(peak_rms, rms)
                        if self.vad.is_speech(frame, peak_rms=peak_rms):
                            silent_frames = 0
                        else:
                            silent_frames += 1
                            if silent_frames >= max_silent_frames:
                                break

                    if not speech_seen and elapsed > 7.0:
                        return None

            while not audio_q.empty():
                captured.append(audio_q.get_nowait())

        if not captured:
            return None

        full_pcm = np.concatenate(captured)
        if (full_pcm.size / self.SAMPLE_RATE) < 0.25:
            return None
        return pcm16_to_wav_bytes(full_pcm.tobytes(), sample_rate=self.SAMPLE_RATE)

    def record_hands_free_utterance(
        self,
        *,
        manual_send_check: Callable[[], bool] | None = None,
        cancel_check: Callable[[], bool] | None = None,
        on_speech_start: Callable[[], None] | None = None,
        on_audio_level: Callable[[float], None] | None = None,
        silence_stop_seconds: float = 1.0,
        max_wait_seconds: float | None = None,
        max_utterance_seconds: float = 18.0,
    ) -> bytes | None:
        """Calibrate ambient floor, wait for speech onset, and auto-stop cleanly on trailing silence."""
        import sounddevice as sd

        audio_q: queue.Queue[np.ndarray] = queue.Queue()

        def _callback(indata: np.ndarray, _frames: int, _time_info: object, _status: object) -> None:
            audio_q.put(indata.copy().reshape(-1))

        preroll: collections.deque[np.ndarray] = collections.deque(maxlen=12)  # 360ms pre-roll
        utterance: list[np.ndarray] = []
        triggered = False
        consecutive_speech = 0
        silent_frames = 0
        peak_rms = 0.0
        calibration_frames = 8  # ~240ms ambient calibration before arming trigger
        frames_seen = 0
        onset_frames_needed = 3  # ~90ms consistent speech above ambient noise
        max_silent_frames = int((silence_stop_seconds * 1000) / self.FRAME_MS)

        wait_start = time.monotonic()
        speech_start = 0.0

        with sd.InputStream(
            device=resolve_input_device(),
            samplerate=self.SAMPLE_RATE,
            channels=1,
            dtype="int16",
            blocksize=self.FRAME_SAMPLES,
            callback=_callback,
        ):
            while True:
                if cancel_check is not None and cancel_check():
                    return None

                if (
                    not triggered
                    and max_wait_seconds is not None
                    and (time.monotonic() - wait_start) > max_wait_seconds
                ):
                    return None

                # Pressing Enter/Space/Ctrl+Space while talking immediately finishes & sends!
                if (
                    triggered
                    and manual_send_check is not None
                    and (time.monotonic() - speech_start) > 0.3
                    and manual_send_check()
                ):
                    break

                try:
                    frame = audio_q.get(timeout=0.06)
                except queue.Empty:
                    continue

                frames_seen += 1
                if not triggered and frames_seen <= calibration_frames:
                    # Seed rolling percentile floor with real ambient mic frames
                    self.vad._recent_rms.append(frame_rms_normalized(frame))
                    preroll.append(frame)
                    continue

                if not triggered:
                    preroll.append(frame)
                    is_voice, rms = self.vad.observe_idle_frame(frame)
                    if is_voice:
                        consecutive_speech += 1
                        peak_rms = max(peak_rms, rms)
                        if consecutive_speech >= onset_frames_needed:
                            triggered = True
                            speech_start = time.monotonic()
                            utterance.extend(preroll)
                            preroll.clear()
                            if on_speech_start is not None:
                                on_speech_start()
                    else:
                        consecutive_speech = 0
                        peak_rms = 0.0
                else:
                    utterance.append(frame)
                    rms = frame_rms_normalized(frame)
                    if on_audio_level is not None:
                        # Map laptop mic RMS above noise floor cleanly to 0.0..1.0
                        floor = self.vad.noise_floor
                        level = min(1.0, max(0.0, (rms - floor * 0.8) / max(floor * 4.5, 0.08)))
                        on_audio_level(level)
                    peak_rms = max(peak_rms, rms)
                    if self.vad.is_speech(frame, peak_rms=peak_rms):
                        silent_frames = 0
                    else:
                        silent_frames += 1
                        if silent_frames >= max_silent_frames:
                            break
                    if (time.monotonic() - speech_start) >= max_utterance_seconds:
                        break

        if not triggered or not utterance:
            return None

        full_pcm = np.concatenate(utterance)
        if (full_pcm.size / self.SAMPLE_RATE) < 0.3:
            return None
        return pcm16_to_wav_bytes(full_pcm.tobytes(), sample_rate=self.SAMPLE_RATE)


def _resample_stereo_int16(
    samples_2ch: np.ndarray,
    src_rate: int,
    dst_rate: int,
) -> np.ndarray:
    """Fast linear resampling of (N, 2) int16 PCM to match hardware native sample rate."""
    if src_rate == dst_rate or samples_2ch.shape[0] < 2:
        return samples_2ch
    n_src = samples_2ch.shape[0]
    n_dst = max(1, round(n_src * (dst_rate / float(src_rate))))
    x_old = np.linspace(0.0, 1.0, n_src, endpoint=False)
    x_new = np.linspace(0.0, 1.0, n_dst, endpoint=False)
    left = np.interp(x_new, x_old, samples_2ch[:, 0].astype(np.float32))
    right = np.interp(x_new, x_old, samples_2ch[:, 1].astype(np.float32))
    stacked = np.column_stack((left, right))
    return np.clip(stacked, -32768, 32767).astype(np.int16)


def resolve_output_device(device_query: str = "") -> tuple[int | None, str, int]:
    """Resolve an optional speaker name substring (e.g. 'realtek' or 'speakers') to a PortAudio device."""
    import sounddevice as sd

    with contextlib.suppress(Exception):
        sd._terminate()
        sd._initialize()

    query = device_query.strip().lower()
    if query in {"laptop", "builtin", "internal"}:
        query = "speakers"

    devices = sd.query_devices()
    if query:
        # Prefer DirectSound / MME / WASAPI output matching query
        for idx, dev in enumerate(devices):
            if dev.get("max_output_channels", 0) > 0 and query in str(dev.get("name", "")).lower():
                sr = int(dev.get("default_samplerate") or 44100)
                return idx, str(dev["name"]), sr

    default_out = sd.query_devices(kind="output")
    sr = int(default_out.get("default_samplerate") or 44100)
    return None, str(default_out.get("name", "Default Output")), sr


class BargeInAudioPlayer:
    """Plays synthesized WAV buffers via Windows OS mixer or a targeted speaker device."""

    def __init__(
        self,
        output_device_query: str = "",
        on_audio_level: Callable[[float], None] | None = None,
    ) -> None:
        self._cancel_event = threading.Event()
        self._playing_lock = threading.Lock()
        self._is_playing = False
        self.output_device_query = output_device_query.strip()
        self.on_audio_level = on_audio_level

    @property
    def is_playing(self) -> bool:
        return self._is_playing

    def stop(self) -> None:
        """Immediately halt active audio playback (barge-in or shutdown)."""
        self._cancel_event.set()
        if sys.platform == "win32":
            import winsound

            with contextlib.suppress(Exception):
                winsound.PlaySound(None, 0)

    def refresh_output_device(self) -> str:
        """Re-sync PortAudio with Windows' active output (or configured --speaker override)."""
        _, name, _ = resolve_output_device(self.output_device_query)
        return name

    def play_wav_bytes(
        self,
        wav_bytes: bytes,
        *,
        interrupt_check: Callable[[], bool] | None = None,
        lead_in_ms: int = 0,
    ) -> bool:
        """Play WAV bytes on the default Windows OS mixer or an explicit target speaker."""
        if not wav_bytes:
            return True

        dev_index, dev_name, target_sr = resolve_output_device(self.output_device_query)
        effective_lead_in = max(lead_in_ms, 260) if is_bluetooth_audio_device(dev_name) else lead_in_ms

        clean_wav, duration_s = normalize_wav_for_playback(wav_bytes, lead_in_ms=effective_lead_in)
        if not clean_wav or duration_s <= 0.0:
            return True

        # Use Windows native WinMM/WASAPI PlaySound when using default OS output (no device override)
        if sys.platform == "win32" and dev_index is None and not self.output_device_query:
            import winsound

            env_samples: np.ndarray | None = None
            env_sr = 24000
            if self.on_audio_level is not None:
                with contextlib.suppress(Exception), wave.open(io.BytesIO(clean_wav), "rb") as wf:
                    env_sr = wf.getframerate()
                    ch = wf.getnchannels()
                    raw = wf.readframes(wf.getnframes())
                    arr = np.frombuffer(raw, dtype=np.int16)
                    env_samples = arr[::ch] if ch > 1 else arr

            with self._playing_lock:
                self._cancel_event.clear()
                self._is_playing = True
                with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
                    tmp_path = Path(tmp.name)
                try:
                    tmp_path.write_bytes(clean_wav)
                    flags = (
                        winsound.SND_FILENAME
                        | winsound.SND_ASYNC
                        | winsound.SND_NODEFAULT
                    )
                    started = time.monotonic()
                    winsound.PlaySound(str(tmp_path), flags)
                    deadline = started + duration_s + 0.08
                    while time.monotonic() < deadline:
                        if self._cancel_event.is_set() or (
                            interrupt_check is not None and interrupt_check()
                        ):
                            self._cancel_event.set()
                            winsound.PlaySound(None, 0)
                            return False
                        if self.on_audio_level is not None and env_samples is not None:
                            pos = int((time.monotonic() - started) * env_sr)
                            win_end = min(len(env_samples), pos + int(env_sr * 0.03))
                            if 0 <= pos < win_end:
                                seg = env_samples[pos:win_end].astype(np.float32) / 32768.0
                                rms = float(np.sqrt(np.mean(seg * seg))) if seg.size else 0.0
                                self.on_audio_level(min(1.0, rms * 4.2))
                        time.sleep(0.025)
                    winsound.PlaySound(None, 0)
                    return True
                finally:
                    with contextlib.suppress(Exception):
                        winsound.PlaySound(None, 0)
                    if self.on_audio_level is not None:
                        with contextlib.suppress(Exception):
                            self.on_audio_level(0.0)
                    tmp_path.unlink(missing_ok=True)
                    self._is_playing = False

        # Targeted device playback (resampled to device's exact native sample rate!)
        import sounddevice as sd

        with wave.open(io.BytesIO(clean_wav), "rb") as wf:
            channels = wf.getnchannels()
            samplerate = wf.getframerate()
            raw_frames = wf.readframes(wf.getnframes())

        samples = np.frombuffer(raw_frames, dtype=np.int16).reshape(-1, channels)
        if channels == 2:
            samples = _resample_stereo_int16(samples, samplerate, target_sr)
            play_rate = target_sr
        else:
            play_rate = samplerate

        chunk_frames = max(256, int(play_rate * 0.04))

        with self._playing_lock:
            self._cancel_event.clear()
            self._is_playing = True
            try:
                with sd.OutputStream(
                    device=dev_index,
                    samplerate=play_rate,
                    channels=channels,
                    dtype="int16",
                ) as stream:
                    for offset in range(0, len(samples), chunk_frames):
                        if self._cancel_event.is_set() or (
                            interrupt_check is not None and interrupt_check()
                        ):
                            self._cancel_event.set()
                            return False
                        chunk = samples[offset : offset + chunk_frames]
                        if self.on_audio_level is not None and chunk.size:
                            seg = chunk.astype(np.float32) / 32768.0
                            rms = float(np.sqrt(np.mean(seg * seg)))
                            self.on_audio_level(min(1.0, rms * 4.2))
                        stream.write(chunk)
                return True
            finally:
                if self.on_audio_level is not None:
                    with contextlib.suppress(Exception):
                        self.on_audio_level(0.0)
                self._is_playing = False


class VoiceBargeInDetector:
    """Echo-adaptive detector that triggers when the user speaks over NOVA's TTS playback.

    Calibrates to NOVA's own speaker echo during the first ~360ms of playback, then requires
    ~180ms of sustained speech clearly above that echo floor so speaker echo doesn't self-interrupt.
    """

    def __init__(
        self,
        *,
        grace_frames: int = 12,
        onset_frames: int = 6,
        echo_multiplier: float = 2.15,
        min_trigger_rms: float = 0.065,
    ) -> None:
        self._grace_frames = grace_frames
        self._onset_frames = onset_frames
        self._echo_multiplier = echo_multiplier
        self._min_trigger_rms = min_trigger_rms
        self._frames_seen = 0
        self._consecutive_loud = 0
        self._echo_window: collections.deque[float] = collections.deque(maxlen=45)
        self.triggered = False

    @property
    def echo_floor(self) -> float:
        if not self._echo_window:
            return 0.025
        return float(np.percentile(self._echo_window, 60))

    def observe_frame(self, pcm_frame: np.ndarray) -> bool:
        """Process one 30ms int16 mic frame; returns True once when user barge-in is detected."""
        if self.triggered:
            return True

        rms = frame_rms_normalized(pcm_frame)
        self._frames_seen += 1

        # Calibration grace window: learn NOVA's speaker echo level before arming barge-in
        if self._frames_seen <= self._grace_frames:
            self._echo_window.append(rms)
            return False

        threshold = max(self.echo_floor * self._echo_multiplier, self._min_trigger_rms)
        if rms >= threshold:
            self._consecutive_loud += 1
            if self._consecutive_loud >= self._onset_frames:
                self.triggered = True
                return True
        else:
            self._consecutive_loud = 0
            # Track slow echo baseline changes only on non-speech frames
            self._echo_window.append(rms)
        return False


class VoiceBargeInWatcher:
    """Context manager that monitors the mic during TTS playback and calls `on_barge_in` on interruption."""

    SAMPLE_RATE = 16000
    FRAME_SAMPLES = 480  # 30ms

    def __init__(
        self,
        on_barge_in: Callable[[], None],
        *,
        enabled: bool = True,
    ) -> None:
        self._on_barge_in = on_barge_in
        self._enabled = enabled
        self._detector = VoiceBargeInDetector()
        self._stream: object | None = None
        self._fired = False

    def __enter__(self) -> Self:
        if not self._enabled:
            return self
        try:
            import sounddevice as sd

            def _cb(indata: np.ndarray, _frames: int, _time_info: object, _status: object) -> None:
                if self._fired:
                    return
                frame = indata.reshape(-1)
                if self._detector.observe_frame(frame):
                    self._fired = True
                    with contextlib.suppress(Exception):
                        self._on_barge_in()

            self._stream = sd.InputStream(
                device=resolve_input_device(),
                samplerate=self.SAMPLE_RATE,
                channels=1,
                dtype="int16",
                blocksize=self.FRAME_SAMPLES,
                callback=_cb,
            )
            self._stream.start()  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001
            self._stream = None
        return self

    def __exit__(self, *_exc: object) -> None:
        if self._stream is not None:
            with contextlib.suppress(Exception):
                self._stream.stop()  # type: ignore[attr-defined]
                self._stream.close()  # type: ignore[attr-defined]
            self._stream = None
