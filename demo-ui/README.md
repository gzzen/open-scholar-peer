# Open ScholarPeer — Minimal Codex Demo UI

A self-contained, zero-dependency demo frontend that launches a background **Codex CLI** session (`codex exec --json` / `codex exec resume --json`) to walk through the Open ScholarPeer review workflow.

It lives entirely inside `demo-ui/` and does not modify any core OSP prompts, adapters, scripts, or MCP server code. Removing `demo-ui/` leaves the main repository completely untouched.

## Quickstart

Requirements: Python 3.10+ (stdlib only) and `codex` CLI on `PATH`.

```bash
python3 demo-ui/server.py
```

Then open **http://127.0.0.1:8765** in your browser.

Optional flags:

```bash
python3 demo-ui/server.py --port 8765 --workspace ./.dev --profile deepseek
```

By default, Codex launches with `--profile deepseek` (editable in the **Codex Runtime** panel or via `--profile ""` to use base config).

## What you can do

- **Workspace Switcher:** Attach to any existing OSP-installed directory (auto-detects `.dev/` if present) or click **+ New Workspace** to scaffold a fresh workspace in `/tmp/osp-demo-workspaces/<name>` via `scripts/install_codex.sh`.
- **Step Selection:** Pick individual OSP phases (`0-osp-onboarding` through `6-osp-review`) or select multiple steps, with either **Pause after step** (default, faithful to OSP's human-in-the-loop protocol) or **Auto-advance selected** (demo opt-in).
- **Process Parameters:** Upload or pick a paper, set venue/year, paper ID, cutoff date, custom guidelines, literature rounds (`1–3`), Q&A pairs per criterion (`2–10`), single-criterion re-run filter, `.env` search sources (`OSP_SOURCES`), and Codex runtime options (`-m` model, sandbox policy, session reuse).
- **Live Codex Session & Follow-up Chat:** Streams Codex JSONL events (assistant messages, reasoning, shell commands, MCP calls, file changes, token usage) in real time over SSE, with a **Stop** button and a follow-up composer (`codex exec resume`) to reply to or steer the background session.
- **`.brain/` Artifact Inspector:** Browse and render `final_review.md`, `00_review_guidelines.md` through `05_qa_*.md`, and `session.json` as they are produced.

## Tests

```bash
python3 -m unittest discover -s demo-ui/tests -v
```
