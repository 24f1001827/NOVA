"""Interactive VoiceSession orchestrating Push-to-Talk, Hands-Free VAD, Barge-In, and Approvals."""

from __future__ import annotations

import re
import time
from typing import Literal

from rich.console import Console
from rich.markdown import Markdown
from rich.panel import Panel
from rich.prompt import Confirm

from nova.agent.state import AgentEvent
from nova.core.engine import EngineTurnResult, NovaEngine
from nova.core.types import PendingApproval
from nova.voice.audio_io import (
    BargeInAudioPlayer,
    MicrophoneRecorder,
    is_speech_like_attempt,
)
from nova.voice.hotkeys import (
    GlobalHotkey,
    disable_windows_console_quickedit,
    drain_console_enter_pressed,
)
from nova.voice.stt import STTProvider, build_stt_provider
from nova.voice.tts import TTSProvider, build_tts_provider, speak_text_pipelined
from nova.voice.wake_word import WakeWordGate

VoiceMode = Literal["ptt", "handsfree"]

_AFFIRMATIVE_WORDS = {
    "yes",
    "yeah",
    "yep",
    "yup",
    "sure",
    "approve",
    "approved",
    "authorize",
    "confirm",
    "confirmed",
    "do it",
    "go ahead",
    "proceed",
    "okay",
    "ok",
}

_NEGATIVE_WORDS = {
    "no",
    "nope",
    "nah",
    "cancel",
    "deny",
    "denied",
    "stop",
    "abort",
    "don't",
    "do not",
    "never",
}

_EXIT_PHRASES = {
    "exit voice mode",
    "stop listening",
    "goodbye nova",
    "quit nova",
    "shut down voice",
}

_MISSED_SPEECH_PROMPTS = (
    "Sorry, did you say something? I didn't quite catch that.",
    "Pardon? I couldn't make out what you said.",
    "Sorry, I missed that—could you say it again?",
)
_CLARIFICATION_COOLDOWN_SECONDS = 30.0


def parse_spoken_confirmation(transcript: str) -> bool | None:
    """Classify a spoken confirmation answer into True (approve), False (deny), or None (unclear)."""
    cleaned = re.sub(r"[^\w\s']", " ", transcript.lower()).strip()
    cleaned = " ".join(cleaned.split())
    if not cleaned:
        return None

    # Exact phrase match first
    if cleaned in _AFFIRMATIVE_WORDS:
        return True
    if cleaned in _NEGATIVE_WORDS:
        return False

    tokens = set(cleaned.split())
    has_yes = bool(tokens & {"yes", "yeah", "yep", "yup", "approve", "confirm", "sure", "proceed"}) or (
        "go ahead" in cleaned or "do it" in cleaned
    )
    has_no = bool(tokens & {"no", "nope", "cancel", "deny", "abort", "stop", "don't"}) or (
        "do not" in cleaned
    )

    if has_yes and not has_no:
        return True
    if has_no and not has_yes:
        return False
    return None


class VoiceSession:
    """Runs NOVA's dual Push-to-Talk & Hands-Free voice loop with spoken tool approvals."""

    def __init__(
        self,
        engine: NovaEngine,
        *,
        mode: VoiceMode = "ptt",
        wake_word: str | None = None,
        stt: STTProvider | None = None,
        tts: TTSProvider | None = None,
        console: Console | None = None,
    ) -> None:
        self.engine = engine
        self.mode: VoiceMode = mode
        self.console = console or Console()
        self.stt = stt or build_stt_provider(engine.settings)
        self.tts = tts or build_tts_provider(engine.settings)
        self.hotkey = GlobalHotkey(engine.settings.ptt_hotkey)
        self.recorder = MicrophoneRecorder(vad_threshold=engine.settings.vad_energy_threshold)
        self.player = BargeInAudioPlayer(
            output_device_query=engine.settings.audio_output_device
        )
        self.wake_gate = WakeWordGate(
            enabled=bool(wake_word),
            wake_phrase=wake_word or "hey nova",
        )
        self._last_clarification_ts = 0.0
        self._clarification_idx = 0

    def _print_events(self, events: list[AgentEvent], start_idx: int = 0) -> int:
        for ev in events[start_idx:]:
            if ev.kind == "tool_call":
                self.console.print(f"  [cyan]⚙ {ev.summary}[/cyan]")
            elif ev.kind == "tool_result":
                undo_tag = f" [yellow](undo #{ev.undo_id})[/yellow]" if ev.undo_id else ""
                icon = "[green]✓[/green]" if ev.ok else "[red]✗[/red]"
                self.console.print(f"    {icon} {ev.tool_name}: {ev.summary}{undo_tag}")
            elif ev.kind == "policy_blocked":
                self.console.print(
                    f"    [bold red]🛡 BLOCKED ({ev.tool_name}): {ev.summary}[/bold red]"
                )
            elif ev.kind == "approval_denied":
                self.console.print(
                    f"    [yellow]⊘ DENIED ({ev.tool_name}): {ev.summary}[/yellow]"
                )
        return len(events)

    def _barge_in_pressed(self) -> bool:
        triggered, _ = self.hotkey.check_triggered()
        return triggered

    def _speak(self, text: str) -> bool:
        """Speak text aloud, aborting immediately if user presses Ctrl+Space or Enter."""
        drain_console_enter_pressed()
        out_dev = self.player.refresh_output_device()
        try:
            with self.console.status(
                f"[magenta]🔊 Speaking via {out_dev}... "
                f"(press [{self.hotkey.label}] or [Enter] to interrupt)[/magenta]",
                spinner="point",
            ):
                finished = speak_text_pipelined(
                    text,
                    tts=self.tts,
                    player=self.player,
                    interrupt_check=self._barge_in_pressed,
                )
        except Exception as exc:  # noqa: BLE001
            self.console.print(f"  [bold red]Audio playback error:[/bold red] {exc}")
            return True

        notice = getattr(self.tts, "fallback_notice", None)
        if notice:
            self.console.print(f"  [yellow]ℹ {notice}[/yellow]")
            self.tts.fallback_notice = None  # type: ignore[attr-defined]
        return finished

    def _capture_next_utterance(self, *, prompt_hint: str | None = None) -> str | None:
        """Capture and transcribe one spoken utterance using active mode ('ptt' or 'handsfree')."""
        if self.mode == "ptt":
            drain_console_enter_pressed()
            msg = prompt_hint or (
                f"[bold cyan]Press [{self.hotkey.label}] anywhere on Windows "
                "(or press [Enter] / [Space] in this terminal) to speak[/bold cyan] "
                "[dim](Ctrl+C to exit)[/dim]"
            )
            self.console.print(msg)
            via_console = False
            while True:
                triggered, via_console = self.hotkey.check_triggered()
                if triggered:
                    break
                time.sleep(0.025)

            self.console.print(
                "  [bold red]🎙 Listening...[/bold red] "
                "[dim](speak now — stops automatically after silence, or press Enter/hotkey to send)[/dim]"
            )
            wav_bytes = self.recorder.record_push_to_talk(
                is_key_down=self.hotkey.is_pressed,
                force_toggle=via_console,
                manual_stop_check=drain_console_enter_pressed,
            )
        else:
            drain_console_enter_pressed()
            msg = prompt_hint or (
                "[bold green]🎙 Hands-Free ready — speak anytime[/bold green] "
                "[dim](Ctrl+C to exit)[/dim]"
            )
            self.console.print(msg)
            wav_bytes = self.recorder.record_hands_free_utterance(
                manual_send_check=self._barge_in_pressed,
                on_speech_start=lambda: self.console.print(
                    "  [bold red]🔴 Hearing you speak...[/bold red] "
                    "[dim](pause ~1s when done, or press [Enter] to send immediately)[/dim]"
                ),
            )

        if not wav_bytes:
            self.console.print("  [dim](No speech captured — check mic mute if unexpected)[/dim]")
            return None

        with self.console.status("[cyan]Transcribing speech...[/cyan]", spinner="dots"):
            try:
                transcript = self.stt.transcribe(
                    wav_bytes,
                    language=self.engine.settings.stt_language,
                )
            except Exception as exc:  # noqa: BLE001
                self.console.print(
                    f"  [bold yellow]⚠ Network/STT error ({type(exc).__name__}):[/bold yellow] {exc}"
                )
                return None

        if not transcript:
            self._maybe_ask_did_you_say_something(wav_bytes)
            return None

        # Valid speech understood — reset cooldown so future conversation stays responsive
        self._last_clarification_ts = 0.0
        return transcript

    def _maybe_ask_did_you_say_something(self, wav_bytes: bytes) -> None:
        """Respond naturally when speech-like sound was heard but words weren't intelligible."""
        now = time.monotonic()
        if self.mode == "handsfree":
            if not is_speech_like_attempt(wav_bytes, noise_floor=self.recorder.vad.noise_floor):
                self.console.print("  [dim](Brief background noise ignored)[/dim]")
                return
            if self._last_clarification_ts > 0 and (
                now - self._last_clarification_ts
            ) < _CLARIFICATION_COOLDOWN_SECONDS:
                self.console.print("  [dim](Unintelligible sound ignored during 30s cooldown)[/dim]")
                return

        phrase = _MISSED_SPEECH_PROMPTS[self._clarification_idx % len(_MISSED_SPEECH_PROMPTS)]
        self._clarification_idx += 1
        self._last_clarification_ts = now
        self.console.print(f"  [yellow]NOVA:[/yellow] {phrase}")
        self._speak(phrase)

    def _resolve_voice_approval(self, pending: PendingApproval) -> bool:
        """Announce a CONFIRM_REQUIRED action aloud and listen for spoken Yes/No confirmation."""
        friendly_tool = pending.tool_name.replace("_", " ")
        self.console.print(
            Panel(
                f"[bold]Tool:[/bold] [cyan]{pending.tool_name}[/cyan]\n"
                f"[bold]Reason:[/bold] {pending.reason}\n"
                f"[bold]Arguments:[/bold] {pending.arguments}",
                title="[bold yellow]Voice Confirmation Required[/bold yellow]",
                border_style="yellow",
            )
        )
        spoken_prompt = (
            f"Permission required to {friendly_tool}. "
            "Say yes to authorize, or no to cancel."
        )
        self._speak(spoken_prompt)
        # Ensure hotkey is released before listening for confirmation
        while self.hotkey.is_pressed():
            time.sleep(0.02)

        hint = (
            f"[yellow]Tap/Hold [{self.hotkey.label}] and say 'Yes' or 'No'...[/yellow]"
            if self.mode == "ptt"
            else "[yellow]Listening for 'Yes' or 'No'...[/yellow]"
        )
        reply = self._capture_next_utterance(prompt_hint=hint)
        if reply:
            self.console.print(f"  [bold green]You (confirmation):[/bold green] {reply}")
            parsed = parse_spoken_confirmation(reply)
            if parsed is not None:
                return parsed

        self.console.print("[yellow]Spoken confirmation unclear—falling back to keyboard prompt:[/yellow]")
        return Confirm.ask("Authorize NOVA to execute this action?", default=False)

    def run(self) -> None:
        """Start the interactive voice assistant loop."""
        provider = self.engine.provider
        self.console.print(
            Panel(
                f"[bold cyan]NOVA Voice Session[/bold cyan] | Mode: [bold green]{self.mode.upper()}[/bold green] | "
                f"Hotkey: [bold yellow]{self.hotkey.label}[/bold yellow]\n"
                f"Brain: [green]{provider.provider_name}/{provider.model_name}[/green] | "
                f"STT: [cyan]{self.stt.provider_name}/{self.stt.model_name}[/cyan] | "
                f"TTS: [magenta]{self.tts.provider_name}/{self.tts.model_name}[/magenta]\n"
                "[dim]Tip: Say 'switch to hands free', 'switch to push to talk', or 'exit voice mode' anytime. "
                f"Press [{self.hotkey.label}] while NOVA is talking to barge in![/dim]",
                border_style="cyan",
            )
        )

        try:
            with disable_windows_console_quickedit():
                self._voice_loop()
        except KeyboardInterrupt:
            self.player.stop()
            self.console.print("\n[dim]Voice session ended.[/dim]")
        finally:
            self.player.stop()

    def _voice_loop(self) -> None:
        while True:
            # Wait for hotkey release & drain buffered console keys after barge-in or speech
            while self.hotkey.is_pressed():
                time.sleep(0.02)
            drain_console_enter_pressed()

            transcript = self._capture_next_utterance()
            if not transcript:
                continue

            # Optional wake-word gating ('Hey NOVA ...') in Hands-Free mode
            if self.mode == "handsfree" and self.wake_gate.enabled:
                accepted, cleaned_cmd = self.wake_gate.filter_transcript(transcript)
                if not accepted:
                    self.console.print(
                        f"  [dim](Ignored — waiting for '{self.wake_gate.wake_phrase}')[/dim]"
                    )
                    continue
                if not cleaned_cmd:
                    self.console.print("  [bold cyan]NOVA:[/bold cyan] Yes? I'm listening.")
                    self._speak("Yes? I'm listening.")
                    continue
                transcript = cleaned_cmd

            self.console.print(f"\n[bold green]You:[/bold green] {transcript}")
            lower_clean = re.sub(r"[^\w\s]", "", transcript.lower()).strip()

            # Built-in voice meta-commands
            if any(phrase in lower_clean for phrase in _EXIT_PHRASES):
                self._speak("Closing voice session. Goodbye!")
                break
            if "switch to hands free" in lower_clean or "handsfree mode" in lower_clean:
                self.mode = "handsfree"
                self.console.print("[bold green]Switched to HANDS-FREE mode.[/bold green]")
                self._speak("Switched to hands free conversation mode.")
                continue
            if "switch to push to talk" in lower_clean:
                self.mode = "ptt"
                self.console.print("[bold cyan]Switched to PUSH-TO-TALK mode.[/bold cyan]")
                self._speak(f"Switched to push to talk. Use {self.hotkey.label} when you want to speak.")
                continue

            # Execute objective through NovaEngine (voice_mode=True keeps replies natural & concise)
            seen_events = 0
            try:
                with self.console.status("[bold cyan]NOVA is working...[/bold cyan]", spinner="dots"):
                    result: EngineTurnResult = self.engine.submit_objective(
                        transcript,
                        voice_mode=True,
                    )
                seen_events = self._print_events(result.events, seen_events)

                while result.status == "awaiting_approval" and result.pending_approval is not None:
                    approved = self._resolve_voice_approval(result.pending_approval)
                    with self.console.status("[bold cyan]Resuming NOVA...[/bold cyan]", spinner="dots"):
                        result = self.engine.resume_approval(approved=approved)
                    seen_events = self._print_events(result.events, seen_events)
            except Exception as exc:  # noqa: BLE001
                self.console.print(
                    f"  [bold red]⚠ Agent/Network error ({type(exc).__name__}):[/bold red] {exc}"
                )
                self._speak("Sorry, I hit a network connection error reaching the cloud model.")
                continue

            if result.reply_text:
                self.console.print(
                    Panel(
                        Markdown(result.reply_text),
                        title="[bold cyan]NOVA[/bold cyan]",
                        border_style="cyan",
                    )
                )
                finished = self._speak(result.reply_text)
                if not finished:
                    self.console.print("  [yellow]⚡ Interrupted (barge-in)[/yellow]")
