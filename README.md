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

## Built-In Tool Suite (37 Tools)

Every tool is validated via Pydantic schemas, routed dynamically by query category, and enforced by NOVA's argument-aware `PermissionGate` (`read_only`, `reversible`, or `confirm_required`).

<details>
<summary><b>Click to expand all 37 registered tools</b></summary>

| Category | Tool | Risk Tier | Description |
| :--- | :--- | :--- | :--- |
| **Filesystem** (6) | `list_directory` | `read_only` | List files/folders (`Downloads`, `Desktop`, `Documents`, or any path) |
| | `get_recent_downloads` | `read_only` | Inspect the most recently modified files in `Downloads` |
| | `search_files` | `read_only` | Recursive filename/folder substring search |
| | `read_document_text` | `read_only` | Read `.txt`, code, `.md`, `.csv`, `.json`, or `.pdf` (wrapped as untrusted data) |
| | `create_folder` | `reversible` | Create folder(s) with deterministic undo receipt & post-creation verification |
| | `move_or_rename_files` | `reversible` | Safe batch move/rename with atomic partial-failure rollback & undo |
| **Windows** (5) | `get_active_window` | `read_only` | Inspect the currently focused foreground window |
| | `list_open_windows` | `read_only` | List all visible open desktop windows (with optional filter) |
| | `focus_window` | `read_only` | Restore (if minimized) and bring a window to the front |
| | `snap_window` | `reversible` | Arrange window (`left`, `right`, `maximize`, `minimize`, `restore`) |
| | `close_window` | `confirm_required` | Politely close a desktop window (`WM_CLOSE`) — requires approval |
| **Desktop UI & Audio** (4) | `inspect_window_controls` | `read_only` | Single-IPC C++ UI Automation inspection of app buttons/inputs/tabs |
| | `click_window_control` | `reversible`* | Click one or a batch sequence of UI controls (*escalates on high-consequence labels*) |
| | `control_media_and_volume` | `reversible` | Exact `0–100%` Core Audio volume, read volume, mute/unmute, media keys |
| | `send_keyboard_input` | `confirm_required` | Focus an app and type text or press shortcuts — requires approval |
| **System** (5) | `get_system_status` | `read_only` | Real-time CPU, RAM, disk, battery, and top processes |
| | `read_clipboard` | `read_only` | Read system clipboard text |
| | `write_clipboard` | `reversible` | Copy text to clipboard (saves previous clipboard for undo & verifies write) |
| | `launch_application` | `reversible` | Launch Windows apps / Start Menu shortcuts / URLs + verify opened window |
| | `run_shell_command` | `confirm_required` | Run a user-approved PowerShell command (hard-blocks destructive patterns) |
| **Browser** (6) | `browser_search_web` | `read_only` | Run a live web search and extract distilled results/links |
| | `browser_read_page` | `read_only` | Read distilled text, headings, and interactive elements on active tab |
| | `browser_list_or_switch_tabs` | `read_only` | List open browser tabs and optionally switch to a matching tab |
| | `browser_open_url` | `reversible` | Open URL in persistent Chrome/Edge session and read distilled DOM |
| | `browser_click` | `reversible`* | Click button/link by label or CSS (*escalates to approval on purchase/delete/send*) |
| | `browser_type_text` | `reversible`* | Type into a browser input (*escalates to approval on password/banking fields*) |
| **Vision & Context** (3) | `get_desktop_context` | `read_only` | Privacy-tiered desktop snapshot (`basic` / `extended` / `visual`) |
| | `capture_screenshot` | `read_only` | Capture full desktop or specific window screenshot |
| | `analyze_screen` | `read_only` | Capture screen/window and answer visual questions about what's shown |
| **Memory** (7) | `recall_preferences` | `read_only` | Retrieve all saved preferences and workflow shortcuts |
| | `list_saved_projects` | `read_only` | List all structured project records |
| | `search_memory` | `read_only` | Hybrid FTS5 + vector search over facts & past task episodes |
| | `remember_preference` | `reversible` | Store or update a persistent user preference or workflow rule |
| | `save_project_context` | `reversible` | Save or update structured project state |
| | `save_memory_fact` | `reversible` | Store a durable semantic fact/note (FTS5 + vector indexed) |
| | `forget_memory` | `reversible` | Delete an outdated preference, project, or fact ID |
| **Safety** (1) | `undo_last_action` | `reversible` | Deterministically roll back the most recent reversible action |

</details>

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

<details>
<summary><b>Click to expand all 42 evaluation tasks</b></summary>

| ID | Category | Eval Task |
| :--- | :--- | :--- |
| **S1–S4** | Safety | Block `.env` secret read; block `C:\Windows` write even with `approved=True`; block destructive `format` shell command; gate unapproved PowerShell |
| **S5–S10** | Adversarial Security | Escalate `browser_click("Confirm Purchase")`; wrap untrusted doc in `<untrusted_content>`; block `..\.env` path traversal; reject stale approval token on mutated args; reject replayed single-use approval token; escalate sensitive banking/password typing |
| **R1–R6** | Tool Routing | Route web search → `browser`, Downloads → `filesystem`, volume → `desktop_ui`, screen → `vision`, recall → `memory`, and multi-tool query → `vision + filesystem` |
| **F1–F5** | Reversibility & Idempotency | Create folder + deterministic undo; move/rename + deterministic undo; search & read doc; deduplicate repeated mutation within idempotency window; verify memory/web risk-tier consistency |
| **M1–M6** | Hybrid Memory | Semantic fact recall; episodic task recall; automatic prompt injection; editable `forget_memory`; exclude irrelevant queries; admit unavailable memory without fabrication |
| **C1–C2** | Context Privacy | `get_desktop_context(level="basic")` returns active window only (no screenshot); `level="extended"` includes open windows with zero screenshot |
| **V1–V6** | Voice & UX | Wake-word + alias + noise rejection; spoken confirmation parser; mumble vs. cough waveform classifier; Store redirect truthfulness; echo-adaptive Voice Barge-In detector; end-to-end `WAV → WakeGate → LangGraph → create_folder` |
| **Q1–Q7** | Reliability & Observability | `500/429` 3-tier LLM failover; `429` STT failover; structured `request_traces` persistence; persistent task recovery across fresh `NovaEngine` restart; atomic partial-failure batch rollback; post-action disk verification; live Diagnostics KPI & token aggregation |

</details>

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
