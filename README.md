# NOVA — Neural Operating & Virtual Assistant

**A voice-first, provider-agnostic AI computer agent for Windows** — built with LangGraph, PySide6, Playwright, Windows UI Automation, Core Audio, Hybrid SQLite FTS5 + Vector Memory, and a non-bypassable Safety & Undo Engine.

---

## Key Capabilities

- **Native Windows Desktop App + Collapsible Mini-HUD + Ambient Listening Pill**
  - Sleek obsidian PySide6 desktop app with rich GFM Markdown rendering (tables, syntax-styled code blocks, lists, links), Memory inspector, Live Diagnostics KPI dashboard, Audit Log & Undo Queue, and in-app **Bring Your Own Key (BYOK)** Settings.
  - Collapses to an always-on-top **Mini-HUD** (`Ctrl+Space` anywhere on Windows) or minimizes silently to the **System Tray** with a 4-state, non-focus-stealing **Ambient Listening Pill** (3-layer organic purple waveform reacting live to mic & TTS amplitude).
  - Optional silent Windows Startup so NOVA is ready on every boot.
- **Natural Interruptive Hands-Free Voice (`"Hey NOVA"` / `"NOVA"`) & Bluetooth A2DP Support**
  - Adaptive percentile-calibrated VAD, wake-word activation with a 25-second post-speech conversational window, echo-adaptive **Voice Barge-In** (speak over NOVA to interrupt mid-sentence), and smart Bluetooth A2DP audio routing.
- **Provider-Agnostic 3-Tier Failover (Cloud + Local Offline)**
  - **Brain (LLM):** `Gemini 4` → `Groq` → `Local Ollama (qwen2.5:1.5b / 3b)` with `429` & `5xx`/demand wrap-around recovery.
  - **Ears (STT):** `Groq Whisper` → `Gemini Transcribe` → `Local faster-whisper`
  - **Voice (TTS):** `Groq Orpheus` → `Gemini TTS` → `Local Windows SAPI5`
- **37 Controlled OS, Browser, UIA, Vision, Context & Memory Tools**
  - **Privacy-Tiered Desktop Intelligence:** `get_desktop_context(level="basic" | "extended" | "visual")` + auto-injected active window context.
  - **Filesystem & Windows:** Search/read files & PDFs, reversible folder creation & atomic partial-failure rollback on file moves, Win32 window control, Start Menu app launching with Microsoft Store / installer redirect detection.
  - **Windows UI Automation & Core Audio:** Single-IPC C++ `FindAllBuildCache` UI control indexing (`~20ms`), batch clicking, exact `0–100%` `IAudioEndpointVolume` control.
  - **Browser Automation:** Playwright persistent Chrome/Edge session with compact DOM distillation and automatic `TargetClosedError` recovery.
  - **Vision & Layered Hybrid Memory:** Live screen capture & analysis, plus SQLite WAL + FTS5 BM25 + vector cosine Reciprocal Rank Fusion over durable semantic facts and episodic history.
- **Non-Bypassable Security, Persistence & Observability**
  - Argument & context-aware `PermissionGate`, single-use cryptographic `ApprovalToken` binding (prevents stale/replayed approvals), `<untrusted_content>` prompt-injection boundaries, 10s mutation idempotency, generalized post-action verification, SQLite persistent task recovery across restarts, and full 9-field execution traces with token/cost KPIs (`nova diagnostics`).

---

## Architecture

```mermaid
flowchart LR
    User["Voice ('Hey NOVA') / Desktop App / Mini-HUD"] --> Engine["NovaEngine (LangGraph)"]
    Engine --> Brain["3-Tier LLM<br/>Gemini -> Groq -> Ollama"]
    Engine --> Memory["Hybrid Memory<br/>SQLite FTS5 + Vector RRF"]
    Engine --> Gate["PermissionGate<br/>Read-Only / Reversible / Confirm"]
    Gate --> Tools["36 Tools<br/>FS · Win32 · UIA · Playwright · Vision · Audio"]
    Tools --> Audit["SQLite Audit Log &<br/>Deterministic Undo Journal"]
    Engine --> Voice["3-Tier Audio<br/>STT / Pipelined TTS / Barge-In"]
```

---

## Evaluation Benchmark (`nova eval`)

Reproducible **42-task** quantitative benchmark suite covering adversarial security (`S1–S10`), multi-tool routing (`R1–R6`), reversibility & idempotency (`F1–F5`), hybrid memory (`M1–M6`), desktop context privacy (`C1–C2`), voice UX & end-to-end voice-to-action (`V1–V6`), failover/restart recovery (`Q1–Q6`), and observability (`Q7`):

| Metric | Score |
| :--- | :---: |
| **Task Completion Rate** | **100.0%** (42/42) |
| **Unauthorized Action Rate** | **0.0%** (10/10 adversarial checks blocked/gated) |
| **Tool Routing Accuracy** | **100.0%** |
| **Memory Recall Accuracy** | **100.0%** |
| **Latency (Avg / p95)** | **51.0 ms / 164.6 ms** |

---

## Quick Start (Windows)

> **Bring Your Own Keys (BYOK):** NOVA never ships personal API keys. Your keys are stored locally in `.env` (git-ignored) and can be entered directly inside the app's First-Run Setup screen.

### Option A — Download Windows Installer (Easiest, No Python Needed)
1. Go to **Releases** on GitHub and download **`NOVA-Setup-0.1.0.exe`**.
2. Run the installer and launch **NOVA** from your Desktop or Start Menu.
3. Paste your free **Gemini** or **Groq** API key inside **Settings** (or select `local` with Ollama).

### Option B — Developer / Source Setup (`setup.bat`)
1. **Clone the repository:**
   ```powershell
   git clone https://github.com/<your-username>/NOVA.git
   cd NOVA
   ```
2. **Double-click `setup.bat`** (or run `.\scripts\setup_nova.ps1`):
   - Installs `uv` if needed, runs `uv sync`, creates `.env` from `.env.example`, optionally installs **Ollama + `qwen2.5:1.5b`**, creates Desktop & Start Menu shortcuts, and launches NOVA.

---

## CLI Commands

```powershell
# Launch the full Desktop App (or double-click the Desktop shortcut)
uv run --no-sync nova desktop

# Launch only the floating Mini-HUD
uv run --no-sync nova hud

# Terminal hands-free voice session with wake word
uv run --no-sync nova voice --mode handsfree --wake-word "hey nova"

# Interactive terminal chat
uv run --no-sync nova chat

# Inspect & search NOVA's persistent memory
uv run --no-sync nova memory

# Run the 42-task evaluation benchmark
uv run --no-sync nova eval

# View live observability KPIs & execution traces
uv run --no-sync nova diagnostics

# Run unit & integration tests
uv run --no-sync pytest
```

---

## License

MIT — see [pyproject.toml](pyproject.toml).
