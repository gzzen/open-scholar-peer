#!/usr/bin/env python3
"""Minimal zero-dependency HTTP + SSE server for the Open ScholarPeer demo UI.

Usage:
    python3 demo-ui/server.py
    python3 demo-ui/server.py --port 8765 --workspace ./.dev
"""
from __future__ import annotations

import argparse
import json
import mimetypes
import queue
import sys
import threading
import time
import uuid
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

DEMO_DIR = Path(__file__).resolve().parent
STATIC_DIR = DEMO_DIR / "static"
if str(DEMO_DIR) not in sys.path:
    sys.path.insert(0, str(DEMO_DIR))

from codex_runner import (  # noqa: E402
    OSP_STEPS,
    CodexSessionManager,
    detect_codex_cli,
    discover_codex_profiles,
)
from workspace import (  # noqa: E402
    DEFAULT_WORKSPACES_DIR,
    KNOWN_SOURCES,
    REPO_ROOT,
    create_workspace_stream,
    discover_workspaces,
    inspect_workspace,
    read_artifact,
    sanitize_workspace_name,
    save_paper_upload,
    update_env_settings,
)

MAX_UPLOAD_BYTES = 50 * 1024 * 1024


class SSEHub:
    """Thread-safe Server-Sent Events fan-out hub."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._subscribers: set[queue.Queue[str]] = set()

    def subscribe(self) -> queue.Queue[str]:
        q: queue.Queue[str] = queue.Queue(maxsize=256)
        with self._lock:
            self._subscribers.add(q)
        return q

    def unsubscribe(self, q: queue.Queue[str]) -> None:
        with self._lock:
            self._subscribers.discard(q)

    def publish(self, event_name: str, data: dict[str, Any]) -> None:
        payload = json.dumps(data, ensure_ascii=False, default=str)
        frame = f"event: {event_name}\ndata: {payload}\n\n"
        with self._lock:
            subs = list(self._subscribers)
        for q in subs:
            try:
                q.put_nowait(frame)
            except queue.Full:
                try:
                    q.get_nowait()
                    q.put_nowait(frame)
                except queue.Empty:
                    pass


class DemoAppContext:
    """Shared state attached to the ThreadingHTTPServer instance."""

    def __init__(
        self,
        repo_root: Path = REPO_ROOT,
        default_workspace: str | None = None,
        codex_bin: str | None = None,
        default_profile: str = "deepseek",
    ) -> None:
        self.repo_root = repo_root
        self.default_workspace = default_workspace
        self.codex_bin = codex_bin
        self.default_profile = default_profile
        self.hub = SSEHub()
        self.runner = CodexSessionManager(emit=self.hub.publish, codex_bin=codex_bin)
        self._install_lock = threading.Lock()
        self.install_in_progress = False

    def resolve_default_workspace(self) -> str | None:
        if self.default_workspace:
            return str(Path(self.default_workspace).expanduser().resolve())
        discovered = discover_workspaces(self.repo_root)
        if discovered:
            return discovered[0]["path"]
        return None

    def start_workspace_install(self, name: str | None, custom_path: str | None) -> dict[str, Any]:
        with self._install_lock:
            if self.install_in_progress:
                raise RuntimeError("A workspace installation is already in progress")
            if custom_path and custom_path.strip():
                target = Path(custom_path.strip()).expanduser().resolve()
            else:
                slug = sanitize_workspace_name(name or f"demo-{time.strftime('%Y%m%d-%H%M%S')}")
                target = (DEFAULT_WORKSPACES_DIR / slug).resolve()
            self.install_in_progress = True

        job_id = uuid.uuid4().hex[:10]

        def _worker() -> None:
            try:
                self.hub.publish(
                    "install_started",
                    {"job_id": job_id, "path": str(target)},
                )
                rc, ws_path = create_workspace_stream(
                    self.repo_root,
                    target,
                    on_log=lambda line: self.hub.publish(
                        "install_log", {"job_id": job_id, "line": line}
                    ),
                )
                self.hub.publish(
                    "install_done",
                    {
                        "job_id": job_id,
                        "exit_code": rc,
                        "path": str(ws_path),
                        "workspace": inspect_workspace(ws_path),
                    },
                )
            except Exception as exc:
                self.hub.publish(
                    "install_done",
                    {
                        "job_id": job_id,
                        "exit_code": 1,
                        "path": str(target),
                        "error": str(exc),
                    },
                )
            finally:
                with self._install_lock:
                    self.install_in_progress = False

        threading.Thread(target=_worker, daemon=True).start()
        return {"job_id": job_id, "path": str(target)}


class DemoHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, server_address: tuple[str, int], ctx: DemoAppContext) -> None:
        self.ctx = ctx
        super().__init__(server_address, DemoRequestHandler)


class DemoRequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:
        # Suppress noisy static polling logs; errors still go through log_error.
        return

    @property
    def ctx(self) -> DemoAppContext:
        return self.server.ctx  # type: ignore[attr-defined]

    def _send_json(self, payload: Any, status: int = HTTPStatus.OK) -> None:
        body = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_error_json(self, message: str, status: int = HTTPStatus.BAD_REQUEST) -> None:
        self._send_json({"error": message}, status=status)

    def _read_json_body(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length") or "0")
        if length <= 0:
            return {}
        if length > 5 * 1024 * 1024:
            raise ValueError("JSON request body too large")
        raw = self.rfile.read(length)
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("Expected JSON object")
        return data

    def _serve_static(self, req_path: str) -> None:
        rel = "index.html" if req_path in ("/", "") else req_path.lstrip("/")
        target = (STATIC_DIR / rel).resolve()
        if not target.is_relative_to(STATIC_DIR.resolve()) or not target.is_file():
            self._send_error_json("Not found", HTTPStatus.NOT_FOUND)
            return
        mime, _ = mimetypes.guess_type(str(target))
        content = target.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", f"{mime or 'application/octet-stream'}; charset=utf-8")
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(content)

    def _handle_sse(self) -> None:
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()

        sub_q = self.ctx.hub.subscribe()
        try:
            hello = {
                "runner": self.ctx.runner.snapshot(),
                "history": self.ctx.runner.recent_history(),
            }
            init_frame = f"event: hello\ndata: {json.dumps(hello, ensure_ascii=False, default=str)}\n\n"
            self.wfile.write(init_frame.encode("utf-8"))
            self.wfile.flush()

            while True:
                try:
                    frame = sub_q.get(timeout=15.0)
                    self.wfile.write(frame.encode("utf-8"))
                    self.wfile.flush()
                except queue.Empty:
                    self.wfile.write(b": keepalive\n\n")
                    self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            self.ctx.hub.unsubscribe(sub_q)

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)

        if path == "/api/events":
            self._handle_sse()
            return

        if path == "/api/health":
            self._send_json({
                "ok": True,
                "codex": detect_codex_cli(self.ctx.codex_bin),
                "codex_profiles": discover_codex_profiles(),
                "default_profile": self.ctx.default_profile,
                "repo_root": str(self.ctx.repo_root),
                "default_workspace": self.ctx.resolve_default_workspace(),
                "default_new_workspace_root": str(DEFAULT_WORKSPACES_DIR),
                "steps": OSP_STEPS,
                "known_sources": KNOWN_SOURCES,
                "runner": self.ctx.runner.snapshot(),
            })
            return

        if path == "/api/workspaces":
            self._send_json({
                "workspaces": discover_workspaces(self.ctx.repo_root),
                "default_new_workspace_root": str(DEFAULT_WORKSPACES_DIR),
            })
            return

        if path == "/api/workspace/state":
            ws = (qs.get("workspace") or [None])[0] or self.ctx.resolve_default_workspace()
            if not ws:
                self._send_error_json("No workspace specified", HTTPStatus.BAD_REQUEST)
                return
            self._send_json({
                "workspace": inspect_workspace(ws),
                "runner": self.ctx.runner.snapshot(),
            })
            return

        if path == "/api/workspace/artifact":
            ws = (qs.get("workspace") or [None])[0]
            rel_file = (qs.get("file") or [None])[0]
            if not ws or not rel_file:
                self._send_error_json("Missing workspace or file parameter", HTTPStatus.BAD_REQUEST)
                return
            try:
                artifact = read_artifact(ws, rel_file)
                self._send_json(artifact)
            except PermissionError as exc:
                self._send_error_json(str(exc), HTTPStatus.FORBIDDEN)
            except FileNotFoundError as exc:
                self._send_error_json(str(exc), HTTPStatus.NOT_FOUND)
            except Exception as exc:
                self._send_error_json(str(exc), HTTPStatus.INTERNAL_SERVER_ERROR)
            return

        if path.startswith("/api/"):
            self._send_error_json("Unknown API endpoint", HTTPStatus.NOT_FOUND)
            return

        self._serve_static(path)

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)

        if path == "/api/workspace/upload":
            ws = (qs.get("workspace") or [None])[0]
            filename = (qs.get("filename") or [None])[0]
            if not ws or not filename:
                self._send_error_json("Missing workspace or filename query parameter", HTTPStatus.BAD_REQUEST)
                return
            try:
                length = int(self.headers.get("Content-Length") or "0")
                if length <= 0:
                    raise ValueError("Empty upload body")
                if length > MAX_UPLOAD_BYTES:
                    raise ValueError(f"File exceeds {MAX_UPLOAD_BYTES // (1024 * 1024)} MB limit")
                data = self.rfile.read(length)
                saved = save_paper_upload(ws, filename, data)
                self._send_json({
                    "uploaded": saved,
                    "workspace": inspect_workspace(ws),
                }, status=HTTPStatus.CREATED)
            except FileNotFoundError as exc:
                self._send_error_json(str(exc), HTTPStatus.NOT_FOUND)
            except (ValueError, PermissionError) as exc:
                self._send_error_json(str(exc), HTTPStatus.BAD_REQUEST)
            except Exception as exc:
                self._send_error_json(str(exc), HTTPStatus.INTERNAL_SERVER_ERROR)
            return

        try:
            body = self._read_json_body()
        except Exception as exc:
            self._send_error_json(f"Invalid JSON body: {exc}", HTTPStatus.BAD_REQUEST)
            return

        if path == "/api/workspaces/create":
            try:
                info = self.ctx.start_workspace_install(
                    name=body.get("name"),
                    custom_path=body.get("path"),
                )
                self._send_json(info, status=HTTPStatus.ACCEPTED)
            except RuntimeError as exc:
                self._send_error_json(str(exc), HTTPStatus.CONFLICT)
            except ValueError as exc:
                self._send_error_json(str(exc), HTTPStatus.BAD_REQUEST)
            except Exception as exc:
                self._send_error_json(str(exc), HTTPStatus.INTERNAL_SERVER_ERROR)
            return

        if path == "/api/workspace/env":
            ws = body.get("workspace")
            if not ws:
                self._send_error_json("Missing workspace", HTTPStatus.BAD_REQUEST)
                return
            try:
                env_state = update_env_settings(
                    ws,
                    sources=body.get("sources"),
                    call_timeout=body.get("call_timeout"),
                )
                self._send_json({"env": env_state})
            except FileNotFoundError as exc:
                self._send_error_json(str(exc), HTTPStatus.NOT_FOUND)
            except ValueError as exc:
                self._send_error_json(str(exc), HTTPStatus.BAD_REQUEST)
            return

        if path == "/api/run/steps":
            ws = body.get("workspace")
            steps = body.get("steps") or []
            params = body.get("params") or {}
            runtime = dict(body.get("runtime") or {})
            if "profile" not in runtime:
                runtime["profile"] = self.ctx.default_profile
            auto_advance = bool(body.get("auto_advance", False))
            reuse_session = bool(body.get("reuse_session", True))
            if not ws:
                self._send_error_json("Missing workspace", HTTPStatus.BAD_REQUEST)
                return
            try:
                snap = self.ctx.runner.start_steps(
                    workspace_path=ws,
                    step_ids=list(steps),
                    params=params,
                    runtime=runtime,
                    auto_advance=auto_advance,
                    reuse_session=reuse_session,
                )
                self._send_json({"runner": snap}, status=HTTPStatus.ACCEPTED)
            except RuntimeError as exc:
                self._send_error_json(str(exc), HTTPStatus.CONFLICT)
            except FileNotFoundError as exc:
                self._send_error_json(str(exc), HTTPStatus.NOT_FOUND)
            except ValueError as exc:
                self._send_error_json(str(exc), HTTPStatus.BAD_REQUEST)
            return

        if path == "/api/run/followup":
            ws = body.get("workspace")
            message = body.get("message") or ""
            runtime = dict(body.get("runtime") or {})
            if "profile" not in runtime:
                runtime["profile"] = self.ctx.default_profile
            if not ws:
                self._send_error_json("Missing workspace", HTTPStatus.BAD_REQUEST)
                return
            try:
                snap = self.ctx.runner.send_followup(
                    workspace_path=ws,
                    message=str(message),
                    runtime=runtime,
                )
                self._send_json({"runner": snap}, status=HTTPStatus.ACCEPTED)
            except RuntimeError as exc:
                self._send_error_json(str(exc), HTTPStatus.CONFLICT)
            except FileNotFoundError as exc:
                self._send_error_json(str(exc), HTTPStatus.NOT_FOUND)
            except ValueError as exc:
                self._send_error_json(str(exc), HTTPStatus.BAD_REQUEST)
            return

        if path == "/api/run/stop":
            snap = self.ctx.runner.stop()
            self._send_json({"runner": snap})
            return

        if path == "/api/session/reset":
            try:
                snap = self.ctx.runner.reset_session()
                self._send_json({"runner": snap})
            except RuntimeError as exc:
                self._send_error_json(str(exc), HTTPStatus.CONFLICT)
            return

        self._send_error_json("Unknown API endpoint", HTTPStatus.NOT_FOUND)


def create_server(
    host: str = "127.0.0.1",
    port: int = 8765,
    repo_root: Path = REPO_ROOT,
    default_workspace: str | None = None,
    codex_bin: str | None = None,
    default_profile: str = "deepseek",
) -> DemoHTTPServer:
    ctx = DemoAppContext(
        repo_root=repo_root,
        default_workspace=default_workspace,
        codex_bin=codex_bin,
        default_profile=default_profile,
    )
    return DemoHTTPServer((host, port), ctx)


def main() -> None:
    parser = argparse.ArgumentParser(description="Open ScholarPeer — Minimal Demo Frontend")
    parser.add_argument("--host", default="127.0.0.1", help="Bind address (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8765, help="Port number (default: 8765)")
    parser.add_argument("--workspace", default=None, help="Initial OSP workspace directory path")
    parser.add_argument("--profile", default="deepseek", help="Default Codex profile name (default: deepseek; pass '' for base config)")
    args = parser.parse_args()

    server = create_server(
        host=args.host,
        port=args.port,
        default_workspace=args.workspace,
        default_profile=args.profile,
    )
    bound_host, bound_port = server.server_address[:2]
    codex_info = detect_codex_cli()
    print(f"\n  Open ScholarPeer — Demo Console")
    print(f"  URL:       http://{bound_host}:{bound_port}")
    print(f"  Codex CLI: {codex_info.get('version') if codex_info.get('available') else 'NOT FOUND'}")
    print(f"  Profile:   {args.profile or '(base config)'}")
    default_ws = server.ctx.resolve_default_workspace()
    if default_ws:
        print(f"  Workspace: {default_ws}")
    print("  Press Ctrl+C to stop.\n", flush=True)

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down demo server...", flush=True)
    finally:
        server.ctx.runner.stop()
        server.server_close()


if __name__ == "__main__":
    main()
