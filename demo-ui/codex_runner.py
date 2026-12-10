"""Background Codex CLI session manager for the Open ScholarPeer demo UI.

Drives `codex exec --json` and `codex exec resume --json` against an OSP
workspace, translates Codex JSONL events into UI-friendly SSE payloads, and
supports single-step, queued multi-step, follow-up messaging, and cancellation.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
import time
from datetime import date
from pathlib import Path
from typing import Any, Callable

from workspace import inspect_workspace

OSP_STEPS: list[dict[str, Any]] = [
    {
        "id": "onboarding",
        "index": 0,
        "skill": "$0-osp-onboarding",
        "label": "Onboarding",
        "short": "Venue, paper & criteria",
        "description": "Locate/convert the paper to .brain/input/paper.md, look up venue criteria, probe search tools, and scaffold Q&A files.",
    },
    {
        "id": "summary",
        "index": 1,
        "skill": "$1-osp-summary",
        "label": "Structured Summary",
        "short": "Claims, method & evidence",
        "description": "Extract core claims, methodology, and cited evidence into 01_structured_summary.md.",
    },
    {
        "id": "literature",
        "index": 2,
        "skill": "$2-osp-literature",
        "label": "Literature Review",
        "short": "1–3 retrieval rounds",
        "description": "Run external retrieval passes (sub-domain, method, temporal) and consolidate into 02_retrieved_literature.md.",
    },
    {
        "id": "historian",
        "index": 3,
        "skill": "$3-osp-historian",
        "label": "Domain Historian",
        "short": "Chronological narrative",
        "description": "Build a chronological sub-domain narrative grouped by inflection points and eras.",
    },
    {
        "id": "baseline_scout",
        "index": 4,
        "skill": "$4-osp-baseline-scout",
        "label": "Baseline Scout",
        "short": "Missing baselines & datasets",
        "description": "Adversarial audit for missing state-of-the-art baselines and datasets with severity ratings.",
    },
    {
        "id": "qa",
        "index": 5,
        "skill": "$5-osp-qa",
        "label": "Multi-Aspect Q&A",
        "short": "Criterion-by-criterion probing",
        "description": "Generate and verify N probing Q&A pairs for each active review criterion.",
    },
    {
        "id": "review",
        "index": 6,
        "skill": "$6-osp-review",
        "label": "Final Review",
        "short": "Venue-formatted synthesis",
        "description": "Synthesize all prior artifacts into .brain/review/final_review.md with grounded citations.",
    },
]

STEPS_BY_ID: dict[str, dict[str, Any]] = {s["id"]: s for s in OSP_STEPS}


def discover_codex_profiles() -> list[str]:
    """List profile names from $CODEX_HOME/*.config.toml (names only, no file reads)."""
    codex_home = Path(os.environ.get("CODEX_HOME") or (Path.home() / ".codex"))
    if not codex_home.is_dir():
        return []
    names: list[str] = []
    for entry in sorted(codex_home.glob("*.config.toml")):
        if entry.is_file():
            profile = entry.name[:-len(".config.toml")]
            if profile:
                names.append(profile)
    return names


def detect_codex_cli(codex_bin: str | None = None) -> dict[str, Any]:
    binary = codex_bin or shutil.which("codex")
    if not binary:
        return {"available": False, "binary": None, "version": None}
    try:
        proc = subprocess.run(
            [binary, "--version"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=5,
        )
        ver = (proc.stdout or proc.stderr or "").strip()
        return {"available": proc.returncode == 0, "binary": binary, "version": ver}
    except Exception as exc:
        return {"available": False, "binary": binary, "version": str(exc)}


def build_step_prompt(
    step_id: str,
    params: dict[str, Any],
    session: dict[str, Any] | None = None,
    lit_round_ctx: dict[str, int] | None = None,
) -> str:
    step = STEPS_BY_ID[step_id]
    phases = (session or {}).get("phases") or {}
    phase_status = (phases.get(step_id) or {}).get("status", "pending")
    extra_instructions = (params.get("extra_instructions") or "").strip()

    lines: list[str] = [
        f"Run the Open ScholarPeer step `{step['skill']}` ({step['label']}).",
        "Follow the skill instructions and always-on OSP rules strictly, and update `.brain/session.json` before finishing.",
    ]

    if step_id == "onboarding":
        paper_path = (params.get("paper_path") or "").strip()
        venue_name = (params.get("venue_name") or "").strip() or "unspecified"
        venue_year = (params.get("venue_year") or "").strip()
        paper_id = (params.get("paper_id") or "").strip() or "unpublished"
        cutoff_date = (params.get("cutoff_date") or "").strip() or date.today().isoformat()
        custom_guidelines = (params.get("custom_guidelines") or "").strip()

        lines.append("")
        lines.append("User-selected onboarding parameters (apply these directly without pausing for terminal confirmation):")
        if paper_path:
            lines.append(f"- Paper file: `{paper_path}` (copy into `.brain/input/` if not already there, and ensure `.brain/input/paper.md` exists).")
        else:
            lines.append("- Paper file: use the paper already present in `.brain/input/` (or workspace root if `.brain/input/` is empty).")
        venue_display = f"{venue_name} {venue_year}".strip() if venue_name != "unspecified" else "unspecified (use generic guidelines)"
        lines.append(f"- Target venue: {venue_display}")
        lines.append(f"- Paper ID: {paper_id}")
        lines.append(f"- Submission cutoff date: {cutoff_date}")
        if custom_guidelines:
            lines.append("- Use these user-provided venue guidelines directly (`criteria_source = \"user\"`):")
            lines.append("```markdown")
            lines.append(custom_guidelines)
            lines.append("```")
        if phase_status == "completed":
            lines.append("- Re-run confirmation: YES — overwrite existing onboarding artifacts (`00_review_guidelines.md` and scaffolded Q&A files).")

    elif step_id == "summary":
        if phase_status == "completed":
            lines.append("- Re-run confirmation: YES — warn once and overwrite `.brain/raw/01_structured_summary.md`.")

    elif step_id == "literature":
        target_rounds = max(1, min(3, int(params.get("literature_rounds") or 1)))
        if lit_round_ctx:
            round_num = lit_round_ctx["round_num"]
            target_rounds = lit_round_ctx["target_rounds"]
            is_final = round_num >= target_rounds
            lines.append("")
            lines.append(f"Literature round control: execute round {round_num} of target {target_rounds}.")
            if is_final:
                lines.append(
                    f"After writing round {round_num}'s artifact, STOP here as requested by the user: "
                    "consolidate all retained papers into `.brain/raw/02_retrieved_literature.md`, set "
                    "`phases.literature.status = \"completed\"`, record `skip_reason` if fewer than 3 rounds ran, "
                    "and set `resume_from = \"historian\"`."
                )
            else:
                lines.append(
                    f"After writing round {round_num}'s artifact and updating `rounds_completed`, stop cleanly "
                    "without running the next round yet (the orchestrator UI will invoke the next round)."
                )
        else:
            lines.append(
                f"Run the next pending literature round (user target: {target_rounds} round(s)). "
                "If this reaches the target round count, consolidate into `.brain/raw/02_retrieved_literature.md` "
                "and mark `phases.literature` completed."
            )

    elif step_id == "historian":
        if phase_status == "completed":
            lines.append("- Re-run confirmation: YES — warn once and overwrite `.brain/raw/03_domain_narrative.md`.")

    elif step_id == "baseline_scout":
        if phase_status == "completed":
            lines.append("- Re-run confirmation: YES — warn once and overwrite `.brain/raw/04_missing_baselines.md`.")

    elif step_id == "qa":
        qa_pairs = max(2, min(10, int(params.get("qa_pairs_per_criterion") or 2)))
        criterion_slug = (params.get("qa_criterion_slug") or "").strip()
        lines.append("")
        lines.append("User-selected Q&A parameters (apply directly without pausing to ask):")
        lines.append(f"- `qa_pairs_per_criterion`: {qa_pairs} (update `session.json.qa_pairs_per_criterion` to {qa_pairs}).")
        if criterion_slug:
            lines.append(f"- Single criterion filter: re-run ONLY criterion slug `{criterion_slug}` and leave other criteria intact.")
        if phase_status == "completed":
            lines.append("- Re-run confirmation: YES — overwrite existing Q&A file(s) for the selected criteria.")

    elif step_id == "review":
        if phase_status == "completed":
            lines.append("- Re-run confirmation: YES — warn once and overwrite `.brain/review/final_review.md`.")

    if extra_instructions:
        lines.append("")
        lines.append("Additional user instructions for this step:")
        lines.append(extra_instructions)

    lines.append("")
    lines.append("Complete ONLY this step (do not automatically proceed to later phases) and print the closing summary block.")
    return "\n".join(lines)


def build_codex_command(
    codex_bin: str,
    workspace_info: dict[str, Any],
    runtime: dict[str, Any],
    thread_id: str | None = None,
) -> list[str]:
    ws_path = workspace_info["path"]
    profile = (runtime.get("profile") or "").strip()
    model = (runtime.get("model") or "").strip()
    sandbox_policy = (runtime.get("sandbox_policy") or "workspace-write-auto").strip()

    mcp_overrides: list[str] = []
    if workspace_info.get("has_mcp") and workspace_info.get("mcp_python") and workspace_info.get("mcp_server"):
        mcp_overrides += [
            "-c",
            f"mcp_servers.osp.command={json.dumps(workspace_info['mcp_python'])}",
            "-c",
            f"mcp_servers.osp.args={json.dumps([workspace_info['mcp_server']])}",
        ]

    # Top-level --profile must come before `exec` so it works for both
    # `codex --profile <p> exec` and `codex --profile <p> exec resume`.
    prefix = [codex_bin]
    if profile:
        prefix += ["--profile", profile]

    if thread_id:
        cmd = [*prefix, "exec", "resume", "--json", "--skip-git-repo-check"]
        if model:
            cmd += ["-m", model]
        if sandbox_policy == "bypass":
            cmd.append("--dangerously-bypass-approvals-and-sandbox")
        elif sandbox_policy == "danger-full-access":
            cmd += ["-c", 'sandbox_mode="danger-full-access"']
        elif sandbox_policy == "read-only":
            cmd += ["-c", 'sandbox_mode="read-only"']
        else:
            cmd += ["-c", 'sandbox_mode="workspace-write"']
        cmd += mcp_overrides
        cmd += [thread_id, "-"]
        return cmd

    cmd = [*prefix, "exec", "--json", "--skip-git-repo-check", "-C", ws_path]
    if model:
        cmd += ["-m", model]
    if sandbox_policy == "bypass":
        cmd.append("--dangerously-bypass-approvals-and-sandbox")
    elif sandbox_policy == "danger-full-access":
        cmd += ["-s", "danger-full-access"]
    elif sandbox_policy == "read-only":
        cmd += ["-s", "read-only"]
    elif sandbox_policy == "workspace-write":
        cmd += ["-s", "workspace-write"]
    else:
        # --approve-for-me already sets the workspace-write sandbox and
        # conflicts with --sandbox / -s in Codex CLI.
        cmd.append("--approve-for-me")
    cmd += mcp_overrides
    cmd.append("-")
    return cmd


def parse_codex_jsonl_line(raw_line: str) -> dict[str, Any]:
    line = raw_line.strip()
    if not line:
        return {"kind": "empty"}
    try:
        payload = json.loads(line)
    except json.JSONDecodeError:
        return {"kind": "stdout_text", "text": line}

    if not isinstance(payload, dict):
        return {"kind": "raw", "raw": payload}

    ev_type = str(payload.get("type") or "")
    thread_id = payload.get("thread_id") or payload.get("session_id")

    if ev_type == "thread.started" or (thread_id and ev_type.endswith("started") and "item" not in payload):
        return {"kind": "thread_started", "thread_id": str(thread_id or ""), "raw": payload}

    if ev_type == "turn.started":
        return {"kind": "turn_started", "raw": payload}

    if ev_type == "turn.completed":
        return {"kind": "turn_completed", "usage": payload.get("usage") or {}, "raw": payload}

    if ev_type in ("turn.failed", "error"):
        err = payload.get("error")
        if isinstance(err, dict):
            msg = str(err.get("message") or err)
        else:
            msg = str(payload.get("message") or err or "Codex error")
        return {"kind": "error", "message": msg, "raw": payload}

    if ev_type.startswith("item.") and isinstance(payload.get("item"), dict):
        item = payload["item"]
        item_type = str(item.get("type") or "unknown")
        phase = ev_type.split(".", 1)[1]  # started | updated | completed
        item_id = str(item.get("id") or "")

        if item_type in ("agent_message", "assistant_message", "message"):
            text = item.get("text") or ""
            if not text and isinstance(item.get("content"), list):
                parts = [c.get("text", "") for c in item["content"] if isinstance(c, dict)]
                text = "\n".join(p for p in parts if p)
            return {
                "kind": "agent_message",
                "phase": phase,
                "item_id": item_id,
                "text": str(text),
                "raw": payload,
            }

        if item_type == "reasoning":
            text = item.get("text") or item.get("summary") or ""
            if isinstance(text, list):
                text = "\n".join(str(x) for x in text)
            return {
                "kind": "reasoning",
                "phase": phase,
                "item_id": item_id,
                "text": str(text),
                "raw": payload,
            }

        if item_type == "command_execution":
            return {
                "kind": "command_execution",
                "phase": phase,
                "item_id": item_id,
                "command": str(item.get("command") or ""),
                "status": str(item.get("status") or phase),
                "exit_code": item.get("exit_code"),
                "output": str(item.get("aggregated_output") or item.get("output") or "")[:4000],
                "raw": payload,
            }

        if item_type == "mcp_tool_call":
            server = str(item.get("server") or "")
            tool = str(item.get("tool") or item.get("name") or "")
            return {
                "kind": "mcp_tool_call",
                "phase": phase,
                "item_id": item_id,
                "server": server,
                "tool": tool,
                "arguments": item.get("arguments"),
                "status": str(item.get("status") or phase),
                "error": item.get("error"),
                "result": item.get("result"),
                "raw": payload,
            }

        if item_type == "file_change":
            return {
                "kind": "file_change",
                "phase": phase,
                "item_id": item_id,
                "changes": item.get("changes") or [],
                "status": str(item.get("status") or phase),
                "raw": payload,
            }

        if item_type == "web_search":
            return {
                "kind": "web_search",
                "phase": phase,
                "item_id": item_id,
                "query": str(item.get("query") or ""),
                "raw": payload,
            }

        return {
            "kind": "item_other",
            "phase": phase,
            "item_id": item_id,
            "item_type": item_type,
            "item": item,
            "raw": payload,
        }

    return {"kind": "raw", "event_type": ev_type, "raw": payload}


class CodexSessionManager:
    """Thread-safe controller for one background Codex session and step queue."""

    def __init__(
        self,
        emit: Callable[[str, dict[str, Any]], None],
        codex_bin: str | None = None,
        max_history: int = 300,
    ) -> None:
        self._emit = emit
        self._codex_bin_override = codex_bin
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._proc: subprocess.Popen[str] | None = None
        self._worker: threading.Thread | None = None

        self.status: str = "idle"  # idle | running | stopping
        self.workspace: str | None = None
        self.thread_id: str | None = None
        self.active_step: str | None = None
        self.active_label: str | None = None
        self.queue: list[dict[str, Any]] = []
        self.history: list[dict[str, Any]] = []
        self._max_history = max_history

    def _record_and_emit(self, event_name: str, data: dict[str, Any]) -> None:
        envelope = {"event": event_name, "ts": time.time(), "data": data}
        with self._lock:
            self.history.append(envelope)
            if len(self.history) > self._max_history:
                self.history = self.history[-self._max_history:]
        self._emit(event_name, data)

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "status": self.status,
                "workspace": self.workspace,
                "thread_id": self.thread_id,
                "active_step": self.active_step,
                "active_label": self.active_label,
                "queue": [
                    {"step_id": q["step_id"], "label": q["label"]}
                    for q in self.queue
                ],
            }

    def recent_history(self) -> list[dict[str, Any]]:
        with self._lock:
            return list(self.history)

    def reset_session(self) -> dict[str, Any]:
        with self._lock:
            if self.status != "idle":
                raise RuntimeError("Stop the active run before resetting the session")
            self.thread_id = None
            self.history.clear()
        snap = self.snapshot()
        self._emit("session_reset", snap)
        return snap

    def _resolve_codex_bin(self) -> str:
        binary = self._codex_bin_override or shutil.which("codex")
        if not binary:
            raise FileNotFoundError("Codex CLI (`codex`) not found on PATH")
        return binary

    def _expand_tasks(
        self,
        ws_info: dict[str, Any],
        step_ids: list[str],
        params: dict[str, Any],
        auto_advance: bool,
    ) -> list[dict[str, Any]]:
        valid_ids = [sid for sid in step_ids if sid in STEPS_BY_ID]
        if not valid_ids:
            raise ValueError("No valid steps selected")

        if not auto_advance:
            valid_ids = [valid_ids[0]]

        session = ws_info.get("session") or {}
        target_rounds = max(1, min(3, int(params.get("literature_rounds") or 1)))
        tasks: list[dict[str, Any]] = []

        for sid in valid_ids:
            step = STEPS_BY_ID[sid]
            if sid == "literature":
                lit_phase = (session.get("phases") or {}).get("literature") or {}
                done_rounds = int(lit_phase.get("rounds_completed") or 0)
                if done_rounds >= target_rounds:
                    # Single re-run / next-round pass
                    tasks.append({
                        "step_id": sid,
                        "label": f"{step['label']} (next/consolidate)",
                        "lit_round_ctx": None,
                    })
                else:
                    start_r = done_rounds + 1
                    end_r = target_rounds if auto_advance else start_r
                    for r in range(start_r, end_r + 1):
                        tasks.append({
                            "step_id": sid,
                            "label": f"{step['label']} — Round {r}/{target_rounds}",
                            "lit_round_ctx": {"round_num": r, "target_rounds": target_rounds},
                        })
            else:
                tasks.append({
                    "step_id": sid,
                    "label": step["label"],
                    "lit_round_ctx": None,
                })
        return tasks

    def start_steps(
        self,
        workspace_path: str,
        step_ids: list[str],
        params: dict[str, Any],
        runtime: dict[str, Any],
        auto_advance: bool = False,
        reuse_session: bool = True,
    ) -> dict[str, Any]:
        codex_bin = self._resolve_codex_bin()
        ws_info = inspect_workspace(workspace_path)
        if not ws_info["exists"]:
            raise FileNotFoundError(f"Workspace not found: {workspace_path}")
        if not ws_info["has_codex_skills"]:
            raise ValueError(
                "Workspace does not have OSP Codex skills installed (.agents/skills/0-osp-onboarding). "
                "Create or initialize a Codex workspace first."
            )

        tasks = self._expand_tasks(ws_info, step_ids, params, auto_advance)

        with self._lock:
            if self.status != "idle":
                raise RuntimeError("A Codex step is already running. Stop it or wait for it to finish.")
            if self.workspace and self.workspace != ws_info["path"]:
                self.thread_id = None
            self.workspace = ws_info["path"]
            self.status = "running"
            self.queue = list(tasks)
            self._stop_event.clear()

        self._worker = threading.Thread(
            target=self._run_queue,
            args=(codex_bin, ws_info["path"], params, runtime, reuse_session),
            daemon=True,
        )
        self._worker.start()
        return self.snapshot()

    def send_followup(
        self,
        workspace_path: str,
        message: str,
        runtime: dict[str, Any],
    ) -> dict[str, Any]:
        text = message.strip()
        if not text:
            raise ValueError("Message cannot be empty")
        codex_bin = self._resolve_codex_bin()
        ws_info = inspect_workspace(workspace_path)
        if not ws_info["exists"]:
            raise FileNotFoundError(f"Workspace not found: {workspace_path}")

        task = {
            "step_id": "followup",
            "label": "Follow-up message",
            "custom_prompt": text,
            "lit_round_ctx": None,
        }

        with self._lock:
            if self.status != "idle":
                raise RuntimeError("A Codex turn is already running. Stop it or wait for it to finish.")
            if self.workspace and self.workspace != ws_info["path"]:
                self.thread_id = None
            self.workspace = ws_info["path"]
            self.status = "running"
            self.queue = [task]
            self._stop_event.clear()

        self._worker = threading.Thread(
            target=self._run_queue,
            args=(codex_bin, ws_info["path"], {}, runtime, True),
            daemon=True,
        )
        self._worker.start()
        return self.snapshot()

    def stop(self) -> dict[str, Any]:
        with self._lock:
            if self.status == "idle":
                return self.snapshot()
            self.status = "stopping"
            self.queue.clear()
            self._stop_event.set()
            proc = self._proc

        self._record_and_emit("run_stopping", {"message": "Stopping background Codex process..."})
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                try:
                    proc.wait(timeout=4)
                except subprocess.TimeoutExpired:
                    proc.kill()
            except OSError:
                pass
        return self.snapshot()

    def _run_queue(
        self,
        codex_bin: str,
        ws_path: str,
        params: dict[str, Any],
        runtime: dict[str, Any],
        reuse_session: bool,
    ) -> None:
        try:
            while not self._stop_event.is_set():
                with self._lock:
                    if not self.queue:
                        break
                    task = self.queue.pop(0)
                    self.active_step = task["step_id"]
                    self.active_label = task["label"]
                    current_tid = self.thread_id if reuse_session else None
                    remaining = [{"step_id": q["step_id"], "label": q["label"]} for q in self.queue]

                ws_info = inspect_workspace(ws_path)
                if "custom_prompt" in task:
                    prompt = task["custom_prompt"]
                else:
                    prompt = build_step_prompt(
                        task["step_id"],
                        params,
                        session=ws_info.get("session"),
                        lit_round_ctx=task.get("lit_round_ctx"),
                    )

                cmd = build_codex_command(codex_bin, ws_info, runtime, thread_id=current_tid)
                started_at = time.time()
                self._record_and_emit(
                    "step_started",
                    {
                        "step_id": task["step_id"],
                        "label": task["label"],
                        "workspace": ws_path,
                        "resumed_thread_id": current_tid,
                        "prompt": prompt,
                        "command": cmd,
                        "remaining_queue": remaining,
                    },
                )

                rc = self._execute_single_turn(cmd, ws_path, prompt, task["step_id"])
                elapsed = round(time.time() - started_at, 2)
                updated_ws = inspect_workspace(ws_path)

                self._record_and_emit(
                    "step_finished",
                    {
                        "step_id": task["step_id"],
                        "label": task["label"],
                        "exit_code": rc,
                        "stopped": self._stop_event.is_set(),
                        "elapsed_seconds": elapsed,
                        "thread_id": self.thread_id,
                        "workspace_state": updated_ws,
                    },
                )

                if rc != 0 or self._stop_event.is_set():
                    with self._lock:
                        self.queue.clear()
                    break
        except Exception as exc:
            self._record_and_emit("codex_event", {"kind": "error", "message": str(exc)})
        finally:
            with self._lock:
                self._proc = None
                self.active_step = None
                self.active_label = None
                self.queue.clear()
                self.status = "idle"
            self._emit("runner_status", self.snapshot())

    def _execute_single_turn(
        self,
        cmd: list[str],
        ws_path: str,
        prompt: str,
        step_id: str,
    ) -> int:
        proc = subprocess.Popen(
            cmd,
            cwd=ws_path,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
            env=dict(os.environ),
        )
        with self._lock:
            self._proc = proc

        assert proc.stdin is not None
        assert proc.stdout is not None
        assert proc.stderr is not None

        def _write_stdin() -> None:
            try:
                proc.stdin.write(prompt)
                if not prompt.endswith("\n"):
                    proc.stdin.write("\n")
                proc.stdin.close()
            except OSError:
                pass

        def _drain_stderr() -> None:
            for line in proc.stderr:
                text = line.rstrip("\r\n")
                if text:
                    self._record_and_emit(
                        "codex_stderr",
                        {"step_id": step_id, "text": text},
                    )

        writer = threading.Thread(target=_write_stdin, daemon=True)
        stderr_reader = threading.Thread(target=_drain_stderr, daemon=True)
        writer.start()
        stderr_reader.start()

        try:
            for raw_line in proc.stdout:
                parsed = parse_codex_jsonl_line(raw_line)
                if parsed.get("kind") == "empty":
                    continue
                if parsed.get("kind") == "thread_started" and parsed.get("thread_id"):
                    with self._lock:
                        self.thread_id = parsed["thread_id"]
                parsed["step_id"] = step_id
                self._record_and_emit("codex_event", parsed)

            rc = proc.wait()
            writer.join(timeout=1)
            stderr_reader.join(timeout=2)
            return rc
        finally:
            for stream in (proc.stdin, proc.stdout, proc.stderr):
                if stream is not None:
                    try:
                        stream.close()
                    except OSError:
                        pass
