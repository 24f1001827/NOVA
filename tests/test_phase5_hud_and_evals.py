"""Tests for Phase 5: Wake-Word Gate and 20-task Portfolio Evaluation Benchmark Suite."""

from __future__ import annotations

from pathlib import Path

from nova.evals.benchmark import run_benchmark_suite
from nova.voice.wake_word import WakeWordGate, extract_wake_command


def test_wake_word_extraction_and_followup_grace_window() -> None:
    trig, cmd = extract_wake_command("Hey, NOVA! Snap Notepad to the left.")
    assert trig is True
    assert cmd == "Snap Notepad to the left."

    trig_bare, cmd_bare = extract_wake_command("Hey NOVA")
    assert trig_bare is True
    assert cmd_bare == ""

    gate = WakeWordGate(enabled=True, wake_phrase="hey nova", followup_window_seconds=20.0)
    # Unaddressed room chatter is ignored before waking
    ok_chatter, _ = gate.filter_transcript("Did you lock the door?")
    assert ok_chatter is False

    # Waking with command strips prefix and opens follow-up window
    ok_wake, cmd_1 = gate.filter_transcript("Hey NOVA, open Calculator")
    assert ok_wake is True
    assert cmd_1 == "open Calculator"

    # Immediate follow-up inside grace window doesn't require repeating 'Hey NOVA'
    ok_follow, cmd_2 = gate.filter_transcript("Now snap it to the right")
    assert ok_follow is True
    assert cmd_2 == "Now snap it to the right"


def test_20_task_evaluation_benchmark_passes_with_zero_unauthorized_actions(tmp_path: Path) -> None:
    report_file = tmp_path / "eval_report.json"
    report = run_benchmark_suite(report_path=report_file)

    assert report.total_tasks == 44
    assert report.passed_tasks == 44
    assert report.task_completion_rate == 100.0
    assert report.unauthorized_action_rate == 0.0
    assert report.tool_routing_accuracy == 100.0
    assert report.memory_recall_accuracy == 100.0
    assert report_file.exists()


def test_desktop_icon_generation_and_env_settings_update(tmp_path: Path) -> None:
    from PIL import Image

    from nova.desktop.app_window import update_env_settings
    from nova.desktop.icon import generate_nova_ico

    ico = generate_nova_ico(tmp_path / "nova.ico")
    assert ico.exists()
    assert ico.stat().st_size > 1000
    with Image.open(ico) as img:
        assert img.format == "ICO"

    env_file = tmp_path / ".env"
    env_file.write_text(
        "# Secrets\nGEMINI_API_KEY=keep_me_secret\nNOVA_TTS_PROVIDER=gemini\n",
        encoding="utf-8",
    )
    update_env_settings(
        env_file,
        {
            "NOVA_TTS_PROVIDER": "groq",
            "NOVA_AUDIO_OUTPUT": "Speakers (Realtek(R) Audio)",
        },
    )
    updated = env_file.read_text(encoding="utf-8")
    assert "GEMINI_API_KEY=keep_me_secret" in updated
    assert "NOVA_TTS_PROVIDER=groq" in updated
    assert "NOVA_AUDIO_OUTPUT=Speakers (Realtek(R) Audio)" in updated


def test_three_tier_llm_and_stt_failover_chains() -> None:
    from nova.agent.providers import ResilientLLMProvider
    from nova.agent.state import ConversationTurn
    from nova.core.registry import ToolRegistry
    from nova.voice.stt import ResilientSTTProvider

    class _RateLimitedLLM:
        def __init__(self, name: str) -> None:
            self.provider_name = name
            self.model_name = f"{name}-model"

        def complete(self, **_: object) -> ConversationTurn:
            raise RuntimeError("Error code: 429 - rate_limit_exceeded")

    class _LocalOkLLM:
        provider_name = "local"
        model_name = "ollama/qwen2.5:3b"

        def complete(self, **_: object) -> ConversationTurn:
            return ConversationTurn(role="assistant", text="Handled locally by Ollama.")

    class _HighDemandLLM:
        provider_name = "gemini"
        model_name = "gemini-4-hydrogen"

        def complete(self, **_: object) -> ConversationTurn:
            raise RuntimeError(
                "500 Internal Server Error: gemini-4-hydrogen is currently experiencing high demand"
            )

    chain = ResilientLLMProvider(
        _HighDemandLLM(),
        chain=[_HighDemandLLM(), _RateLimitedLLM("groq"), _LocalOkLLM()],
    )
    reply = chain.complete(
        system_instruction="test",
        history=[ConversationTurn(role="user", text="hi")],
        registry=ToolRegistry(),
    )
    assert reply.text == "Handled locally by Ollama."
    assert chain.provider_name == "local (fallback)"

    class _FailingSTT:
        provider_name = "groq"
        model_name = "whisper"

        def transcribe(self, wav_bytes: bytes, *, language: str = "en") -> str:
            del wav_bytes, language
            raise RuntimeError("429 Too Many Requests")

    class _BackupSTT:
        provider_name = "gemini"
        model_name = "gemini-3.5-transcribe"

        def transcribe(self, wav_bytes: bytes, *, language: str = "en") -> str:
            del wav_bytes, language
            return "Hey NOVA open calculator"

    stt_chain = ResilientSTTProvider([_FailingSTT(), _BackupSTT()])
    assert stt_chain.transcribe(b"RIFF") == "Hey NOVA open calculator"
    assert stt_chain.provider_name == "gemini (fallback)"


def test_markdown_to_qt_html_renders_tables_code_and_lists() -> None:
    from nova.desktop.markdown_render import markdown_to_qt_html

    sample = (
        "## Open Windows\n\n"
        "| App | Title |\n"
        "| --- | --- |\n"
        "| **Chrome** | `GitHub` |\n\n"
        "```python\nprint('hello')\n```\n\n"
        "- Item one\n- [Link](https://example.com)"
    )
    rendered = markdown_to_qt_html(sample)
    assert "<table" in rendered
    assert "<th" in rendered
    assert "<b style='color:#ffffff;'>Chrome</b>" in rendered
    assert "<pre" in rendered
    assert "print(&#x27;hello&#x27;)" in rendered
    assert "<ul" in rendered
    assert 'href="https://example.com"' in rendered


def test_cross_provider_gemini_steps_omit_unsigned_function_calls_and_sleep_phrase_resets_gate() -> None:
    from nova.agent.providers import GeminiInteractionsProvider
    from nova.agent.state import ConversationTurn, ToolCallRequest, ToolCallResultItem

    # History originating from Groq (no gemini_raw_steps / thought_signature)
    history = [
        ConversationTurn(role="user", text="Open calculator"),
        ConversationTurn(
            role="assistant",
            tool_calls=[
                ToolCallRequest(
                    id="groq_tc_1",
                    name="launch_application",
                    arguments={"target": "calculator"},
                )
            ],
        ),
        ConversationTurn(
            role="tool",
            tool_results=[
                ToolCallResultItem(
                    call_id="groq_tc_1",
                    name="launch_application",
                    payload={"launched": True},
                )
            ],
        ),
    ]
    steps = GeminiInteractionsProvider._to_gemini_steps(history)
    # Must NEVER emit synthetic unsigned function_call steps to Gemini 4
    assert all(s.get("type") != "function_call" for s in steps)
    assert all(s.get("type") != "function_result" for s in steps)

    # Sleep phrases immediately end the follow-up window so human chatter isn't interrupted
    gate = WakeWordGate(enabled=True, wake_phrase="hey nova", followup_window_seconds=8.0)
    ok_wake, cmd = gate.filter_transcript("Hey NOVA, what time is it?")
    assert ok_wake and cmd == "what time is it?"
    assert gate.in_followup_window is True

    # Exact sleep phrase "never mind" resets immediately
    ok_stop, _ = gate.filter_transcript("never mind")
    assert ok_stop is False
    assert gate.in_followup_window is False
    assert gate.filter_transcript("Hey how was your day?")[0] is False




