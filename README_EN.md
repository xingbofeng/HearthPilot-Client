<div align="center">
  <img src="frontend/public/logo.png" alt="HearthPilot-Client Logo" width="112" height="112" />
  <h1>HearthPilot-Client</h1>
  <p><strong>An Unofficial Open-Source AI Model Training, Evaluation &amp; Post-Match Replay Client for <a href="https://github.com/AmazingAmbudance/HearthPilot">HearthPilot</a> — Built for PyTorch RL Self-Play, Multi-Channel Trajectory Sampling, Hard-Case Review &amp; Electron Architecture Study</strong></p>
  <p><a href="README.md">简体中文</a> · <strong>English</strong></p>
  <p>
    <a href="https://github.com/xingbofeng/HearthPilot-Client/releases/latest"><img src="https://img.shields.io/github/v/release/xingbofeng/HearthPilot-Client?display_name=tag&label=Latest%20Release&color=16a34a" alt="Latest Release" /></a>
    <a href="LICENSE"><img src="https://img.shields.io/badge/License-AGPL--3.0%20%2F%20MIT%20SDK-blue.svg" alt="License: AGPL-3.0 / MIT SDK" /></a>
    <img src="https://img.shields.io/badge/Focus-Python%20%7C%20PyTorch%20%7C%20Game%20AI%20Research-16a34a" alt="Python | PyTorch | Game AI Research" />
    <img src="https://img.shields.io/badge/Platform-macOS%20arm64%20%26%20Windows%20x64-0f172a" alt="Platform: macOS arm64 & Windows x64" />
    <img src="https://img.shields.io/badge/Desktop-Electron%2034%20%2B%20Portless%20IPC-2563eb" alt="Electron 34 + Portless RPC" />
    <img src="https://img.shields.io/badge/Engine-HearthPilot%20%2B%20FasterStone%20%2B%20Open%20SDK-ea580c" alt="HearthPilot + FasterStone + Open SDK" />
  </p>
  <p>
    <a href="https://github.com/xingbofeng/HearthPilot-Client/releases/latest"><strong>⬇️ Download Stable (Latest Release)</strong></a>
    &nbsp;·&nbsp;
    <a href="https://github.com/xingbofeng/HearthPilot-Client/releases"><strong>🧪 Try Preview (Pre-release / Beta)</strong></a>
  </p>
</div>

---

> [!CAUTION]
> **Important Notice · Project Scope, Code Provenance & Legal Disclaimer (Please Read Carefully)**
>
> 1. **Strictly for Personal Technology Learning & Model Evaluation**: This repository is positioned as an **unofficial open-source Model Training & Evaluation Client** for [`HearthPilot`](https://github.com/AmazingAmbudance/HearthPilot), created solely for personal learning and open-source study of **AI, Machine Learning (PyTorch deep learning / reinforcement learning & neural search), Python engineering, and cross-platform Electron desktop development**.
> 2. **Evaluation Harness Purpose, Post-Match Replay Sampling & Operation-Layer Provenance (Important Notice)**:
>    - **Real-Environment Evaluation & Post-Match Replay Harness**: All live evaluation execution and read-only probe capabilities exist strictly as an **end-to-end model evaluation and trajectory capture harness** to inspect trained `HearthPilot` checkpoints, passively archive bounded `.jsonl.zst` board trajectories for post-match blunder review, and feed hard cases directly back into `FasterStone` self-play training.
>    - **External Box Adapter for Reference Trajectories & Baseline Comparison**: The optional Windows NetEase Box (DOM/OCR) adapter is used strictly to **collect teacher reference trajectories for offline imitation learning / behavior cloning and provide a turn-by-turn comparison baseline** in the Sample & Hard-Case Library.
>    - **Operation-Layer Provenance**: The author's own study and engineering focus is strictly on the offline simulator wrapper (`hpc-sim-pilot`), local training & mirrored paired-evaluation workbench, zero-source `.pt2` model export, MIT-licensed policy evaluation protocol (`hpc-protocol`), and portless Electron desktop shell. **All operation-layer and UI-interaction code in this repository (`packages/hpc-operator/` and related external adapters) is ported and assembled from predecessor open-source projects ([`hslegend-arriver`](https://gitee.com/donaldyip/hslegend-arriver), `HSArriver-Moyu`, and `AutoHS`)—the author did NOT write or produce original game operation-layer code**, and keeps it solely for model evaluation verification, read-only `Power.log` state-machine parsing, and offline replay testing (`scripts/replay_pilot.py`).
> 3. **Permanently Free · No Money, Paid Services, Sponsorships, or Donations Accepted (Important Notice)**: This project is 100% free and open source. **The author does NOT accept any form of money, paid customization, donations, tips, paid groups, sponsorships, or commercial engagements.** Any channel charging fees or selling services under this project's name is unauthorized and fraudulent.
> 4. **No Commercial or ToS-Violating Use**: This project does not modify, inject into, or reverse-engineer game client memory or network protocols. **Any commercial use, paid boosting/leveling service, mass deployment, or activity violating the *Hearthstone* / Blizzard / NetEase EULA or third-party software terms is strictly prohibited.** This project neither encourages nor supports online ranked rule violations.
> 5. **Mandatory First-Launch Agreement & 100% Local Zero-Telemetry Privacy**: On first launch, the client presents a mandatory **AI Research & Non-Commercial User Agreement Gate** (`ComplianceAgreementGate`) requiring explicit confirmation of all 3 compliance commitments before entering (declining exits cleanly). All training, trajectory archives, and replay data stay 100% local with zero telemetry; batch `.zip` sample exports, AI review prompts, and diagnostic logs enforce automatic PII redaction (stripping BattleTags, player nicknames, host paths, and sensitive environment variables).
> 6. **User Responsibility & Rights-Holder Contact**: Users bear sole responsibility for how they use the source code; the author and contributors accept no liability for any direct or indirect consequences. If any rights holder believes content in this repository is inappropriate, please open a GitHub Issue and we will promptly cooperate to modify or remove the relevant module. If you do not agree with these terms, please stop cloning, compiling, or studying this project and delete local copies.

---

## Overview

**HearthPilot-Client** (`HPC`) is an **unofficial, independent third-party AI Model Training, Evaluation & Post-Match Replay Client** built around the upstream open-source project **[`HearthPilot`](https://github.com/AmazingAmbudance/HearthPilot)** (not officially affiliated with or maintained by the upstream `HearthPilot` repository). Supporting **macOS Apple Silicon (`arm64`)** and **Windows 10 / 11 (`x64`)**, it wraps `HearthPilot` and `FasterStone` with a cross-platform Electron UI covering the full research loop: **multi-channel trajectory capture & hard-case review → targeted offline self-play training → same-seed mirrored paired evaluation → end-to-end model verification**.

Key evaluation and engineering topics covered in this workspace:

- **Offline Simulation & Local Model Training Center (PyTorch / ExIt / Gumbel · Official Champion Ensemble)**: Built on top of the high-speed offline simulator `FasterStone` and the latest upstream [`HearthPilot`](https://github.com/AmazingAmbudance/HearthPilot), defaulting to the official **8-model heterogeneous Text Transformer + AutoStoneNet champion ensemble** (one-click on-demand download with full SHA-256 verification, preserved across client upgrades without bloating desktop installers); also includes hardware backend detection (Apple Silicon `Metal MPS`, Windows NVIDIA `cu132`/`cu128`/`cu124`, or `CPU`), time-budgeted round planning, 30-card deckstring validation, round-level pause/resume, and `.zip` experiment archives.
- **Bounded-Memory Sample & Hard-Case Library, Authentic Top-Down Hearthstone Replay & Redacted AI Review**: Passively streams per-step board snapshots across `HearthPilot` (live & read-only overlay), NetEase Box (DOM & OCR), Open SDK / built-in rule policies, manual pure-tracker games, and 256 KB-chunked offline `Power.log` imports directly to disk (`.jsonl.zst` + SQLite WAL index + dual count/MB ring-quota eviction, zero unbounded memory growth). Features a **locked 16:9 Top-Down Hearthstone Battlefield Replay Engine (`ReplaySandtable3D`)** with pixel-aligned Light/Dark boards, Gothic hero arches, sculpted Taunt shields & Divine Shield bubbles, 10-crystal mana tray, official Chinese hand cards, and a 60fps kinetic combat VFX engine (minion wind-up & lunge slam, trauma screen shake, spark/shockwave bursts, `-X` jagged red damage starbursts, card slam dust, and spell comet projectiles, plus Actual vs. AI marching arrows), alongside classic 3-column inspection, multi-select PII-redacted `.zip` batch export, zero-API local Claude Code / Codex review prompts (`analysis.jsonl` roundtrip), Hard-Case Benchmark regression checks, and automatic opponent 30-card archetype inference for one-click targeted `FasterStone` self-play training.
- **Standalone Pure-Log Dual-Sided Deck Tracker HUD & Meta Analytics (`perception/tracker`)**: Operates 100% passively from `Power.log`, `Decks.log`, and `Arena.log` (zero memory reading or injection, native fullscreen overlay across macOS Apple Silicon & Windows, strictly clamped outside the `4:3` interactive stage with click-through enforcement so automated evaluation is never obstructed):
  - **Player Deck & Top/Bottom Deck-Order Tracking**: Auto-binds Constructed/Arena decks, computes exact hypergeometric draw probabilities, Highlander active indicator, and known **Top-of-Deck / Bottom-of-Deck card order** across Dredge, Waveshaping, Sir Finley, and sunken/placed cards;
  - **Opponent Hand Tracking, IDF Archetype Prediction & Bayesian Secret Helper**: Tracks per-slot hand turn age, mulligan keeps, coins, forge/trade states, and created-by origins; predicts opponent Constructed archetypes; and runs a **20-event Bayesian Secret Helper** (with Witness guard, multi-secret FIFO uniqueness deduction, Firestone popularity + archetype priors, and low-risk probe advice);
  - **Exact Board/Lethal Calculator & Graveyard Resurrect Pools**: Solves deterministic two-tier lethal (Windfury, Rush taunt-breaking, weapon non-stacking / Doomhammer multiplication, live hand discounts, coins, and bypass-vs-break Taunt comparison); separates **minion Resurrect Pool (`%` odds + Deathrattle/Reborn/Tribe filters)**, **Burned vs. Discarded history**, and **Cast Spell School pools**;
  - **Unified Constructed/Arena In-Game Discover, Deck-Aware Mulligan & Matchup Matrix**: Scores live Discover choices (with lethal/survival tactical tags and remaining-deck `Tutor Pool` probabilities), provides 30-card curve-aware mulligan verdicts and Arena next-turn threat warnings, and powers the **Deck Tracker & Data** workbench tab (11×11 class matchup heatmap, **Standard Meta Tier Decks with 1-click handoff into `FasterStone` training**, personal Arena run archive, and Firestone 10–12 win Arena reference decks).
- **Same-Seed Mirrored Paired Evaluation & End-to-End Verification**: Eliminates draw-order variance offline by running baseline and candidate models across identical seeds with swapped first/second player turns (40–500 simulated games), reporting net win-rate delta (`pp`), McNemar significance `p`-values, going-first/second splits, and learning curves; complements offline benchmarks with a read-only overlay and real-environment evaluation harness to inspect checkpoint quality (`.pt` / `.pt2`), surface edge-case flaws, and record diagnostic trajectories.
- **Training Data Collection & Reference Baseline (Optional Box DOM Adapter)**: Optionally connects to the NetEase Box DOM channel on Windows to **collect reference policy trajectories as offline training data (imitation learning / behavior cloning)** and provide a side-by-side comparison baseline against trained checkpoints.
- **Model Engineering & Zero-Source Portable Graphs (`.pt2`)**: Includes a PyTorch 2 `torch.export` packaging and numerical parity verifier (`scripts/export_portable_model.py`) for exporting modified Python neural networks as standalone `.pt2` inference graphs, alongside isolated management for experimental community `HearthPilot` branches (`.zip` or Git) without overwriting the built-in baseline.
- **Arena Experiment Workbench (Multi-Source Weighted Draft Scorer & Evaluation Overlay)**: Inspired by [`Firestone`](https://github.com/Zero-to-Heroes/firestone), [`HdtArenaHelper`](https://github.com/dokson/HdtArenaHelper), and [`Arena-Tracker`](https://github.com/supertriodo/Arena-Tracker), supports four selectable draft sources — defaulting to **Multi-Source Fusion (Firestone + HSReplay ONLY, strictly excluding NetEase Box)** with independent per-source Leave-One-Out empirical-Bayes shrinkage, robust MAD logistic normalization, 23-feature L2 ridge backstop, Firestone `outside_bucket` debiasing & 6+ win pick-rate tie-breaking, HSReplay measured 1+3 package win rates, class-aware mana curves, bidirectional synergies, and class-availability-damped dead-card penalties; provides a pixel-aligned low-latency evaluation overlay (publishing scores only after 2-frame stability to prevent mid-animation flicker, showing both weighted and per-source scores), active-draft resume (`Continue`) & anti-duplicate-ticket safety locks, multi-source divergence audit logs, and optional Windows NetEase Box DOM baseline comparison with strict ticket/gold safety gates (Runestones strictly prohibited; see [Arena Multi-Source Draft Algorithm Guide (Chinese)](docs/ARENA_DRAFT_ALGORITHM.md)).
- **MIT Open Policy Evaluation Protocol (`hpc-protocol v1.1`) & Portless Coding Agent (MCP) Integration**: Defines `Protocol v1.1` across 13 canonical actions, authoritative `DebugPrintOptions()` legal action enumeration, and state-fingerprint revision tokens via [`packages/hpc-strategy-template`](packages/hpc-strategy-template) (including both pure-Python rule and zero-dependency OpenAI/DeepSeek/Ollama `llm_strategy_example.py` starters); ships a zero-TCP-port stdio MCP server (`hpc mcp`, 11 tools) so Codex, Claude Code, Cursor, and Antigravity can inspect PII-redacted blunders, scaffold policies, run `FasterStone` mirrored benchmarks, or drive live step-by-step evaluation turns (`agent:interactive`).
- **Cross-Platform Desktop Engineering & Portless IPC**: Demonstrates Electron 34 + React 18 + Ant Design 5 communicating with an embedded Python 3.12 / `.NET 10` backend purely over stdio NDJSON JSON-RPC (zero local network ports), paired with renderer crash diagnostics (`render-guard.cjs`) and atomic concurrent SQLite configuration storage.
- **Read-Only Log State Machine & Offline Replay (Ported from `hslegend-arriver`)**: Refactors community-originated `Power.log` / `Decks.log` incremental state tracking and read-only HUD visualization for offline replay verification (`scripts/replay_pilot.py`) and study of complex game-log events (Discover, Choose One, `RESET_GAME` timeline reconstruction).

---

## Feature Showcase

> **Standalone Pure-Log Dual-Sided Deck Tracker HUD (Fullscreen Live Overlay · Zero Memory Injection · Clamped Outside 4:3 Stage)**
> Tracks Constructed & Arena decks, Highlander active lamp, exact hypergeometric draw odds, mana curve, dynamic in-game counters (Elemental streak, Dark Gifts, Off-class cards), opponent hand turn tags (`T1·留`), Arena next-turn threat warnings, board attack totals, and Graveyard / Resurrect pools:

![Standalone Pure-Log Dual-Sided Deck Tracker HUD](docs/images/tracker-hud-ingame.jpg)

<table>
  <tr>
    <td width="50%">
      <strong>Evaluation Cockpit · Exclusive Single-Select MCP Agent &amp; LLM API</strong><br />
      <sub>Side-by-side with HearthPilot &amp; HSBox; auto-detects Codex, Claude Code, Cursor, and Antigravity, enforces exclusive client binding, writes host-native runtime MCP configs in 1 click, and copies tailored takeover prompts</sub><br /><br />
      <img src="docs/images/mcp-agent-cockpit.png" alt="MCP / Coding Agent Cockpit" width="100%" />
    </td>
    <td width="50%">
      <strong>Sample &amp; Replay Library · Locked 16:9 Top-Down Battlefield Replay</strong><br />
      <sub>Board-aligned tabletop playback with 60fps combat VFX, lethal badge, turn-by-turn action timeline, redacted .zip export, and 1-click handoff into FasterStone targeted retraining</sub><br /><br />
      <img src="docs/images/replay-battlefield.png" alt="Top-Down Hearthstone Battlefield Replay" width="100%" />
    </td>
  </tr>
  <tr>
    <td width="50%">
      <strong>Deck Tracker &amp; Data · Standard Meta Tier Decks (11-Class Visual Grid)</strong><br />
      <sub>Combines Firestone meta feeds with V7 baseline matching, showing key card art banners, mana curves, dust costs, 30-card modal previews with flex-slot diffs, and 1-click training handoff</sub><br /><br />
      <img src="docs/images/tracker-meta-decks.png" alt="Standard Meta Tier Decks" width="100%" />
    </td>
    <td width="50%">
      <strong>Deck Tracker &amp; Data · Pure-Log HUD, Matchup Matrix &amp; Instant Replay</strong><br />
      <sub>Zero-injection pure-log dual-sided HUD, 11-class matchup win-rate heatmap, 12-win Arena reference runs, and auto-linked recent matches with instant replay jump</sub><br /><br />
      <img src="docs/images/tracker-dashboard.png" alt="Deck Tracker Dashboard & Matchup Matrix" width="100%" />
    </td>
  </tr>
</table>

<details>
<summary>More Screenshots: Same-Seed Mirrored Evaluation &amp; Portable Model Manager</summary>
<br />
<table>
  <tr>
    <td width="50%">
      <strong>Same-Seed Mirrored Paired Evaluation (52-Deck Standard Pool)</strong><br /><br />
      <img src="docs/images/eval-pool-vs-deck.png" alt="Mirrored Paired Evaluation" width="100%" />
    </td>
    <td width="50%">
      <strong>Model Manager &amp; Zero-Source Portable Graphs (.pt2)</strong><br /><br />
      <img src="docs/images/model-manager-portable.png" alt="Portable Model Manager" width="100%" />
    </td>
  </tr>
</table>
</details>

---

## Platform Support

| Platform & Architecture | Status | Notes |
| :--- | :--- | :--- |
| **macOS · Apple Silicon (M1 / M2 / M3 / M4, `arm64`)** | **✅ Full Support** | macOS 14+ recommended; supports `PyTorch Metal MPS` training and offline evaluation. Supports launching directly into **Training-Only Mode** without granting OS accessibility permissions. |
| **macOS · Intel (`x86_64`)** | **⚠️ Not Targeted** | Lacks Apple Silicon `MPS` acceleration; Apple Silicon Mac or Windows x64 is recommended for experiments. |
| **Windows 10 / 11 (`x64`)** | **✅ Full Support** | Launches with standard user privileges (`asInvoker`); supports CPU simulation and opt-in isolated NVIDIA CUDA PyTorch installation (GTX 16 / RTX 20–50 series compatibility checks). |

---

## Quickstart (Prebuilt Releases & Source Study)

### 0. Download Prebuilt Desktop Releases (Stable / Pre-release)

Standalone packages bundle Python 3.12, PyTorch, `.NET 10` FasterStone offline simulator, and official baseline weights out of the box:

| Release Channel | Download Link | Notes |
| :--- | :--- | :--- |
| **Stable (Latest Release)** | 👉 **[Download Latest Stable](https://github.com/xingbofeng/HearthPilot-Client/releases/latest)** | Recommended for daily study and experiments (Windows Setup/Portable + macOS Apple Silicon DMG/ZIP). |
| **Preview (Pre-release / Beta)** | 👉 **[All Releases & Pre-releases](https://github.com/xingbofeng/HearthPilot-Client/releases)** | Early access to upcoming Arena and training improvements marked `Pre-release` on GitHub Releases. |

Platform packages:

- **Windows 10 / 11 (`x64`)**: `HearthPilot-Client-Setup-*-win-x64.exe` (standard installer) or `HearthPilot-Client-Portable-*-win-x64.exe` (portable edition, runs with standard `asInvoker` privileges).
- **macOS Apple Silicon (`arm64`)**: `HearthPilot-Client-*-arm64.dmg` (or `HearthPilot-Client-*-arm64-mac.zip`); drag `HearthPilot-Client.app` into `/Applications`. For ad-hoc signed builds, run `xattr -cr /Applications/HearthPilot-Client.app` once if Gatekeeper quarantines the app.

### 1. Development Environment Setup

Prerequisites: [uv](https://docs.astral.sh/uv/) (Python 3.12), `.NET 10 SDK (>= 10.0.402)`, Node.js 22+, and `pnpm 8+`.

```bash
# 1. Clone the repository and initialize the HearthPilot submodule
git clone --recursive https://github.com/xingbofeng/HearthPilot-Client.git
cd HearthPilot-Client
make submodule-init

# 2. Install Python dependencies, build the offline FasterStone simulator, and fetch baseline weights
uv run --no-project --python 3.12 scripts/env_bootstrap.py --mirror official

# 3. Install frontend & desktop dependencies
pnpm --dir frontend install --frozen-lockfile
pnpm --dir desktop install --frozen-lockfile

# 4a. Local hot-reload development mode (recommended — no full rebuild per edit)
#     - Frontend: Vite HMR (http://127.0.0.1:5173) for instant TSX/CSS updates
#     - Backend: runs live repo Python source and watches .py files to reload the RPC engine (~1s when idle; deferred while a task is active; manual trigger via Ctrl+Alt+R or tray menu)
#     - Falls back to an already-installed HearthPilot-Client binary if desktop/node_modules is absent
# Windows (double-click or run in terminal; requests UAC elevation unless --no-elevate is passed):
.\start.bat
# macOS:
./start.sh
# (Or cross-platform: node scripts/dev-desktop.mjs / pnpm --dir desktop run dev)

# 4b. Or build static frontend assets and launch normally
pnpm --dir desktop run build:web
pnpm --dir desktop start
```

### 2. Offline Replay, Simulator Benchmarking & Test Suite

Run inference replay, offline simulator evaluation, and regression tests directly from the terminal without opening any game client:

```bash
# Verify offline Power.log state-machine parsing and neural-search inference on fixture logs
uv run python scripts/replay_pilot.py

# Benchmark the MIT strategy template inside the real offline FasterStone simulator
uv run python packages/hpc-strategy-template/eval_sim.py --deck1 打脸法 --deck2 艾雅贼 --seeds 10

# Run full Python regression suite + frontend/Electron unit tests + UI build check
make test

# Run environment & dependency diagnostics
uv run python -m hpc_operator.guardian.selfcheck
```

### 3. Local Training, Sample Replay & Paired Evaluation (Desktop Workbench)

On first launch, tick all 3 commitments on the **Research & Non-Commercial User Agreement Gate** (on macOS, you can then choose **Training-Only Mode** to skip desktop permissions):

- **Offline Self-Play & Rollout Training (`Model Training & Evaluation`)**: Run ExIt / Gumbel self-play or offline trajectory training with custom 30-card deckstrings, pause/resume, VRAM cleanup, and checkpoint archiving.
- **Mirrored Paired Evaluation**: Compare a baseline checkpoint (e.g. `R12a`) against a candidate model under identical seeds with swapped turn order across the 52-deck pool or a targeted single deck, producing win-rate delta (`pp`), McNemar `p`-value, and learning curves.
- **Sample & Replay Library (Top-Level Navigation, Top-Down Hearthstone Battlefield Replay & Closed-Loop Retraining)**: View live passive-recording status and recent trajectories directly from the home **Evaluation & Recording Workbench**, jump to the top-level **Sample & Replay Library** to inspect **locked Top-Down Hearthstone Battlefield Replays** or 3-column board snapshots, import historical `Power.log` files, export PII-redacted `.zip` archives or local AI review prompts, and hand off blunder matchups directly into `FasterStone` targeted self-play training.
- **Deck Tracker & Data (Top-Level Navigation, Standalone Pure-Log HUD & Meta Browser)**: Run the zero-injection pure-log dual-sided HUD anytime without loading neural weights (with compact single-screen HUD appearance settings and optional auto-archiving of manual matches into auto-linked tabletop replays), inspect your 11-class win-rate matrix and jump straight into any recent match **Replay**, browse **Firestone Standard Meta Tier Decks** (vivid 11-class visual cards, 30-card modal previews with flex-slot diffs, copy deckstrings, or send directly into `FasterStone` self-play fine-tuning), and explore public 10–12 win Arena decks.
- **Custom Models & Isolated `HearthPilot` Forks**: Import fine-tuned `.pt` weights, zero-source `.pt2` portable packages, or isolated experimental `HearthPilot` forks under `data/custom_pilots/`. See the detailed technical guide:

👉 **[Custom Models & Experimental HearthPilot Engines Guide (Chinese)](docs/CUSTOM_MODELS.md)**

### 4. Arena Experiment Workbench (Multi-Source Weighted Draft Scorer & Overlay)

Open **Evaluation & Recording Workbench → Arena** to explore Arena draft scoring models and cross-platform overlay geometry:

- **Multi-Source Weighted Draft Scorer (`hpc_strategies.arena`)**: Switch between **Multi-Source Fusion (default: Firestone + HSReplay only, strictly excluding NetEase Box)**, **Firestone**, **HSReplay**, and **NetEase Box (Windows only)**. Combines per-source Leave-One-Out Bayesian shrinkage, MAD logistic standardization, 23-feature ridge calibration (`fit_ridge.py`), Firestone `outside_bucket` debiasing, HSReplay 1+3 package win rates, class-aware curves, bidirectional synergies, and dead-card penalties. Full formulas, ablation benchmarks, and audit log schema:

👉 **[Arena Multi-Source Draft Algorithm Guide (Chinese)](docs/ARENA_DRAFT_ALGORITHM.md)**

- The **low-latency draft overlay** reads `Arena.log` incrementally to show the drafted cards and mana curve. Scores publish only after 2-frame stability confirmation (preventing mid-animation flicker), unfinished drafts resume cleanly via the `Continue` lobby button, and available source scores & disagreements are logged for each pick in `logs/arena_draft_*.jsonl`.
- The **Windows external adapter** lets you configure draft scoring and match baseline sampling independently (e.g., drafting with Multi-Source Fusion while using NetEase Box DOM as a reference-policy comparison & training-data baseline). Tavern Ticket and Gold options are off by default, active runs enforce a hard anti-duplicate-purchase lock, and Runestones are strictly excluded.

### 5. Implementing a Custom Research Policy (MIT Open SDK v1.1)

To benchmark your own Python heuristic, tree search, RL service, or LLM HTTP endpoint against `FasterStone`:

1. Copy [`packages/hpc-strategy-template`](packages/hpc-strategy-template) (includes both pure-Python `strategy.py` and zero-dependency OpenAI / DeepSeek / Ollama `llm_strategy_example.py`) and implement `StrategyProvider.decide(obs: GameObservation) -> DecisionTrace` with `hpc.toml`:
   ```toml
   [strategy]
   id = "my.research-policy"
   name = "My Research Policy"
   version = "0.1.0"
   protocol_version = "1.1"
   entrypoint = "strategy:MyStrategy"
   transport = "subprocess"
   modes = ["advise", "actuate"]
   timeout_ms = 4000
   ```
2. Run offline paired matches in `FasterStone`:
   ```bash
   uv run python packages/hpc-strategy-template/eval_sim.py --deck1 打脸法 --deck2 艾雅贼 --seeds 10
   ```
3. Mount the plugin directory, `.zip`, or remote HTTP endpoint in **Evaluation & Recording Workbench → Switch Engine → Manage External Strategies**, test single frames in the **Dry-Run Playground**, or launch **FasterStone Same-Seed Paired Evaluation** directly from the modal.

### 6. Coding Agent Integration & Local Portless MCP Server (`hpc mcp` · Protocol v1.1)

`HearthPilot-Client` includes a built-in stdio MCP server (`hpc mcp`, JSON-RPC 2.0 auto-detecting JSON-Lines and `Content-Length` framing) with **zero TCP ports**:

- **Dual-Mode Portless Architecture & PII Guardrails**: When the desktop app is open, `hpc mcp` bridges to the live engine over an owner-only `0600` Unix Domain Socket (macOS) or Named Pipe (Windows); when closed, it automatically falls back to headless SQLite WAL `SampleLibrary` + `FasterStone` access. Every outbound observation and log payload passes through `SampleRedactor` to strip BattleTags, nicknames, host paths, and secrets.
- **How to Launch `hpc mcp`**:
  1. **From Source Workspace (`.venv` direct launch recommended for zero cold-start lock overhead)**:
     ```bash
     # Option A: Workspace virtualenv Python (recommended for MCP client configs)
     /path/to/HearthPilot-Client/.venv/bin/python -m hpc_operator.cli mcp

     # Option B: Via uv
     uv run --project /path/to/HearthPilot-Client python -m hpc_operator.cli mcp
     ```
  2. **From Prebuilt Desktop Release (embedded Python 3.12 runtime)**:
     ```bash
     # macOS Apple Silicon
     /Applications/HearthPilot-Client.app/Contents/Resources/runtime/python/bin/python3 -m hpc_operator.cli mcp

     # Windows x64
     C:\Path\To\HearthPilot-Client\resources\runtime\python\python.exe -m hpc_operator.cli mcp
     ```
  3. **One-Click Auto-Setup & Exclusive Single-Select Binding in Desktop UI (Recommended)**: In the primary **1. Evaluation Inference Source** row (side-by-side with **HSBox** and **HearthPilot**), select **`MCP / Agent`**:
     - **Exclusive MCP Client Takeover**: Auto-detects local **Codex / Claude Code / Cursor / Antigravity** installations and writes host-native absolute runtime paths + full `PYTHONPATH`/`HPC_RUNTIME` env vars across macOS `.app`, Windows NSIS Setup, and Windows Portable builds (auto-flagging outdated paths if moved). Radio-card selection enforces exclusive single-client binding via `HPC_MCP_CLIENT_ID` (rejecting non-selected clients with `CLIENT_NOT_SELECTED` and tagging replays with e.g. `MCP · Claude Code`), plus a one-click **Copy Play Prompt** button;
     - **LLM API / SDK**: Fill in your own `Base URL`, `Model`, and `API Key` (stored locally with `0600` permissions) to enable zero-code OpenAI-compatible fast inference in one click.

- **Client Configuration Examples**:
  - **OpenAI Codex CLI**:
    ```bash
    codex mcp add hearthpilot-client \
      --env HPC_PROJECT_ROOT=/path/to/HearthPilot-Client \
      --env PYTHONUTF8=1 \
      -- /path/to/HearthPilot-Client/.venv/bin/python -m hpc_operator.cli mcp
    ```
  - **Claude Code**:
    ```bash
    claude mcp add hearthpilot-client \
      -e HPC_PROJECT_ROOT="/path/to/HearthPilot-Client" \
      -e PYTHONUTF8=1 \
      -- "/path/to/HearthPilot-Client/.venv/bin/python" -m hpc_operator.cli mcp
    ```
  - **Cursor / Antigravity / Standard `mcpServers` JSON**:
    ```json
    {
      "mcpServers": {
        "hearthpilot-client": {
          "command": "/path/to/HearthPilot-Client/.venv/bin/python",
          "args": ["-m", "hpc_operator.cli", "mcp"],
          "env": {
            "HPC_PROJECT_ROOT": "/path/to/HearthPilot-Client",
            "PYTHONUTF8": "1"
          }
        }
      }
    }
    ```

- **11 MCP Tools Across Two Research Workflows**:
  1. **Offline Blunder Diagnosis, Policy Scaffolding & Simulator Benchmarking** (no game client required): `hpc_status`, `hpc_cards_lookup`, `hpc_samples_list`, `hpc_sample_inspect`, `hpc_strategy_scaffold` (`rule` or `llm`), `hpc_strategy_dry_run`, `hpc_benchmark_hard_cases` (supports comparing against `HearthPilot` or rule baselines), `hpc_sim_eval_paired` (`FasterStone` mirrored paired matches), and `hpc_desktop_sync_plugin`.
  2. **Online Step-by-Step Evaluation Control (`agent:interactive`)**: Explicitly enable **Allow Local MCP Agent Step Control** in **Manage External Strategies → Coding Agent (MCP)** (disabled by default), switch the active engine to `agent:interactive`, and start the Read-Only HUD or Live Evaluation probe. Your Coding Agent loops `hpc_live_wait_turn` (receiving `DebugPrintOptions()` authoritative `legal_actions` and a `state_fingerprint`-bound one-time `decision_token`) and `hpc_live_submit_action`. Stale tokens reject with zero clicks (`STALE_REVISION`), there is **zero silent fallback** to built-in policies on timeout, and `Ctrl+Q` immediately aborts any waiting call (`ABORTED`).

---

## Architecture & Module Boundaries

![HearthPilot-Client System Architecture](assets/architecture.en.png)

The workspace is structured into four strictly separated layers with explicit license and provenance boundaries:

1. **Desktop Workbench & Cross-Language Runtime (`desktop/` + `frontend/`)**: Electron 34 + React 18 / Ant Design 5 UI connected to `desktop/engine/` over portless stdio JSON-RPC, featuring renderer crash diagnostics (`render-guard.cjs`) and SQLite transactional config persistence (see [CONTEXT.md](CONTEXT.md)).
2. **Offline Simulation & Neural Training Layer (`packages/hpc-sim-pilot/`)**: Encapsulates the clean upstream `vendor/HearthPilot` submodule, `.NET 10` FasterStone simulation host (`HpcSimHost`), self-play training & paired evaluation orchestration, zero-source `.pt2` export, and isolated experimental branch management.
3. **Open Research Protocol & Non-Neural Strategy Examples (`packages/hpc-protocol/` + `packages/hpc-strategies/`)**:
   - `hpc-protocol` (MIT): Model-agnostic `GameObservation` / `GameAction` / `DecisionTrace` / `StrategyProvider` contracts and `.jsonl.zst` trajectory recording;
   - `hpc-strategies` (GPL-3.0): Pure-Python heuristic baseline policies (`rule:tempo`, `rule:aggro`, `rule:control`, `rule:midrange`), the Arena statistical draft scorer (`hpc_strategies.arena` with Bayesian shrinkage & ridge calibration), plus legacy external-source adapter code migrated from upstream `hslegend-arriver` for structural reference.
4. **Log State Machine & Interaction Layer (`packages/hpc-operator/`, ported from `hslegend-arriver` / `AutoHS`)**: Zero PyTorch / zero `.NET` dependencies; handles `Power.log` / `Decks.log` / `Arena.log` incremental state parsing, card catalog indexing, canonical `GameObservation` adaptation, isolated plugin subprocess transport, and platform viewport geometry—supporting offline log replay and read-only analysis.

---

## Directory Layout

```text
HearthPilot-Client/
├── README.md / README_EN.md           # Bilingual documentation & compliance notice
├── CONTEXT.md                         # Cross-platform runtime packaging notes
├── UPSTREAM.json                      # Upstream baseline commit pins & hslegend-arriver path map
├── .gitmodules                        # HearthPilot Git Submodule declaration
├── Makefile                           # Local test, build, and upstream sync commands
├── LICENSE                            # AGPL-3.0 repository license
├── pyproject.toml / uv.lock           # uv Workspace (Python 3.12) dependency lock
├── assets/                            # Logo & system architecture diagrams
├── docs/                              # Technical guides (CUSTOM_MODELS.md / ARENA_DRAFT_ALGORITHM.md)
├── patches/HearthPilot/               # Ordered *.patch queue for the HearthPilot submodule
│
├── desktop/                           # Electron workbench & portless backend modules
│   ├── main.cjs / preload.cjs         #   Main process, IPC handlers, native file dialogs
│   ├── rpc-bridge.cjs                 #   Portless stdio NDJSON JSON-RPC client bridge
│   ├── bundled-runtime.cjs            #   Embedded Python / .NET 10 / simulator path resolution
│   ├── render-guard.cjs               #   Renderer crash diagnostics & software-rendering fallback
│   ├── match-overlay.cjs              #   Cross-platform read-only decision HUD
│   ├── tracker-overlay.cjs            #   Cross-platform pure-log dual-sided Deck Tracker HUD (4:3 safe-margin clamped)
│   └── engine/                        #   Modular Python desktop service backend
│       ├── rpc_server.py              #     stdio NDJSON request dispatcher
│       ├── tracker.py                 #     Pure-log Deck Tracker daemon, matchup matrix & Standard/Arena meta feeds
│       ├── samples.py                 #     Sample & Replay Library RPCs, offline import & redacted export
│       ├── training.py                #     Training, paired evaluation & model registry RPCs
│       ├── arena.py                   #     Arena draft scoring, read-only overlay & experiment RPCs
│       ├── plugins.py                 #     Open SDK external policy lifecycle RPCs
│       ├── agent.py                   #     Portless local IPC host, live step gate, dry-run & paired eval RPCs
│       ├── settings.py / state.py     #     Configuration, state snapshots & log streaming
│       └── ...                        #     Legacy session adapters migrated from hslegend-arriver
│
├── frontend/                          # React 18 + TypeScript + Ant Design 5 workbench UI
│   ├── src/components/                #   Agreement gate, recording workbench, sample library, training & HUD
│   └── tests/                         #   Frontend, agreement gate, sample library & Electron bridge tests
│
├── packages/                          # 5 decoupled uv workspace packages
│   ├── hpc-protocol/               #   [MIT] Open policy contracts v1.1 (13 actions, state fingerprint & error codes)
│   ├── hpc-strategy-template/      #   [MIT] Research policy starters (rule & zero-dep LLM examples + offline eval)
│   ├── hpc-sim-pilot/              #   [AGPL-3.0] HearthPilot bridge, .pt2 export, training & eval
│   │   ├── dotnet/                    #     HpcSimHost (.NET 10 offline simulation host)
│   │   └── vendor/HearthPilot/        #     [Git Submodule] Upstream AmazingAmbudance/HearthPilot
│   ├── hpc-operator/               #   [GPL-3.0] Log parser, pure-log tracker, sample library, portless MCP server (mcp/) & turn broker
│   └── hpc-strategies/             #   [GPL-3.0] Heuristic baselines, Arena statistical scorer & migrated adapters
│
├── scripts/                           # Offline replay, export, build & upstream sync utilities
│   ├── replay_pilot.py                #   Offline Power.log replay & policy inference verifier
│   ├── export_portable_model.py       #   PyTorch 2 torch.export zero-source .pt2 packager
│   ├── cuda_runtime.py                #   Isolated Windows CUDA (cu132/cu128/cu124) installer
│   ├── build_runtime.py / smoke_runtime.py / env_bootstrap.py
│   └── apply_patches.py / sync_upstream.py / update_pilot.py / export_sdk_repos.py
│
└── tests/                             # Offline replay & regression test suite
    ├── fixtures/                      #   Offline Power.log state-machine fixtures
    ├── test_sample_library.py         #   Bounded sample library, PII redaction, import & handoff tests
    ├── test_training_center.py        #   Training, paired eval, pause/resume & model registry tests
    ├── test_portable_model.py         #   .pt2 export/load & dynamic-shape guard tests
    ├── test_custom_pilot_manager.py   #   Experimental fork import, XML sync & isolation tests
    ├── test_arena_draft.py / test_arena_safety.py # Arena scorer, draft state-machine & safety gate tests
    ├── test_deck_tracker_and_arena_ingame.py # Pure-log tracker, Secret Helper, Lethal, Meta decks & replay auto-heal tests
    ├── test_battle_flow_bugfixes.py   # Live battle flow & HSBox DOM multi-step discover edge-case tests
    ├── test_agent_protocol_and_mcp.py # Protocol v1.1 legal actions, exclusive MCP binding, private IPC & 11 MCP tools
    ├── test_sdk_integration_and_packaging.py # Portless stdio RPC & plugin lifecycle tests
    └── test_macos_port_and_pilot.py / test_bundled_runtime.py / test_upstream_tooling.py ...
```

---

## Common Developer & Upstream Sync Commands

```bash
# Start local hot-reload dev mode (Vite HMR + Python .py watcher reload, no rebuild needed)
.\start.bat                           # Windows (supports --no-elevate)
./start.sh                            # macOS

# Run full Python regression suite + frontend/desktop tests + UI build check
make test

# Check upstream commits for HearthPilot and hslegend-arriver
make upstream-check

# Sync HearthPilot submodule and reapply ordered patches
make sync-pilot

# Dry-run / apply three-way merge from upstream hslegend-arriver via UPSTREAM.json path_map
make sync-arriver-dry
make sync-arriver

# Inspect or switch local experimental checkpoints
uv run python scripts/update_pilot.py status
uv run python scripts/update_pilot.py use /path/to/checkpoint.pt
```

---

## Upstream Attribution & Acknowledgments

This workspace builds upon several open-source community projects. Provenance for each major layer is listed below:

| Upstream Project | Repository | Baseline | Role & Provenance in This Workspace |
| :--- | :--- | :--- | :--- |
| **HearthPilot** | [AmazingAmbudance/HearthPilot](https://github.com/AmazingAmbudance/HearthPilot) | Commit `68d106f` · Release `V7` | Core offline neural-search & training foundation (`.NET 10` search service, `AutoStoneNet` / 8-model champion ensemble, state encoding) |
| **HSLegendArriver (Arriver)** | [donaldyip/hslegend-arriver (Gitee)](https://gitee.com/donaldyip/hslegend-arriver) | Tag `v2026.12.14` · Commit `f55b499` | **Primary upstream source for the ported interaction & adapter layer** (log state machine, post-condition validation, historical adapter architecture) |
| **HSArriver-Moyu** | [tomoe1-1/HSArriver-Moyu](https://github.com/tomoe1-1/HSArriver-Moyu) | Tag `v2026.11.10` · Commit `4a8ced1` | Reference for complex card-event parsing (Old Gods, assembly, Discover, `RESET_GAME` timeline updates) |
| **AutoHS** | [learnerLj/AutoHS](https://github.com/learnerLj/AutoHS)<br/>[Yiyuan-Dong/AutoHS](https://github.com/Yiyuan-Dong/AutoHS) | Commit `3becbf3` | Early state-machine lineage and macOS low-level window/coordinate reference |
| **HdtArenaHelper** | [dokson/HdtArenaHelper](https://github.com/dokson/HdtArenaHelper) | GitHub Main | Reference for weighted Arena draft scoring (Bayesian win-rate shrinkage, mana-curve & synergy nudges, legendary package scoring) and overlay slot alignment |
| **FasterStone / SoloStone** | [KeyStarr/SoloStone](https://github.com/KeyStarr/SoloStone) | Commit `8f58654` | High-speed copy-on-write (CoW) offline rule simulator baseline |
| **SabberStone & HearthDb** | [HearthSim/SabberStone](https://github.com/HearthSim/SabberStone)<br/>[HearthSim/HearthDb](https://github.com/HearthSim/HearthDb) | Commit `1db6e27` | C# offline simulation entity/task models and card metadata foundation |

Many thanks to **AmazingAmbudance**, **Donald-Yip**, **tomoe1-1**, **Yiyuan-Dong**, **learnerLj**, **dokson**, **KeyStarr**, and the **HearthSim community**.

> **Trademarks & Affiliation**: *Hearthstone* and *Blizzard* names, icons, and trademarks belong to Blizzard Entertainment, Inc. or their respective owners. This project is independent and is neither endorsed by nor affiliated with Blizzard Entertainment or NetEase.

---

## License

This repository uses a layered open-source licensing model respecting all upstream copyleft obligations:

- **Open Research Protocol & Template (`packages/hpc-protocol/`, `packages/hpc-strategy-template/`)**: **MIT License**;
- **Ported Log-Parsing & Adapter Layers (`packages/hpc-operator/`, `packages/hpc-strategies/`)**: **GNU General Public License v3.0 (`GPL-3.0`)**;
- **Offline Simulation & Neural Training Layer (`packages/hpc-sim-pilot/` / `HearthPilot` / `FasterStone`)**: **GNU Affero General Public License v3.0 (`AGPL-3.0`)**;
- Under Section 13 compatibility between `GPL-3.0` and `AGPL-3.0`, the combined repository is licensed under **[GNU Affero General Public License v3.0 (AGPL-3.0)](LICENSE)**, preserving all upstream copyright notices and license files.
