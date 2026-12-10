"""Unit and integration tests for the isolated demo-ui/ package."""
from __future__ import annotations

import json
import os
import stat
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

DEMO_DIR = Path(__file__).resolve().parent.parent
if str(DEMO_DIR) not in sys.path:
    sys.path.insert(0, str(DEMO_DIR))

from codex_runner import (  # noqa: E402
    CodexSessionManager,
    build_codex_command,
    build_step_prompt,
    parse_codex_jsonl_line,
)
from server import create_server  # noqa: E402
from workspace import (  # noqa: E402
    inspect_workspace,
    read_artifact,
    save_paper_upload,
    update_env_settings,
)


def _make_mock_workspace(base: Path) -> Path:
    ws = base / "ws"
    (ws / ".agents" / "skills" / "0-osp-onboarding").mkdir(parents=True)
    (ws / ".brain" / "input").mkdir(parents=True)
    (ws / ".brain" / "raw").mkdir(parents=True)
    (ws / ".brain" / "review").mkdir(parents=True)
    (ws / ".open-scholar-peer" / "mcp" / ".venv" / "bin").mkdir(parents=True)
    (ws / ".open-scholar-peer" / "mcp" / ".venv" / "bin" / "python").write_text("#!/bin/sh\n")
    (ws / ".open-scholar-peer" / "mcp" / "osp_mcp.py").write_text("# stub\n")

    session = {
        "protocol": "OpenScholarPeer",
        "version": "2.0",
        "venue": {"name": "ICLR", "year": "2026", "criteria_source": "web"},
        "paper": {"title": "Test Paper", "path": ".brain/input/paper.md", "id": "arXiv:2601.00001", "cutoff_date": "2026-01-15"},
        "qa_criteria": [{"slug": "novelty", "label": "Novelty", "definition": "Originality"}],
        "qa_pairs_per_criterion": 3,
        "phases": {
            "onboarding": {"status": "completed", "notes": "Venue: ICLR"},
            "summary": {"status": "pending", "notes": ""},
            "literature": {"status": "pending", "notes": "", "rounds_completed": 0},
            "historian": {"status": "pending", "notes": ""},
            "baseline_scout": {"status": "pending", "notes": ""},
            "qa": {"status": "pending", "notes": ""},
            "review": {"status": "pending", "notes": ""},
        },
    }
    (ws / ".brain" / "session.json").write_text(json.dumps(session, indent=2), encoding="utf-8")
    (ws / ".brain" / "input" / "paper.md").write_text("# Test Paper\n\nBody text.\n", encoding="utf-8")
    (ws / ".brain" / "raw" / "00_review_guidelines.md").write_text("# Guidelines\n\n## Output\nICLR rubric.\n", encoding="utf-8")
    (ws / ".env").write_text(
        "# comment\nSEMANTIC_SCHOLAR_API_KEY=secret-test-key\nOSP_SOURCES=arxiv,openalex\n",
        encoding="utf-8",
    )
    return ws


def _make_fake_codex(base: Path, sleep_seconds: float = 0.0) -> Path:
    """Create an executable mock `codex` script emitting realistic JSONL events."""
    script = base / "fake_codex.py"
    script.write_text(
        f"""#!/usr/bin/env python3
import json, sys, time
args = sys.argv[1:]
prompt = sys.stdin.read()
if args and args[0] == "--version":
    print("codex-cli 0.0.0-mock")
    sys.exit(0)

is_resume = "exec" in args and "resume" in args
tid = "thread-mock-12345"
if is_resume:
    # thread_id is penultimate arg before '-'
    for tok in args:
        if tok.startswith("thread-"):
            tid = tok
            break

if {sleep_seconds} > 0:
    print(json.dumps({{"type": "thread.started", "thread_id": tid}}), flush=True)
    time.sleep({sleep_seconds})
    sys.exit(0)

print(json.dumps({{"type": "thread.started", "thread_id": tid}}), flush=True)
print(json.dumps({{"type": "turn.started"}}), flush=True)
print(json.dumps({{
    "type": "item.completed",
    "item": {{
        "id": "cmd_1",
        "type": "command_execution",
        "command": "echo ok",
        "status": "completed",
        "exit_code": 0,
        "aggregated_output": "ok\\n"
    }}
}}), flush=True)
print(json.dumps({{
    "type": "item.completed",
    "item": {{
        "id": "msg_1",
        "type": "agent_message",
        "text": f"Mock Codex ({{'resume' if is_resume else 'exec'}}): received {{len(prompt)}} chars."
    }}
}}), flush=True)
print(json.dumps({{
    "type": "turn.completed",
    "usage": {{"input_tokens": 100, "output_tokens": 25}}
}}), flush=True)
""",
        encoding="utf-8",
    )
    script.chmod(script.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return script


class WorkspaceTests(unittest.TestCase):
    def test_inspect_and_env_redacts_secrets(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = _make_mock_workspace(Path(tmp))
            info = inspect_workspace(ws)
            self.assertTrue(info["ready"])
            self.assertTrue(info["has_mcp"])
            self.assertEqual(info["env"]["sources"], ["arxiv", "openalex"])
            self.assertTrue(info["env"]["keys_present"]["SEMANTIC_SCHOLAR_API_KEY"])
            self.assertNotIn("secret-test-key", json.dumps(info))

            updated = update_env_settings(ws, sources=["arxiv", "zenodo"], call_timeout=45)
            self.assertEqual(updated["sources"], ["arxiv", "zenodo"])
            self.assertEqual(updated["call_timeout"], 45)
            raw_env = (ws / ".env").read_text(encoding="utf-8")
            self.assertIn("SEMANTIC_SCHOLAR_API_KEY=secret-test-key", raw_env)
            self.assertIn("OSP_SOURCES=arxiv,zenodo", raw_env)
            self.assertIn("OSP_CALL_TIMEOUT=45", raw_env)

    def test_read_artifact_blocks_traversal(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = _make_mock_workspace(Path(tmp))
            ok = read_artifact(ws, "raw/00_review_guidelines.md")
            self.assertTrue(ok["is_text"])
            self.assertIn("ICLR rubric", ok["content"])

            with self.assertRaises(PermissionError):
                read_artifact(ws, "../.env")

    def test_paper_upload_sanitizes_filename(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = _make_mock_workspace(Path(tmp))
            res = save_paper_upload(ws, "../../weird name (v2).pdf", b"%PDF-1.4 mock")
            self.assertEqual(res["rel_path"], ".brain/input/weird_name_v2_.pdf")
            self.assertTrue((ws / ".brain" / "input" / "weird_name_v2_.pdf").is_file())


class CodexRunnerTests(unittest.TestCase):
    def test_prompt_builders(self) -> None:
        p0 = build_step_prompt(
            "onboarding",
            {
                "paper_path": ".brain/input/paper.pdf",
                "venue_name": "NeurIPS",
                "venue_year": "2026",
                "paper_id": "arXiv:2601.12345",
                "cutoff_date": "2026-05-01",
                "custom_guidelines": "Rubric text",
            },
            session={"phases": {"onboarding": {"status": "completed"}}},
        )
        self.assertIn("$0-osp-onboarding", p0)
        self.assertIn("NeurIPS 2026", p0)
        self.assertIn("Rubric text", p0)
        self.assertIn("Re-run confirmation: YES", p0)

        p2 = build_step_prompt(
            "literature",
            {"literature_rounds": 2},
            lit_round_ctx={"round_num": 2, "target_rounds": 2},
        )
        self.assertIn("round 2 of target 2", p2)
        self.assertIn("02_retrieved_literature.md", p2)

        p5 = build_step_prompt(
            "qa",
            {"qa_pairs_per_criterion": 6, "qa_criterion_slug": "novelty"},
        )
        self.assertIn("qa_pairs_per_criterion`: 6", p5)
        self.assertIn("novelty", p5)

    def test_command_assembly_exec_vs_resume(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = _make_mock_workspace(Path(tmp))
            info = inspect_workspace(ws)

            cmd_new = build_codex_command(
                "/usr/bin/codex",
                info,
                {"profile": "deepseek", "model": "o3", "sandbox_policy": "workspace-write-auto"},
                thread_id=None,
            )
            self.assertEqual(cmd_new[:4], ["/usr/bin/codex", "--profile", "deepseek", "exec"])
            self.assertNotIn("resume", cmd_new)
            self.assertIn("-C", cmd_new)
            self.assertIn("--approve-for-me", cmd_new)
            self.assertNotIn("-s", cmd_new)
            self.assertNotIn("--sandbox", cmd_new)
            self.assertIn("-m", cmd_new)
            self.assertTrue(any("mcp_servers.osp.command=" in c for c in cmd_new))

            cmd_resume = build_codex_command(
                "/usr/bin/codex",
                info,
                {"profile": "deepseek", "model": "o3", "sandbox_policy": "danger-full-access"},
                thread_id="thread-abc",
            )
            self.assertEqual(cmd_resume[:5], ["/usr/bin/codex", "--profile", "deepseek", "exec", "resume"])
            self.assertNotIn("-C", cmd_resume)
            self.assertIn("thread-abc", cmd_resume)
            self.assertEqual(cmd_resume[-1], "-")

            cmd_no_profile = build_codex_command(
                "/usr/bin/codex",
                info,
                {"profile": "", "sandbox_policy": "workspace-write-auto"},
                thread_id=None,
            )
            self.assertEqual(cmd_no_profile[:2], ["/usr/bin/codex", "exec"])
            self.assertNotIn("--profile", cmd_no_profile)

    def test_jsonl_parser(self) -> None:
        ev = parse_codex_jsonl_line(json.dumps({"type": "thread.started", "thread_id": "t-1"}))
        self.assertEqual(ev["kind"], "thread_started")
        self.assertEqual(ev["thread_id"], "t-1")

        msg = parse_codex_jsonl_line(
            json.dumps({"type": "item.completed", "item": {"id": "m1", "type": "agent_message", "text": "hello"}})
        )
        self.assertEqual(msg["kind"], "agent_message")
        self.assertEqual(msg["text"], "hello")

    def test_session_manager_exec_resume_and_auto_advance(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ws = _make_mock_workspace(base)
            fake_codex = _make_fake_codex(base)
            events: list[tuple[str, dict]] = []
            done_evt = threading.Event()

            def emit(name: str, data: dict) -> None:
                events.append((name, data))
                if name == "runner_status" and data.get("status") == "idle":
                    done_evt.set()

            mgr = CodexSessionManager(emit=emit, codex_bin=str(fake_codex))
            mgr.start_steps(
                workspace_path=str(ws),
                step_ids=["summary", "historian"],
                params={},
                runtime={"sandbox_policy": "workspace-write-auto"},
                auto_advance=True,
                reuse_session=True,
            )
            self.assertTrue(done_evt.wait(timeout=5))
            self.assertEqual(mgr.thread_id, "thread-mock-12345")

            started = [d for n, d in events if n == "step_started"]
            self.assertEqual([s["step_id"] for s in started], ["summary", "historian"])
            self.assertIsNone(started[0]["resumed_thread_id"])
            self.assertEqual(started[1]["resumed_thread_id"], "thread-mock-12345")

            # Follow-up message resumes same thread
            done_evt.clear()
            mgr.send_followup(str(ws), "Explain claim 2", runtime={})
            self.assertTrue(done_evt.wait(timeout=5))
            msgs = [
                d["text"]
                for n, d in events
                if n == "codex_event" and d.get("kind") == "agent_message"
            ]
            self.assertTrue(any("Mock Codex (resume)" in m for m in msgs))

    def test_session_manager_stop_cancels_running_process(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ws = _make_mock_workspace(base)
            slow_codex = _make_fake_codex(base, sleep_seconds=10.0)
            started_evt = threading.Event()
            idle_evt = threading.Event()

            def emit(name: str, data: dict) -> None:
                if name == "codex_event" and data.get("kind") == "thread_started":
                    started_evt.set()
                if name == "runner_status" and data.get("status") == "idle":
                    idle_evt.set()

            mgr = CodexSessionManager(emit=emit, codex_bin=str(slow_codex))
            mgr.start_steps(str(ws), ["summary"], {}, {}, auto_advance=False)
            self.assertTrue(started_evt.wait(timeout=3))
            mgr.stop()
            self.assertTrue(idle_evt.wait(timeout=5))
            self.assertEqual(mgr.status, "idle")


class ServerIntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        base = Path(self._tmp.name)
        self.ws = _make_mock_workspace(base)
        self.fake_codex = _make_fake_codex(base)
        self.server = create_server(
            host="127.0.0.1",
            port=0,
            default_workspace=str(self.ws),
            codex_bin=str(self.fake_codex),
        )
        self.port = self.server.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        self._thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self._thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self._tmp.cleanup()

    def _get_json(self, path: str) -> dict:
        with urllib.request.urlopen(f"{self.base_url}{path}", timeout=5) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def _post_json(self, path: str, payload: dict) -> tuple[int, dict]:
        req = urllib.request.Request(
            f"{self.base_url}{path}",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))

    def test_http_endpoints_and_step_run(self) -> None:
        # Static HTML
        with urllib.request.urlopen(f"{self.base_url}/", timeout=5) as resp:
            html = resp.read().decode("utf-8")
            self.assertIn("Open ScholarPeer", html)

        # Health
        health = self._get_json("/api/health")
        self.assertTrue(health["ok"])
        self.assertTrue(health["codex"]["available"])
        self.assertEqual(len(health["steps"]), 7)

        # Workspace state & artifact
        qs = urllib.parse.urlencode({"workspace": str(self.ws)})
        state = self._get_json(f"/api/workspace/state?{qs}")
        self.assertTrue(state["workspace"]["ready"])

        art_qs = urllib.parse.urlencode({"workspace": str(self.ws), "file": "raw/00_review_guidelines.md"})
        art = self._get_json(f"/api/workspace/artifact?{art_qs}")
        self.assertIn("ICLR rubric", art["content"])

        # Upload raw file
        up_qs = urllib.parse.urlencode({"workspace": str(self.ws), "filename": "draft.md"})
        up_req = urllib.request.Request(
            f"{self.base_url}/api/workspace/upload?{up_qs}",
            data=b"# Uploaded Draft\n",
            headers={"Content-Type": "application/octet-stream"},
            method="POST",
        )
        with urllib.request.urlopen(up_req, timeout=5) as resp:
            self.assertEqual(resp.status, 201)
            up_res = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(up_res["uploaded"]["rel_path"], ".brain/input/draft.md")

        # Run a step via mocked codex
        status, run_res = self._post_json(
            "/api/run/steps",
            {
                "workspace": str(self.ws),
                "steps": ["summary"],
                "params": {},
                "runtime": {"sandbox_policy": "workspace-write-auto"},
            },
        )
        self.assertEqual(status, 202)

        # Poll until runner finishes
        deadline = time.time() + 5.0
        while time.time() < deadline:
            cur = self._get_json(f"/api/workspace/state?{qs}")
            if cur["runner"]["status"] == "idle" and cur["runner"]["thread_id"]:
                break
            time.sleep(0.05)

        final_state = self._get_json(f"/api/workspace/state?{qs}")
        self.assertEqual(final_state["runner"]["status"], "idle")
        self.assertEqual(final_state["runner"]["thread_id"], "thread-mock-12345")


if __name__ == "__main__":
    unittest.main()
