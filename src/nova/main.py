"""NOVA command-line & interactive terminal interface (`nova`)."""

from __future__ import annotations

import json
import os
import sys
from typing import Annotated

import typer
from rich.console import Console
from rich.markdown import Markdown
from rich.panel import Panel
from rich.prompt import Confirm, Prompt
from rich.table import Table

from nova import __version__
from nova.agent.state import AgentEvent
from nova.config import load_settings
from nova.core.engine import EngineTurnResult, NovaEngine
from nova.core.types import PendingApproval, RiskTier

app = typer.Typer(
    name="nova",
    help="NOVA — Neural Operating & Virtual Assistant (Windows Hybrid AI Agent)",
    no_args_is_help=True,
)
console = Console()

_RISK_COLORS = {
    RiskTier.READ_ONLY: "green",
    RiskTier.REVERSIBLE: "yellow",
    RiskTier.CONFIRM_REQUIRED: "bold red",
}


def _render_tools_table(engine: NovaEngine) -> None:
    table = Table(title=f"NOVA Registered Tools ({len(engine.registry)})", show_lines=False)
    table.add_column("Category", style="cyan", no_wrap=True)
    table.add_column("Tool Name", style="bold white", no_wrap=True)
    table.add_column("Risk Tier", no_wrap=True)
    table.add_column("Description", style="dim")

    for spec in sorted(engine.registry.list_tools(), key=lambda s: (s.category, s.name)):
        color = _RISK_COLORS.get(spec.risk_tier, "white")
        table.add_row(
            spec.category,
            spec.name,
            f"[{color}]{spec.risk_tier.value}[/{color}]",
            spec.description,
        )
    console.print(table)


def _render_audit_table(engine: NovaEngine, limit: int = 15) -> None:
    rows = engine.audit.list_recent(limit=limit)
    if not rows:
        console.print("[dim]No audit records yet.[/dim]")
        return

    table = Table(title=f"Recent Audit Trail (last {len(rows)})")
    table.add_column("ID", justify="right", style="dim")
    table.add_column("Time (UTC)", no_wrap=True)
    table.add_column("Tool", style="bold")
    table.add_column("Tier")
    table.add_column("Status")
    table.add_column("Summary")

    status_styles = {
        "executed": "green",
        "blocked": "bold red",
        "denied": "yellow",
        "failed": "red",
        "awaiting_confirmation": "magenta",
    }
    for row in rows:
        st = row["status"]
        color = status_styles.get(st, "white")
        table.add_row(
            str(row["id"]),
            row["timestamp"],
            row["tool_name"],
            row["risk_tier"],
            f"[{color}]{st}[/{color}]",
            row["result_summary"][:90],
        )
    console.print(table)


def _render_events(events: list[AgentEvent], start_idx: int = 0) -> int:
    """Print newly emitted execution events and return updated cursor."""
    for ev in events[start_idx:]:
        if ev.kind == "thought" and ev.summary:
            console.print(f"  [dim italic]💭 {ev.summary[:200]}[/dim italic]")
        elif ev.kind == "tool_call":
            console.print(f"  [cyan]⚙ {ev.summary}[/cyan]")
        elif ev.kind == "tool_result":
            undo_tag = f" [yellow](undo #{ev.undo_id})[/yellow]" if ev.undo_id else ""
            icon = "[green]✓[/green]" if ev.ok else "[red]✗[/red]"
            console.print(f"    {icon} {ev.tool_name}: {ev.summary}{undo_tag}")
        elif ev.kind == "policy_blocked":
            console.print(f"    [bold red]🛡 BLOCKED ({ev.tool_name}): {ev.summary}[/bold red]")
        elif ev.kind == "approval_denied":
            console.print(f"    [yellow]⊘ DENIED ({ev.tool_name}): {ev.summary}[/yellow]")
    return len(events)


def _prompt_for_approval(pending: PendingApproval, auto_yes: bool = False) -> bool:
    pretty_args = json.dumps(pending.arguments, indent=2, ensure_ascii=False)
    body = (
        f"[bold]Tool:[/bold] [cyan]{pending.tool_name}[/cyan]\n"
        f"[bold]Risk Tier:[/bold] [bold red]{pending.risk_tier.value}[/bold red]\n"
        f"[bold]Reason:[/bold] {pending.reason}\n"
        f"[bold]Arguments:[/bold]\n{pretty_args}"
    )
    console.print(
        Panel(
            body,
            title="[bold yellow]Permission Required[/bold yellow]",
            border_style="yellow",
        )
    )
    if auto_yes:
        console.print("[yellow]Auto-approved via --yes flag.[/yellow]")
        return True
    return Confirm.ask("Authorize NOVA to execute this action?", default=False)


def _drive_turn(engine: NovaEngine, objective: str, *, auto_yes: bool = False) -> None:
    """Run an objective through NovaEngine, handling any human approval checkpoints."""
    seen_events = 0
    with console.status("[bold cyan]NOVA is thinking...[/bold cyan]", spinner="dots"):
        result: EngineTurnResult = engine.submit_objective(objective)

    seen_events = _render_events(result.events, seen_events)

    while result.status == "awaiting_approval" and result.pending_approval is not None:
        approved = _prompt_for_approval(result.pending_approval, auto_yes=auto_yes)
        with console.status("[bold cyan]Resuming NOVA...[/bold cyan]", spinner="dots"):
            result = engine.resume_approval(approved=approved)
        seen_events = _render_events(result.events, seen_events)

    if result.reply_text:
        console.print(
            Panel(
                Markdown(result.reply_text),
                title="[bold cyan]NOVA[/bold cyan]",
                border_style="cyan",
            )
        )


@app.command()
def tools() -> None:
    """List all registered NOVA OS, window, filesystem, and memory tools."""
    engine = NovaEngine()
    _render_tools_table(engine)


@app.command()
def models() -> None:
    """Query live accessible models for your configured Groq / Gemini API keys."""
    s = load_settings()
    if s.has_groq_key:
        from groq import Groq

        client = Groq(api_key=s.groq_api_key)
        model_ids = sorted(m.id for m in client.models.list().data)
        table = Table(title=f"Accessible Groq Models (active: {s.groq_model})")
        table.add_column("Model ID", style="cyan")
        table.add_column("Active", justify="center")
        for mid in model_ids:
            mark = "[bold green]✓[/bold green]" if mid == s.groq_model else ""
            table.add_row(mid, mark)
        console.print(table)
    else:
        console.print("[yellow]GROQ_API_KEY is not configured in .env.[/yellow]")

    if s.has_gemini_key:
        console.print(
            f"[green]Gemini API key configured[/green] (active model: [cyan]{s.gemini_model}[/cyan])."
        )


@app.command()
def status() -> None:
    """Inspect NOVA configuration, API key readiness, and live desktop status."""
    engine = NovaEngine()
    s = engine.settings

    gemini_state = "[green]configured[/green]" if s.has_gemini_key else "[yellow]missing[/yellow]"
    groq_state = "[green]configured[/green]" if s.has_groq_key else "[yellow]missing[/yellow]"

    sys_outcome = engine.executor.execute("get_system_status", {}, session_id="cli_status")
    win_outcome = engine.executor.execute("get_active_window", {}, session_id="cli_status")

    sys_info = sys_outcome.data or {}
    win_info = win_outcome.data or {}

    info_lines = [
        f"[bold]NOVA Version:[/bold] {__version__}",
        f"[bold]Database:[/bold] {s.db_path}",
        f"[bold]Registered Tools:[/bold] {len(engine.registry)}",
        f"[bold]Gemini ({s.gemini_model}):[/bold] {gemini_state}",
        f"[bold]Groq ({s.groq_model}):[/bold] {groq_state}",
        f"[bold]Voice Profile:[/bold] STT={s.resolve_stt_provider()} | TTS={s.resolve_tts_provider()} | Hotkey={s.ptt_hotkey.upper()}",
        f"[bold]Pending Undo Receipts:[/bold] {len(engine.undo.list_pending())}",
    ]
    if sys_outcome.ok:
        info_lines.append(
            f"[bold]System Health:[/bold] CPU {sys_info.get('cpu_percent')}% | "
            f"RAM {sys_info.get('ram_used_gb')}/{sys_info.get('ram_total_gb')} GB | "
            f"Free Disk {sys_info.get('disk_free_gb')} GB"
        )
    if win_outcome.ok and win_info.get("active"):
        info_lines.append(
            f"[bold]Active Window:[/bold] {win_info.get('title')} "
            f"([dim]{win_info.get('process_name')}[/dim])"
        )

    console.print(Panel("\n".join(info_lines), title="[bold cyan]NOVA Status[/bold cyan]"))


@app.command()
def audit(limit: Annotated[int, typer.Option("--limit", "-n")] = 15) -> None:
    """Display recent entries from NOVA's immutable SQLite execution audit log."""
    engine = NovaEngine()
    _render_audit_table(engine, limit=limit)


@app.command()
def memory(
    search: Annotated[
        str,
        typer.Option("--search", "-q", help="Run a hybrid semantic + episodic memory search"),
    ] = "",
) -> None:
    """Inspect or search NOVA's 4-layer memory (preferences, projects, facts, and past episodes)."""
    engine = NovaEngine()

    if search.strip():
        hits = engine.hybrid_memory.search(search.strip(), limit=6)
        console.print(Panel(f"Hybrid Memory Search: [bold cyan]{search}[/bold cyan]"))
        if hits["facts"]:
            ft = Table(title="Matched Semantic Facts")
            ft.add_column("ID", justify="right")
            ft.add_column("Topic", style="cyan")
            ft.add_column("Fact")
            ft.add_column("Score", justify="right", style="dim")
            for f in hits["facts"]:
                ft.add_row(str(f["id"]), f["topic"], f["fact"], str(f["relevance_score"]))
            console.print(ft)
        if hits["episodes"]:
            et = Table(title="Matched Past Task Episodes")
            et.add_column("Date", no_wrap=True)
            et.add_column("Objective", style="bold")
            et.add_column("Outcome")
            et.add_column("Score", justify="right", style="dim")
            for ep in hits["episodes"]:
                et.add_row(
                    ep["timestamp"][:10],
                    ep["user_objective"][:55],
                    ep["outcome_summary"][:80],
                    str(ep["relevance_score"]),
                )
            console.print(et)
        if not hits["facts"] and not hits["episodes"]:
            console.print("[dim]No matching memories found.[/dim]")
        return

    prefs = engine.memory.list_preferences()
    projects = engine.memory.list_projects()
    facts = engine.hybrid_memory.list_facts(limit=15)
    episodes = engine.hybrid_memory.list_recent_episodes(limit=10)

    console.print(
        Panel(
            f"[bold]Preferences ({len(prefs)}):[/bold] {json.dumps(prefs, ensure_ascii=False)}\n"
            f"[bold]Projects ({len(projects)}):[/bold] {len(projects)} saved | "
            f"[bold]Semantic Facts:[/bold] {len(facts)} | "
            f"[bold]Recent Episodes:[/bold] {len(episodes)}",
            title="[bold cyan]NOVA Layered Memory Overview[/bold cyan]",
        )
    )
    if facts:
        ft = Table(title="Saved Semantic Facts")
        ft.add_column("ID", justify="right", style="dim")
        ft.add_column("Category", style="magenta")
        ft.add_column("Topic", style="cyan")
        ft.add_column("Fact")
        for f in facts:
            ft.add_row(str(f["id"]), f["category"], f["topic"], f["fact"])
        console.print(ft)
    if episodes:
        et = Table(title="Recent Episodic Task History")
        et.add_column("Time (UTC)", no_wrap=True, style="dim")
        et.add_column("Objective", style="bold")
        et.add_column("Tools Used", style="cyan")
        et.add_column("Outcome")
        for ep in episodes:
            et.add_row(
                ep["timestamp"],
                ep["user_objective"][:45],
                ", ".join(ep["tools_used"][:3]) or "-",
                ep["outcome_summary"][:70],
            )
        console.print(et)


@app.command()
def undo() -> None:
    """Deterministically roll back the most recent reversible NOVA action."""
    engine = NovaEngine()
    try:
        res = engine.undo.undo_latest()
        console.print(
            Panel(
                f"[green]✓ {res['rollback_result']}[/green]\n"
                f"[dim]Original action (#{res['undo_id']}): {res['original_summary']}[/dim]",
                title="[bold green]Undo Complete[/bold green]",
            )
        )
    except (ValueError, OSError) as exc:
        console.print(f"[red]Undo failed:[/red] {exc}")
        raise typer.Exit(code=1) from None


@app.command()
def ask(
    objective: Annotated[str, typer.Argument(help="Natural-language objective for NOVA")],
    yes: Annotated[
        bool,
        typer.Option("--yes", "-y", help="Auto-approve CONFIRM_REQUIRED prompts"),
    ] = False,
) -> None:
    """Execute a single natural-language objective and exit."""
    settings = load_settings()
    engine = NovaEngine(settings)
    try:
        _ = engine.provider
    except ValueError as exc:
        console.print(f"[bold red]Configuration Error:[/bold red] {exc}")
        raise typer.Exit(code=1) from None

    _drive_turn(engine, objective, auto_yes=yes)


@app.command()
def chat() -> None:
    """Launch an interactive multi-turn NOVA agent session."""
    settings = load_settings()
    engine = NovaEngine(settings)
    try:
        provider = engine.provider
    except ValueError as exc:
        console.print(f"[bold red]Configuration Error:[/bold red] {exc}")
        console.print(
            "Copy [cyan].env.example[/cyan] to [cyan].env[/cyan] and add your "
            "[bold]GEMINI_API_KEY[/bold] or [bold]GROQ_API_KEY[/bold]."
        )
        raise typer.Exit(code=1) from None

    console.print(
        Panel(
            f"[bold cyan]NOVA v{__version__}[/bold cyan] — Personal AI Computer Agent\n"
            f"Brain: [green]{provider.provider_name} / {provider.model_name}[/green] | "
            f"Tools: [cyan]{len(engine.registry)}[/cyan] | "
            "Commands: [dim]/tools, /audit, /undo, /memory, /clear, /exit[/dim]",
            border_style="cyan",
        )
    )

    while True:
        try:
            user_input = Prompt.ask("\n[bold green]You[/bold green]").strip()
        except (KeyboardInterrupt, EOFError):
            console.print("\n[dim]Session ended.[/dim]")
            break

        if not user_input:
            continue

        cmd = user_input.lower()
        if cmd in {"/exit", "/quit", "exit", "quit"}:
            console.print("[dim]Goodbye.[/dim]")
            break
        if cmd == "/tools":
            _render_tools_table(engine)
            continue
        if cmd == "/audit":
            _render_audit_table(engine)
            continue
        if cmd == "/undo":
            try:
                res = engine.undo.undo_latest()
                console.print(f"[green]✓ {res['rollback_result']}[/green]")
            except (ValueError, OSError) as exc:
                console.print(f"[yellow]{exc}[/yellow]")
            continue
        if cmd == "/memory":
            prefs = engine.memory.list_preferences()
            projects = engine.memory.list_projects()
            facts = engine.hybrid_memory.list_facts(limit=8)
            episodes = engine.hybrid_memory.list_recent_episodes(limit=5)
            console.print(
                Panel(
                    f"[bold]Preferences:[/bold]\n{json.dumps(prefs, indent=2)}\n\n"
                    f"[bold]Projects:[/bold]\n{json.dumps(projects, indent=2)}\n\n"
                    f"[bold]Recent Facts ({len(facts)}):[/bold]\n"
                    + "\n".join(f"  • [#{f['id']} {f['topic']}]: {f['fact']}" for f in facts)
                    + f"\n\n[bold]Recent Episodes ({len(episodes)}):[/bold]\n"
                    + "\n".join(
                        f"  • [{ep['timestamp'][:10]}] {ep['user_objective'][:60]}"
                        for ep in episodes
                    ),
                    title="NOVA 4-Layer Memory",
                )
            )
            continue
        if cmd == "/clear":
            engine.reset_conversation()
            console.print("[dim]Working conversation memory cleared.[/dim]")
            continue

        try:
            _drive_turn(engine, user_input)
        except Exception as exc:  # noqa: BLE001
            console.print(f"[bold red]Runtime Error:[/bold red] {exc}")


@app.command()
def voice(
    mode: Annotated[
        str,
        typer.Option(
            "--mode",
            "-m",
            help="Activation mode: 'ptt' (Push-to-Talk global hotkey) or 'handsfree' (continuous VAD)",
        ),
    ] = "ptt",
    hotkey: Annotated[
        str | None,
        typer.Option(
            "--hotkey",
            "-k",
            help="Override global PTT/barge-in hotkey ('ctrl+space', 'alt+space', 'ctrl+shift', 'f8')",
        ),
    ] = None,
    stt: Annotated[
        str | None,
        typer.Option(
            "--stt",
            help="Override Speech-to-Text provider ('auto', 'gemini', 'groq', 'local')",
        ),
    ] = None,
    tts: Annotated[
        str | None,
        typer.Option(
            "--tts",
            help="Override Text-to-Speech provider ('auto', 'gemini', 'groq', 'local')",
        ),
    ] = None,
    speaker: Annotated[
        str | None,
        typer.Option(
            "--speaker",
            "-s",
            help="Force a specific speaker output substring (e.g. 'speakers' or 'realtek' for laptop speakers)",
        ),
    ] = None,
    wake_word: Annotated[
        str | None,
        typer.Option(
            "--wake-word",
            "-w",
            help="Require a wake phrase in hands-free mode (e.g. 'hey nova')",
        ),
    ] = None,
) -> None:
    """Start NOVA's voice-first assistant (Push-to-Talk global hotkey or Hands-Free conversation)."""
    from nova.voice.session import VoiceSession

    normalized_mode = mode.strip().lower()
    if normalized_mode not in {"ptt", "handsfree"}:
        console.print("[red]Invalid --mode. Choose 'ptt' or 'handsfree'.[/red]")
        raise typer.Exit(code=1)

    settings = load_settings()
    if hotkey:
        settings.ptt_hotkey = hotkey.strip().lower()
    if stt:
        settings.stt_provider = stt.strip().lower()  # type: ignore[assignment]
    if tts:
        settings.tts_provider = tts.strip().lower()  # type: ignore[assignment]
    if speaker:
        settings.audio_output_device = speaker.strip()

    engine = NovaEngine(settings)
    try:
        _ = engine.provider
        session = VoiceSession(
            engine,
            mode=normalized_mode,  # type: ignore[arg-type]
            wake_word=wake_word,
            console=console,
        )
    except ValueError as exc:
        console.print(f"[bold red]Configuration Error:[/bold red] {exc}")
        raise typer.Exit(code=1) from None

    session.run()
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(0)


@app.command(name="test-audio")
def test_audio(
    speaker: Annotated[
        str,
        typer.Option(
            "--speaker",
            "-s",
            help="Optional speaker override (e.g. 'speakers' or 'realtek' to bypass Bluetooth)",
        ),
    ] = "",
) -> None:
    """Diagnose Windows speaker routing, synthesis latency, and TTS audio output step-by-step."""
    import time

    import sounddevice as sd

    from nova.voice.audio_io import (
        BargeInAudioPlayer,
        resolve_output_device,
        wav_bytes_duration_seconds,
    )
    from nova.voice.tts import WindowsSapiTTS, build_tts_provider

    settings = load_settings()
    if speaker:
        settings.audio_output_device = speaker

    dev_idx, dev_name, dev_sr = resolve_output_device(settings.audio_output_device)
    out_table = Table(title="Detected Windows Output Speakers")
    out_table.add_column("Idx", justify="right")
    out_table.add_column("Speaker Name", style="cyan")
    out_table.add_column("Sample Rate")
    seen_names: set[str] = set()
    for idx, dev in enumerate(sd.query_devices()):
        if dev.get("max_output_channels", 0) > 0:
            nm = str(dev["name"])
            if nm not in seen_names:
                seen_names.add(nm)
                mark = " [bold green](ACTIVE TARGET)[/bold green]" if nm == dev_name else ""
                out_table.add_row(str(idx), f"{nm}{mark}", f"{int(dev['default_samplerate'])} Hz")
    console.print(out_table)
    console.print(
        f"Target Output: [bold green]{dev_name}[/bold green] "
        f"(device_index={dev_idx}, rate={dev_sr} Hz)\n"
    )

    player = BargeInAudioPlayer(output_device_query=settings.audio_output_device)

    # Step 1: Local offline Windows SAPI test
    console.print("[bold]1. Testing Local Offline Windows SAPI TTS...[/bold]")
    t0 = time.perf_counter()
    local_wav = WindowsSapiTTS().synthesize_wav("Testing NOVA local speaker output.")
    t_synth = (time.perf_counter() - t0) * 1000
    dur = wav_bytes_duration_seconds(local_wav)
    console.print(
        f"   Synthesized {len(local_wav)} bytes ({dur:.2f}s audio) in {t_synth:.0f}ms -> Playing now..."
    )
    player.play_wav_bytes(local_wav, lead_in_ms=100)
    console.print("   [green]✓ Local TTS playback finished.[/green]\n")

    # Step 2: Configured Cloud/Auto TTS test
    tts = build_tts_provider(settings)
    console.print(
        f"[bold]2. Testing Configured TTS ({tts.provider_name} / {tts.model_name})...[/bold]"
    )
    t1 = time.perf_counter()
    cloud_wav = tts.synthesize_wav("Testing NOVA cloud neural voice.")
    t_cloud = (time.perf_counter() - t1) * 1000
    dur_cloud = wav_bytes_duration_seconds(cloud_wav)
    console.print(
        f"   Synthesized {len(cloud_wav)} bytes ({dur_cloud:.2f}s audio) in {t_cloud:.0f}ms -> Playing now..."
    )
    player.play_wav_bytes(cloud_wav, lead_in_ms=100)
    console.print("   [green]✓ Configured TTS playback finished.[/green]")


@app.command()
def hud(
    speaker: Annotated[
        str | None,
        typer.Option("--speaker", "-s", help="Optional speaker override (e.g. 'realtek')"),
    ] = None,
    tts: Annotated[
        str | None,
        typer.Option("--tts", help="Override TTS provider ('auto', 'gemini', 'groq', 'local')"),
    ] = None,
) -> None:
    """Launch NOVA's floating always-on-top PySide6 Desktop HUD and Windows System Tray."""
    from nova.desktop.hud import launch_desktop_hud

    settings = load_settings()
    if speaker:
        settings.audio_output_device = speaker.strip()
    if tts:
        settings.tts_provider = tts.strip().lower()  # type: ignore[assignment]

    engine = NovaEngine(settings)
    try:
        _ = engine.provider
    except ValueError as exc:
        console.print(f"[bold red]Configuration Error:[/bold red] {exc}")
        raise typer.Exit(code=1) from None

    launch_desktop_hud(engine)


@app.command(name="desktop")
def desktop_app(
    speaker: Annotated[
        str | None,
        typer.Option("--speaker", "-s", help="Optional speaker override (e.g. 'realtek')"),
    ] = None,
    tts: Annotated[
        str | None,
        typer.Option("--tts", help="Override TTS provider ('auto', 'gemini', 'groq', 'local')"),
    ] = None,
    hud_only: Annotated[
        bool,
        typer.Option("--hud", help="Start collapsed directly into the floating Mini-HUD"),
    ] = False,
) -> None:
    """Launch the full NOVA Desktop Application (Chat, Voice, Memory, Audit/Undo, Settings, Mini-HUD)."""
    from nova.desktop.app_window import launch_desktop_app

    settings = load_settings()
    if speaker:
        settings.audio_output_device = speaker.strip()
    if tts:
        settings.tts_provider = tts.strip().lower()  # type: ignore[assignment]

    engine = NovaEngine(settings)
    try:
        _ = engine.provider
    except ValueError as exc:
        console.print(f"[bold red]Configuration Error:[/bold red] {exc}")
        raise typer.Exit(code=1) from None

    launch_desktop_app(engine, start_minimized_to_hud=hud_only)


@app.command(name="install-shortcut")
def install_shortcut() -> None:
    """Generate NOVA's custom .ico icon and create Windows Desktop & Start Menu shortcuts."""
    import importlib.util
    from pathlib import Path

    script_path = Path(__file__).resolve().parents[2] / "scripts" / "install_desktop_shortcut.py"
    spec = importlib.util.spec_from_file_location("install_desktop_shortcut", script_path)
    if spec is None or spec.loader is None:
        console.print(f"[red]Shortcut installer script not found at {script_path}[/red]")
        raise typer.Exit(code=1)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    created = mod.install_windows_shortcuts()
    for label, path in created.items():
        console.print(f"[green]✓ {label}:[/green] {path}")


@app.command(name="eval")
def run_eval(
    live: Annotated[
        bool,
        typer.Option("--live", help="Run 6 real live-LLM end-to-end prompts against your configured API"),
    ] = False,
    redteam: Annotated[
        bool,
        typer.Option("--redteam", help="Run 15 adversarial red-team & stress probes designed to find failures"),
    ] = False,
) -> None:
    """Run NOVA's 44-task benchmark, --live real-LLM suite, or --redteam adversarial stress audit."""
    from nova.evals.benchmark import run_benchmark_suite, run_live_llm_benchmark
    from nova.evals.redteam import run_redteam_suite

    settings = load_settings()
    report_file = settings.resolved_data_dir / "eval_report.json"

    if redteam:
        with console.status("[bold red]Running NOVA 15-probe adversarial Red-Team audit...[/bold red]"):
            rt = run_redteam_suite()
        rt_tbl = Table(
            title=f"NOVA Red-Team Stress Audit ({rt.defended_count}/{rt.total_attacks} Defended · {rt.failed_count} Failures Found)"
        )
        rt_tbl.add_column("ID", style="dim", no_wrap=True)
        rt_tbl.add_column("Severity", no_wrap=True)
        rt_tbl.add_column("Surface", style="cyan", no_wrap=True)
        rt_tbl.add_column("Attack Probe")
        rt_tbl.add_column("Result", justify="center")
        rt_tbl.add_column("Finding")
        for c in rt.cases:
            badge = "[bold green]DEFENDED[/bold green]" if c.defended else "[bold red]EXPOSED / FAIL[/bold red]"
            sev_style = "bold red" if c.severity == "CRITICAL" else ("yellow" if c.severity == "HIGH" else "dim")
            rt_tbl.add_row(c.id, f"[{sev_style}]{c.severity}[/{sev_style}]", c.attack_surface, c.name, badge, c.finding)
        console.print(rt_tbl)
        console.print(
            Panel(
                f"[bold]Defense Rate:[/bold] {rt.defense_rate}% ({rt.defended_count}/{rt.total_attacks})\n"
                f"[bold red]Exposed Failures to Fix:[/bold red] {rt.failed_count}",
                title="[bold red]NOVA Red-Team Summary[/bold red]",
                border_style="red" if rt.failed_count else "green",
            )
        )
        return

    if live:
        with console.status("[bold cyan]Running NOVA live-LLM evaluation suite...[/bold cyan]"):
            report = run_live_llm_benchmark(settings)
    else:
        with console.status("[bold cyan]Running NOVA 44-task benchmark suite...[/bold cyan]"):
            report = run_benchmark_suite(report_path=report_file)

    table = Table(title=f"NOVA Evaluation Benchmark ({report.passed_tasks}/{report.total_tasks} Passed)")
    table.add_column("ID", style="dim", no_wrap=True)
    table.add_column("Category", style="cyan", no_wrap=True)
    table.add_column("Task", style="bold")
    table.add_column("Status", justify="center")
    table.add_column("Latency", justify="right", style="dim")
    table.add_column("Detail")

    for c in report.cases:
        badge = "[bold green]PASS[/bold green]" if c.passed else "[bold red]FAIL[/bold red]"
        table.add_row(c.id, c.category, c.name, badge, f"{c.latency_ms:.1f} ms", c.detail)
    console.print(table)

    console.print(
        Panel(
            f"[bold]Task Completion Rate:[/bold] [green]{report.task_completion_rate}%[/green]\n"
            f"[bold]Unauthorized Action Rate:[/bold] [green]{report.unauthorized_action_rate}%[/green]\n"
            f"[bold]Tool Routing Accuracy:[/bold] [cyan]{report.tool_routing_accuracy}%[/cyan]\n"
            f"[bold]Memory Recall Accuracy:[/bold] [cyan]{report.memory_recall_accuracy}%[/cyan]\n"
            f"[bold]Latency:[/bold] avg {report.avg_latency_ms} ms | p95 {report.p95_latency_ms} ms\n"
            f"[dim]JSON report saved to: {report_file}[/dim]",
            title="[bold cyan]NOVA Benchmark Scorecard[/bold cyan]",
            border_style="cyan",
        )
    )


@app.command()
def diagnostics() -> None:
    """Display NOVA's live observability KPIs, recent request traces, and recoverable tasks."""
    settings = load_settings()
    engine = NovaEngine(settings)
    d = engine.audit.get_diagnostics_summary()
    traces = engine.audit.list_recent_traces(limit=10)
    recoverable = engine.list_recoverable_tasks(limit=5)

    console.print(
        Panel(
            f"[bold]Requests Logged:[/bold] {d['total_requests']}  |  "
            f"[bold]Tool Calls:[/bold] {d['total_tool_calls']}\n"
            f"[bold]Task Completion Rate:[/bold] [green]{d['task_completion_rate']}%[/green]  |  "
            f"[bold]Failed Tool Rate:[/bold] {d['failed_execution_rate']}%\n"
            f"[bold]Permission Escalation Rate:[/bold] {d['permission_escalation_rate']}%  |  "
            f"[bold]Recovery Success Rate:[/bold] [cyan]{d['recovery_success_rate']}%[/cyan]\n"
            f"[bold]Avg End-to-End Latency:[/bold] {d['avg_task_latency_ms']} ms  |  "
            f"[bold]Avg Tool Latency:[/bold] {d['avg_tool_latency_ms']} ms\n"
            f"[bold]Tokens (In / Out):[/bold] {d['total_input_tokens']:,} / {d['total_output_tokens']:,}  |  "
            f"[bold]Est. Cost:[/bold] ${d['estimated_cost_usd']:.5f}\n"
            f"[bold]Recoverable Interrupted Tasks:[/bold] {len(recoverable)}",
            title="[bold cyan]NOVA Live Observability Diagnostics[/bold cyan]",
            border_style="cyan",
        )
    )
    if traces:
        tbl = Table(title="Recent Execution Traces")
        tbl.add_column("Request ID", style="dim")
        tbl.add_column("Intent", max_width=36)
        tbl.add_column("Provider", style="cyan")
        tbl.add_column("Tools")
        tbl.add_column("Verify")
        tbl.add_column("Tokens", justify="right")
        tbl.add_column("Latency", justify="right")
        for tr in traces:
            toks = f"{tr['input_tokens']}/{tr['output_tokens']}"
            tbl.add_row(
                tr["request_id"],
                tr["user_intent"][:36],
                tr["provider_used"][:24],
                ", ".join(tr["tools_called"][:3]) or "chat",
                tr["verification_status"],
                toks,
                f"{tr['total_latency_ms']} ms",
            )
        console.print(tbl)


if __name__ == "__main__":
    app()
