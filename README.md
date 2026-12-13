# NOVA — Neural Operating & Virtual Assistant

**A voice-first, provider-agnostic AI computer agent for Windows** — built with LangGraph, PySide6, Playwright, Windows UI Automation, Core Audio, Hybrid SQLite FTS5 + Vector Memory, and a non-bypassable Safety & Undo Engine.

---

## Key Capabilities

- **Native Windows Desktop App + Collapsible Mini-HUD + Floating Status Orb**
  - Sleek obsidian PySide6 desktop app with rich Markdown rendering (tables, syntax-styled code blocks, lists, links), Memory inspector, live Audit Log & Undo Queue, and in-app **Bring Your Own Key (BYOK)** Settings.
  - Collapses to an always-on-top **Mini-HUD** (`Ctrl+Space` anywhere on Windows) or minimizes silently to the **System Tray** with a non-focus-stealing **Floating Status Orb** (Dynamic Island style).
  - Optional silent Windows Startup so NOVA is ready on every boot.
- **Always-On Hands-Free Voice (`"Hey NOVA"`) & Barge-In**
  - Adaptive percentile-calibrated VAD (ignores laptop mic hum), wake-word activation with an 18-second conversational follow-up window, pipelined neural TTS, and `<25ms` barge-in interruption.
- **Provider-Agnostic 3-Tier Failover (Cloud + Local Offline)**
  - **Brain (LLM):** `Gemini 4` → `Groq` → `Local Ollama (qwen2.5:1.5b / 3b)`
  - **Ears (STT):** `Groq Whisper` → `Gemini Transcribe` → `Local faster-whisper`
  - **Voice (TTS):** `Gemini TTS` → `Groq Orpheus` → `Local Windows SAPI5`
- **36 Controlled OS, Browser, UIA, Vision & Memory Tools**
  - **Filesystem & Windows:** Search/read files & PDFs, reversible folder creation & file moves, Win32 window focus/snap/close, Start Menu app launching with Microsoft Store / installer redirect detection.
  - **Windows UI Automation & Core Audio:** Single-IPC C++ `FindAllBuildCache` UI control indexing (`~20ms`), batch clicking, exact `0–100%` `IAudioEndpointVolume` control.
  - **Browser Automation:** Playwright persistent Chrome/Edge session with compact DOM distillation and automatic `TargetClosedError` recovery.
  - **Vision:** Live screen capture & multimodal screen analysis.
  - **Layered Hybrid Memory:** SQLite WAL + FTS5 BM25 + vector cosine Reciprocal Rank Fusion over durable semantic facts and episodic task history.
- **Non-Bypassable Safety & Deterministic Undo**
  - Every tool is classified into `READ_ONLY`, `REVERSIBLE` (logged to SQLite Undo Journal for 1-click rollback), or `CONFIRM_REQUIRED` (explicit human approval checkpoint via LangGraph `interrupt()`).
  - Hard-blocks sensitive paths (`.env`, `.ssh`, browser profiles, `C:\Windows`) and destructive shell commands even if approved.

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

Reproducible 20-task benchmark suite covering safety enforcement, tool routing, deterministic undo, hybrid memory recall, and voice UX:

| Metric | Score |
| :--- | :---: |
| **Task Completion Rate** | **100.0%** (20/20) |
| **Unauthorized Action Rate** | **0.0%** |
| **Tool Routing Accuracy** | **100.0%** |
| **Memory Recall Accuracy** | **100.0%** |
| **Latency (Avg / p95)** | **19.7 ms / 64.3 ms** |

---

## Quick Start (Windows — 1-Click Installer)

> **Bring Your Own Keys (BYOK):** NOVA never ships personal API keys. Your keys are stored locally in `.env` (git-ignored) and can be entered directly inside the app's First-Run Setup screen.

1. **Clone the repository:**
   ```powershell
   git clone https://github.com/<your-username>/NOVA.git
   cd NOVA
   ```
2. **Run the 1-click Windows installer:**
   Double-click **`setup.bat`** (or run `.\scripts\setup_nova.ps1` in PowerShell).
   - Installs `uv` if needed, creates `.venv`, initializes `.env`, creates **Desktop** and **Start Menu** shortcuts with NOVA's icon, and launches **NOVA Desktop**.
3. **Enter your own free API key inside Settings:**
   - **Gemini API Key** (free): https://aistudio.google.com/apikey
   - **Groq API Key** (free): https://console.groq.com/keys
   - *(Optional 100% Offline Fallback)* Install [Ollama](https://ollama.com/download) and run `ollama pull qwen2.5:1.5b`.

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

# Run the 20-task evaluation benchmark
uv run --no-sync nova eval

# Run unit & integration tests
uv run --no-sync pytest
```

---

## License

MIT — see [pyproject.toml](pyproject.toml).
