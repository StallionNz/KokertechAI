# KokertechAI

An **offline-first, local-only AI platform** for Windows. KokertechAI runs a local
LLM in-process, keeps all state on your own disk, and drives it through a PyQt6
desktop dashboard, a Flask web UI, and a headless terminal CLI.

No cloud API keys. No data leaving the machine.

Until recently this repository was a private working repo; the documentation that
lived under `docs/` (internal architecture notes, session logs, and planning
records) has been removed and is not part of this tree.

---

## What it is

KokertechAI is not a chat wrapper. It is a coordinated stack of components that
share one in-process AI backend and one local memory store:

- **Local LLM** — `llama-cpp-python` running GGUF models fully in-process. No
  separate inference server and no external API. A mock mode is available for
  offline testing and CI.
- **Desktop dashboard** — PyQt6 application (`main.py` → `app_core.py`) with 32
  tab and widget modules across 34 files in `tabs/` covering chat, memory
  browsing, plugins, health, neural graph, cognitive agency, computer use, and
  more.
- **Web UI** — Canonical Architecture V2 FastAPI app on port `:5050`
  (`kokerpro_fastapi.py`), alongside the legacy Flask app (`kokerpro_web.py` /
  `kokertechai web --legacy`).
- **Terminal CLI** — `kokertech_terminal.py` plus the `cli/` package: Rich
  output, slash commands, and persisted sessions.
- **Memory system** — SQLite vault with embeddings and tiered
  (semantic / episodic / long-term) memory.
- **Plugin registry** — 28 native plugins with metadata and enable/disable UI.
- **Workflow engine** — YAML-based pipeline orchestration with step-type routing.
- **Sub-agent system** — specialised personas (researcher, coder, auditor,
  planner) coordinated through `sub_agents.py` and `services/`.
- **Docker sandbox** — executes generated Python in an isolated container, with
  automatic fallback to a local subprocess when Docker is unavailable.

## Requirements

- Windows (the desktop layer assumes it; the CLI and services are portable)
- Python 3.11+ (`tox.ini` declares `py311, py314`; CI pins 3.11, and the suite is
  developed on 3.14 — see the `pytest.ini` header)
- Optional: Docker, for the code sandbox
- Optional: a local GGUF model file

Dependencies are pinned in `requirements.txt` and hash-locked in `requirements.lock`.

## Quick start

```bash
python -m venv .venv
.venv/Scripts/activate      # bash on Windows (Git Bash): source .venv/Scripts/activate
pip install --require-hashes --no-deps -r requirements.lock
```

Then launch whichever surface you need:

```bash
python main.py                # PyQt6 desktop dashboard (primary GUI entrypoint)
python kokerpro_fastapi.py    # Architecture V2 FastAPI web UI on :5050
python kokerpro_web.py        # Legacy Flask web UI on :5050
python kokertech_terminal.py  # headless terminal CLI
```

## Testing

The suite lives in `tests/` and is designed for parallel execution:

```bash
python scripts/run_parallel_chunked.py   # full suite, chunked (recommended)
python -m pytest tests/test_ai_base.py   # a single file
```

A monolithic `pytest` run over the whole suite is not supported — the chunked
runner exists because the full suite crashes xdist workers in one process.

Releases are cut by pushing a `v*` tag; see [`docs/RELEASING.md`](docs/RELEASING.md)
for the version-bump checklist and the publish step.

## Pre-flight gates

`scripts/run_all_gates.py` is the repo's quality gate runner. It enforces doc
hygiene, anchor integrity, lint baselines, silent-catch and singleton-reset
patterns, corruption recurrence, config-mode pins, and more.

```bash
python scripts/run_all_gates.py           # all gates
python scripts/run_all_gates.py --fast    # fast subset only
python scripts/run_all_gates.py --json    # machine-readable output
python scripts/run_all_gates.py --verbose # full output per gate
```

## Terminal CLI & Slash Commands

The interactive terminal CLI (`python kokertech_terminal.py`) provides 50+ built-in slash commands:

| Category | Key Commands | Description |
| --- | --- | --- |
| **Conversation** | `/undo`, `/retry`, `/clear`, `/pin`, `/system` | Manage context turns, retry prompts, pin messages |
| **Model & Health** | `/model`, `/health`, `/vram`, `/temp`, `/ctx` | Hot-swap models, check VRAM, run health diagnostics |
| **Code & Diagnostics** | `/code`, `/diff`, `/search`, `/audit`, `/test` | Autonomous coding agent, git diff viewer, test runner |
| **External & RAG** | `/rag`, `/web`, `/scan`, `/pipe`, `/multi` | Deep research, webpage context fetch, pipeline shell execution |
| **Memory & Vault** | `/sql`, `/graph`, `/snapshot`, `/restore` | Query vault DB, inspect knowledge graphs, save snapshots |
| **Sessions** | `/save`, `/load`, `/sessions`, `/fork`, `/export` | Session lifecycle, tagging, merging, and exports |
| **Customization** | `/persona`, `/theme`, `/prompt`, `/alias`, `/config` | Switch personas, customize prompts, configure settings |

### Autonomous Coding Workflows

The terminal CLI features a built-in coding agent with interactive patch confirmation, diff rendering, and git snapshot tracking:

1. **Investigate and patch a defect**:
   ```text
   >>> /code Refactor html_sanitizer.py to scope quote unescaping to tag delimiters
   ⚡ [Buffy Mode] Analyzing file context...
   Proposed diff:
   --- a/html_sanitizer.py
   +++ b/html_sanitizer.py
   ...
   Apply this diff to workspace? [Y/n]: y
   ✔ Applied patch cleanly.
   ```

2. **Inspect and verify changes**:
   ```text
   >>> /diff
   >>> /git
   >>> /test
   ```

3. **Multi-model speculative drafting**:
   ```text
   >>> /config speculative_drafting_enabled true
   >>> /config speculative_draft_provider local_llm
   >>> /config speculative_verifier_provider cloud_llm
   ```

## Architecture V2 Modular Vault

The memory layer is structured around the modular `vault/` package:

- `vault/core.py` — Vault configuration, path resolution, and schema management
- `vault/db.py` — SQLite connection lifecycle with thread-safe connection pooling (`timeout=15.0`)
- `vault/graph.py` — Knowledge graph extraction, node/edge persistence, and semantic traversal
- `vault/journal.py` — Episodic memory journal and session logging
- `vault/search.py` — FTS5 hybrid search and embedding similarity ranking
- `vault/sessions.py` — Session state persistence and metadata tracking

## Repository layout

| Path | Contents |
| --- | --- |
| `*.py` (root) | Core modules — AI backend, app core, vault, controllers, services |
| `app_core.py`, `main.py` | PyQt6 dashboard entry points |
| `tabs/` | Dashboard tab modules |
| `plugins/` | Native plugin implementations |
| `services/` | Backend service layer (code intelligence, tool use, prompts, …) |
| `vault/` | Modular Architecture V2 vault package (core, db, graph, journal, search, sessions) |
| `cli/` | Terminal CLI package with 50+ slash commands & autonomous coding agent |
| `agent/` | Agent behaviour contracts |
| `.agents/` | Bundled skills (local working tree only) |
| `scripts/` | Pre-flight gates, test runners, maintenance tooling |
| `tests/` | Test suite |
| `vscode-freebuff-agents/` | VS Code agent extension sources (local working tree only) |

`docs/`, `.agents/`, and `vscode-freebuff-agents/` are gitignored: they exist in
the local working tree but are not part of this repository.

## Status

Actively developed. Interfaces and module layout may change without notice
between commits.

## License

KokertechAI is licensed under the **GNU Affero General Public License v3.0**
(AGPL-3.0-or-later). The full text is in [`LICENSE`](LICENSE).

Copyright (C) 2026 Kokertech Pty Ltd.

Under the AGPL, if you run a modified version of this software as a network
service, you must make the corresponding source available to that service's
users.
