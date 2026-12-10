"""Workspace management for the Open ScholarPeer demo frontend.

Operates on any OSP-installed directory (reading `.brain/`, `.env`, and
`.agents/`) or creates a fresh Codex workspace by invoking the repository's
existing `scripts/install_codex.sh` without modifying OSP core files.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Callable

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_WORKSPACES_DIR = Path(tempfile.gettempdir()) / "osp-demo-workspaces"

KNOWN_SOURCES = [
    "arxiv",
    "semantic_scholar",
    "google_scholar",
    "europepmc",
    "zenodo",
    "openalex",
]

PAPER_EXTENSIONS = {".pdf", ".md", ".tex", ".docx", ".txt"}
TEXT_EXTENSIONS = {".md", ".txt", ".json", ".tex", ".csv", ".tsv", ".log", ".yaml", ".yml"}
IGNORED_ROOT_FILES = {
    "readme.md",
    "agents.md",
    "claude.md",
    "license",
    "license.md",
    "contributing.md",
    "code_of_conduct.md",
}

ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
SAFE_NAME_RE = re.compile(r"[^A-Za-z0-9._-]+")
MAX_ARTIFACT_BYTES = 2 * 1024 * 1024


def strip_ansi(text: str) -> str:
    return ANSI_RE.sub("", text)


def sanitize_filename(filename: str) -> str:
    base = Path(filename).name.strip()
    cleaned = SAFE_NAME_RE.sub("_", base).strip("._")
    if not cleaned:
        raise ValueError("Invalid filename")
    return cleaned


def sanitize_workspace_name(name: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", name.strip()).strip("-.")
    if not cleaned:
        raise ValueError("Workspace name cannot be empty")
    return cleaned


def _read_session_json(ws: Path) -> tuple[dict[str, Any] | None, str | None]:
    session_file = ws / ".brain" / "session.json"
    if not session_file.is_file():
        return None, None
    try:
        data = json.loads(session_file.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return None, "session.json is not a JSON object"
        return data, None
    except Exception as exc:
        return None, f"Failed to parse session.json: {exc}"


def _parse_env_file(ws: Path) -> dict[str, Any]:
    env_file = ws / ".env"
    result: dict[str, Any] = {
        "exists": env_file.is_file(),
        "sources": list(KNOWN_SOURCES),
        "sources_explicit": False,
        "call_timeout": 90,
        "keys_present": {
            "SEMANTIC_SCHOLAR_API_KEY": False,
            "OPENALEX_API_KEY": False,
            "ZENODO_API_TOKEN": False,
        },
    }
    if not env_file.is_file():
        return result

    try:
        for raw_line in env_file.read_text(encoding="utf-8", errors="replace").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            key = key.strip()
            val = val.strip().strip('"').strip("'")
            if key == "OSP_SOURCES" and val:
                picked = [s.strip() for s in val.split(",") if s.strip() in KNOWN_SOURCES]
                if picked:
                    result["sources"] = picked
                    result["sources_explicit"] = True
            elif key == "OSP_CALL_TIMEOUT" and val:
                try:
                    result["call_timeout"] = int(float(val))
                except ValueError:
                    pass
            elif key in result["keys_present"] and val:
                result["keys_present"][key] = True
    except OSError:
        pass
    return result


def update_env_settings(
    workspace_path: str | Path,
    sources: list[str] | None = None,
    call_timeout: int | None = None,
) -> dict[str, Any]:
    ws = Path(workspace_path).expanduser().resolve()
    if not ws.is_dir():
        raise FileNotFoundError(f"Workspace directory not found: {ws}")

    env_file = ws / ".env"
    lines = env_file.read_text(encoding="utf-8", errors="replace").splitlines() if env_file.is_file() else []

    updates: dict[str, str] = {}
    if sources is not None:
        valid_sources = [s for s in sources if s in KNOWN_SOURCES]
        if not valid_sources:
            raise ValueError("Select at least one search source")
        updates["OSP_SOURCES"] = ",".join(valid_sources)

    if call_timeout is not None:
        if not (5 <= int(call_timeout) <= 600):
            raise ValueError("OSP_CALL_TIMEOUT must be between 5 and 600 seconds")
        updates["OSP_CALL_TIMEOUT"] = str(int(call_timeout))

    if updates:
        seen: set[str] = set()
        new_lines: list[str] = []
        for line in lines:
            stripped = line.strip()
            replaced = False
            for k, v in updates.items():
                if stripped.startswith(f"{k}="):
                    new_lines.append(f"{k}={v}")
                    seen.add(k)
                    replaced = True
                    break
            if not replaced:
                new_lines.append(line)
        for k, v in updates.items():
            if k not in seen:
                new_lines.append(f"{k}={v}")

        env_file.write_text("\n".join(new_lines) + "\n", encoding="utf-8")
        try:
            os.chmod(env_file, 0o600)
        except OSError:
            pass

    return _parse_env_file(ws)


def _list_inputs(ws: Path) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    seen_rel: set[str] = set()

    brain_input = ws / ".brain" / "input"
    if brain_input.is_dir():
        for entry in sorted(brain_input.iterdir(), key=lambda p: p.name.lower()):
            if entry.is_file() and not entry.name.startswith("."):
                rel = f".brain/input/{entry.name}"
                stat = entry.stat()
                items.append({
                    "name": entry.name,
                    "rel_path": rel,
                    "location": "brain_input",
                    "size": stat.st_size,
                    "mtime": stat.st_mtime,
                })
                seen_rel.add(rel)

    for entry in sorted(ws.iterdir(), key=lambda p: p.name.lower()):
        if not entry.is_file() or entry.name.startswith("."):
            continue
        if entry.name.lower() in IGNORED_ROOT_FILES:
            continue
        if entry.suffix.lower() in PAPER_EXTENSIONS:
            rel = entry.name
            if rel not in seen_rel:
                stat = entry.stat()
                items.append({
                    "name": entry.name,
                    "rel_path": rel,
                    "location": "workspace_root",
                    "size": stat.st_size,
                    "mtime": stat.st_mtime,
                })
    return items


def _list_artifacts(ws: Path) -> list[dict[str, Any]]:
    brain_dir = ws / ".brain"
    if not brain_dir.is_dir():
        return []

    artifacts: list[dict[str, Any]] = []

    def add_file(path: Path, group: str) -> None:
        if not path.is_file():
            return
        rel = path.relative_to(brain_dir).as_posix()
        stat = path.stat()
        artifacts.append({
            "rel_path": rel,
            "brain_path": f".brain/{rel}",
            "name": path.name,
            "group": group,
            "size": stat.st_size,
            "mtime": stat.st_mtime,
            "is_text": path.suffix.lower() in TEXT_EXTENSIONS,
        })

    review_dir = brain_dir / "review"
    if review_dir.is_dir():
        for entry in sorted(review_dir.iterdir(), key=lambda p: p.name.lower()):
            add_file(entry, "review")

    raw_dir = brain_dir / "raw"
    if raw_dir.is_dir():
        for entry in sorted(raw_dir.iterdir(), key=lambda p: p.name.lower()):
            add_file(entry, "raw")

    input_dir = brain_dir / "input"
    if input_dir.is_dir():
        for entry in sorted(input_dir.iterdir(), key=lambda p: p.name.lower()):
            add_file(entry, "input")

    session_file = brain_dir / "session.json"
    if session_file.is_file():
        add_file(session_file, "meta")

    return artifacts


def inspect_workspace(workspace_path: str | Path) -> dict[str, Any]:
    ws = Path(workspace_path).expanduser().resolve()
    exists = ws.is_dir()
    if not exists:
        return {
            "path": str(ws),
            "name": ws.name,
            "exists": False,
            "ready": False,
            "has_codex_skills": False,
            "has_brain": False,
            "has_mcp": False,
            "mcp_python": None,
            "mcp_server": None,
            "session": None,
            "session_error": None,
            "inputs": [],
            "artifacts": [],
            "env": _parse_env_file(ws),
        }

    skills_dir = ws / ".agents" / "skills"
    has_codex_skills = skills_dir.is_dir() and (skills_dir / "0-osp-onboarding").is_dir()
    mcp_python = ws / ".open-scholar-peer" / "mcp" / ".venv" / "bin" / "python"
    mcp_server = ws / ".open-scholar-peer" / "mcp" / "osp_mcp.py"
    has_mcp = mcp_python.is_file() and mcp_server.is_file()

    session, session_error = _read_session_json(ws)
    has_brain = session is not None

    return {
        "path": str(ws),
        "name": ws.name,
        "exists": True,
        "ready": has_codex_skills and has_brain,
        "has_codex_skills": has_codex_skills,
        "has_brain": has_brain,
        "has_mcp": has_mcp,
        "mcp_python": str(mcp_python) if has_mcp else None,
        "mcp_server": str(mcp_server) if has_mcp else None,
        "session": session,
        "session_error": session_error,
        "inputs": _list_inputs(ws),
        "artifacts": _list_artifacts(ws),
        "env": _parse_env_file(ws),
    }


def discover_workspaces(repo_root: Path = REPO_ROOT) -> list[dict[str, Any]]:
    candidates: list[tuple[Path, str]] = []
    dev_dir = repo_root / ".dev"
    if dev_dir.is_dir():
        candidates.append((dev_dir, ".dev (existing repo sandbox)"))

    if DEFAULT_WORKSPACES_DIR.is_dir():
        subdirs = [p for p in DEFAULT_WORKSPACES_DIR.iterdir() if p.is_dir()]
        subdirs.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        for p in subdirs:
            candidates.append((p, f"{p.name} (demo workspace)"))

    seen: set[str] = set()
    results: list[dict[str, Any]] = []
    for path, label in candidates:
        resolved = str(path.resolve())
        if resolved in seen:
            continue
        seen.add(resolved)
        info = inspect_workspace(path)
        paper_title = ""
        if isinstance(info.get("session"), dict):
            paper_title = (info["session"].get("paper") or {}).get("title") or ""
        results.append({
            "path": resolved,
            "name": path.name,
            "label": label,
            "ready": info["ready"],
            "has_brain": info["has_brain"],
            "has_codex_skills": info["has_codex_skills"],
            "paper_title": paper_title,
        })
    return results


def read_artifact(workspace_path: str | Path, rel_path: str) -> dict[str, Any]:
    ws = Path(workspace_path).expanduser().resolve()
    brain_dir = (ws / ".brain").resolve()
    if not brain_dir.is_dir():
        raise FileNotFoundError(".brain directory not found in workspace")

    cleaned_rel = rel_path.lstrip("/")
    if cleaned_rel.startswith(".brain/"):
        cleaned_rel = cleaned_rel[len(".brain/"):]

    target = (brain_dir / cleaned_rel).resolve()
    if not target.is_relative_to(brain_dir):
        raise PermissionError("Path escapes .brain directory")
    if not target.is_file():
        raise FileNotFoundError(f"Artifact not found: {cleaned_rel}")

    stat = target.stat()
    if target.suffix.lower() not in TEXT_EXTENSIONS:
        return {
            "rel_path": target.relative_to(brain_dir).as_posix(),
            "brain_path": f".brain/{target.relative_to(brain_dir).as_posix()}",
            "name": target.name,
            "size": stat.st_size,
            "mtime": stat.st_mtime,
            "is_text": False,
            "content": None,
        }

    with target.open("rb") as fh:
        raw = fh.read(MAX_ARTIFACT_BYTES + 1)
    truncated = len(raw) > MAX_ARTIFACT_BYTES
    if truncated:
        raw = raw[:MAX_ARTIFACT_BYTES]

    return {
        "rel_path": target.relative_to(brain_dir).as_posix(),
        "brain_path": f".brain/{target.relative_to(brain_dir).as_posix()}",
        "name": target.name,
        "size": stat.st_size,
        "mtime": stat.st_mtime,
        "is_text": True,
        "truncated": truncated,
        "content": raw.decode("utf-8", errors="replace"),
    }


def save_paper_upload(workspace_path: str | Path, filename: str, data: bytes) -> dict[str, Any]:
    ws = Path(workspace_path).expanduser().resolve()
    if not ws.is_dir():
        raise FileNotFoundError(f"Workspace directory not found: {ws}")
    if not data:
        raise ValueError("Uploaded file is empty")

    safe_name = sanitize_filename(filename)
    input_dir = ws / ".brain" / "input"
    input_dir.mkdir(parents=True, exist_ok=True)
    target = (input_dir / safe_name).resolve()
    if not target.is_relative_to(input_dir.resolve()):
        raise PermissionError("Invalid target path")

    target.write_bytes(data)
    return {
        "name": safe_name,
        "rel_path": f".brain/input/{safe_name}",
        "abs_path": str(target),
        "size": len(data),
    }


def create_workspace_stream(
    repo_root: Path,
    target_path: str | Path,
    on_log: Callable[[str], None],
) -> tuple[int, Path]:
    installer = repo_root / "scripts" / "install_codex.sh"
    if not installer.is_file():
        raise FileNotFoundError(f"Codex installer not found at {installer}")

    ws = Path(target_path).expanduser().resolve()
    ws.mkdir(parents=True, exist_ok=True)
    on_log(f"Target workspace: {ws}")
    on_log(f"Running: bash {installer}")

    env = dict(os.environ)
    env["OSP_MIGRATE"] = "1"
    proc = subprocess.Popen(
        ["bash", str(installer)],
        cwd=str(ws),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
        env=env,
    )
    assert proc.stdout is not None
    try:
        for line in proc.stdout:
            cleaned = strip_ansi(line.rstrip("\r\n"))
            if cleaned:
                on_log(cleaned)
        rc = proc.wait()
        return rc, ws
    finally:
        try:
            proc.stdout.close()
        except OSError:
            pass
