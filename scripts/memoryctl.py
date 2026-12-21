#!/usr/bin/env python3
"""Deterministic controller for a hybrid project-memory collector.

The controller does not perform semantic distillation. It prepares bounded
source packets for an LLM, validates the LLM's structured proposal, and applies
validated state changes atomically inside the collector workspace.
"""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable

from credential_checks import CREDENTIAL, contains_credential
from repo_scope import owned_path, safe_files
from sections import sections


SCHEMA_VERSION = 1
WORKER_FILES = 8
WORKER_CHARS = 64_000
DEFAULT_PATTERNS = [
    "AGENTS.md",
    "ANALYSIS_INDEX.md",
    ".gitignore",
    "docs/LESSONS.md",
    "docs/pipelines/*.md",
    "**/NOTES.md",
]
ALLOWED_SCOPES = {
    "repo_local",
    "cross_repo_science",
    "user_preference",
    "automation_operations",
}
ALLOWED_CONFIDENCE = {"low", "medium", "high"}
QUEUE_TERMINAL_STATES = {"resolved", "deferred", "rejected"}
QUALITY_ISSUE_TYPES = {
    "notes_chronology_drift",
    "lesson_not_distilled",
    "stale_runbook_state",
    "oversized_memory_doc",
    "repeated_guidance",
}
NOTE_REWRITE_BRIEF_FIELDS = {
    "purpose",
    "current_claim",
    "canonical_artifacts",
    "trust_basis",
    "kill_list",
    "missing_evidence",
}


class MemoryCtlError(RuntimeError):
    """Raised for a safe, user-facing controller failure."""


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def canonical_json_bytes(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def read_json(path: Path, default: Any | None = None) -> Any:
    if not path.exists():
        if default is not None:
            return default
        raise MemoryCtlError(f"Required JSON file is missing: {path}")
    try:
        return json.loads(path.read_text())
    except (OSError, json.JSONDecodeError) as exc:
        raise MemoryCtlError(f"Could not read valid JSON from {path}: {exc}") from exc


def atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_name, path)
    finally:
        if os.path.exists(temp_name):
            os.unlink(temp_name)


def atomic_write_json(path: Path, value: Any) -> None:
    atomic_write_text(path, json.dumps(value, indent=2, sort_keys=True) + "\n")


def ensure_workspace(path: Path) -> Path:
    workspace = path.expanduser().resolve()
    if not workspace.is_dir():
        raise MemoryCtlError(f"Collector workspace does not exist: {workspace}")
    return workspace


def ensure_relative_path(value: str, *, label: str) -> Path:
    path = Path(value)
    if not path.parts or path.is_absolute() or ".." in path.parts:
        raise MemoryCtlError(f"{label} must be a safe relative path: {value}")
    return path


def load_registry(workspace: Path) -> dict[str, Any]:
    registry = read_json(workspace / "config" / "repos.json")
    if registry.get("schema_version") != SCHEMA_VERSION:
        raise MemoryCtlError("Unsupported collector registry schema version")
    repos = registry.get("repos")
    if not isinstance(repos, list) or not repos:
        raise MemoryCtlError("Collector registry must contain a non-empty repos list")

    names: set[str] = set()
    for repo in repos:
        if not isinstance(repo, dict):
            raise MemoryCtlError("Each registry repo entry must be an object")
        name = repo.get("name")
        root = repo.get("root")
        if not isinstance(name, str) or not name or name in names:
            raise MemoryCtlError(f"Invalid or duplicate repo name: {name!r}")
        if not isinstance(root, str) or not Path(root).is_absolute():
            raise MemoryCtlError(f"Repo {name} must use an absolute root path")
        if not isinstance(repo.get("maintenance_enabled", True), bool):
            raise MemoryCtlError(f"Repo {name} maintenance_enabled must be boolean")
        patterns = repo.get("patterns", DEFAULT_PATTERNS)
        if not isinstance(patterns, list) or not all(isinstance(p, str) for p in patterns):
            raise MemoryCtlError(f"Repo {name} patterns must be a list of strings")
        for pattern in patterns:
            ensure_relative_path(pattern, label=f"Pattern for repo {name}")
        names.add(name)
    # Additional registered projects can feed personal decision memory without
    # silently creating documentation jobs for repos that have no local worker.
    registry = {**registry, "repos": [
        repo for repo in repos if repo.get("maintenance_enabled", True)
    ]}
    return registry


@contextmanager
def workspace_lock(workspace: Path) -> Iterable[None]:
    lock_path = workspace / "state" / "memoryctl.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    # Keep this guard file in place. Kernel locks disappear when a process exits;
    # unlinking it would let competing runs lock different inodes.
    guard_fd = os.open(lock_path.with_suffix(".guard"), os.O_CREAT | os.O_RDWR, 0o600)
    owned_identity = None
    try:
        try:
            fcntl.flock(guard_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise MemoryCtlError(f"Another memoryctl run owns {lock_path}; retry later") from exc
        if lock_path.exists():
            with lock_path.open() as handle:
                identity = os.fstat(handle.fileno())
                try:
                    previous = json.load(handle)
                except (ValueError, OSError) as exc:
                    raise MemoryCtlError(f"Unreadable lock {lock_path}; inspect it before retrying") from exc
            pid = previous.get("pid") if isinstance(previous, dict) else None
            host = previous.get("host") if isinstance(previous, dict) else None
            if type(pid) is not int or pid <= 0 or host not in (None, socket.gethostname()):
                raise MemoryCtlError(f"Unknown lock owner at {lock_path}; inspect it before retrying")
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                pass  # Only confirmed dead local owners are reclaimable.
            except OSError as exc:
                raise MemoryCtlError(f"Cannot verify lock owner at {lock_path}; inspect it before retrying") from exc
            else:
                raise MemoryCtlError(f"Another memoryctl run owns {lock_path} (pid {pid}); retry later")
            current = lock_path.stat()
            if (current.st_dev, current.st_ino) != (identity.st_dev, identity.st_ino):
                raise MemoryCtlError(f"Lock changed at {lock_path}; retry later")
            lock_path.unlink()
        try:
            fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError as exc:
            raise MemoryCtlError(f"Another memoryctl run owns {lock_path}; retry later") from exc
        payload = {
            "pid": os.getpid(),
            "host": socket.gethostname(),
            "started_at": utc_now().isoformat(),
        }
        with os.fdopen(fd, "wb") as handle:
            identity = os.fstat(handle.fileno())
            owned_identity = (identity.st_dev, identity.st_ino)
            handle.write(canonical_json_bytes(payload))
            handle.flush()
        yield
    finally:
        try:
            if owned_identity is not None:
                try:
                    current = lock_path.stat()
                    if (current.st_dev, current.st_ino) == owned_identity:
                        lock_path.unlink()
                except FileNotFoundError:
                    pass
        finally:
            os.close(guard_fd)


def repo_root(repo: dict[str, Any]) -> Path:
    root = Path(repo["root"])
    if root.is_symlink():
        raise ValueError(f"Register the canonical repository root: {root}")
    return root.resolve()


def discover_files(repo: dict[str, Any]) -> list[Path]:
    return safe_files(repo_root(repo), repo.get("patterns", DEFAULT_PATTERNS))


def scoped_repos(workspace: Path, name: str | None) -> list[dict[str, Any]]:
    repos = load_registry(workspace)["repos"]
    if name is None:
        return repos
    canonical = canonical_queue_repo(workspace, name)
    return [repo for repo in repos if repo["name"] == canonical]


def repo_path(repo: dict[str, Any], relative: str) -> Path:
    name = ensure_relative_path(relative, label="repository path")
    path = owned_path(repo_root(repo), name)
    if path is None:
        raise MemoryCtlError(f"Outside repository or unsafe path: {relative}")
    return path


def memory_quality_metrics(relative_path: str, content: str) -> dict[str, Any]:
    lines = content.splitlines()
    dated_headings = sum(
        bool(
            re.search(
                r"(?:\b20\d{2}[-/]\d{1,2}(?:[-/]\d{1,2})?\b|\b20\d{6}\b|"
                r"\b[A-Z][a-z]{2,8} \d{1,2},? 20\d{2}\b)",
                line,
            )
        )
        for line in lines
        if re.match(r"^#{1,6}\s+", line)
    )
    dated_bullets = sum(
        bool(re.match(r"^\s*[-*]\s+\[20\d{2}(?:-\d{2})?\]", line))
        for line in lines
    )
    typed_lessons = sum(
        bool(
            re.match(
                r"^\s*[-*]\s+(?:`)?(?:Default|Check|Trap|Preference)(?:`)?\s*:",
                line,
            )
        )
        for line in lines
    )
    headings = {
        match.group(1).strip().lower()
        for line in lines
        if (match := re.match(r"^#{2,6}\s+(.+?)\s*$", line))
    }
    current_state_headings = sorted(
        heading
        for heading in headings
        if any(
            token in heading
            for token in (
                "status",
                "current",
                "answer",
                "claim",
                "evidence",
                "final run",
                "canonical run",
                "canonical reproduction",
                "input",
                "output",
                "validation",
                "decision",
                "limitation",
                "next decision",
                "open question",
            )
        )
    )

    reviews = len(re.findall(r"^#{1,6}\s+cross-document review\b", content, re.I | re.M))
    prose = [line.strip() for line in lines if len(line.strip()) >= 80
             and not line.lstrip().startswith(("|", "#"))]
    duplicates = len(prose) - len(set(prose))
    # Routing signals only. Inspect the passage before inferring any defect.
    exception = bool(re.search(
        r"\b(?:withdrawn?|retracted|contradic\w+|supersede[sd]?|correction|"
        r"do not (?:rerun|use|claim)|missing (?:input|manifest)|cannot reproduce|"
        r"changed (?:the )?(?:claim|decision|conclusion)|user (?:chose|rejected))\b",
        content, re.I,
    ))
    reasons: list[str] = []
    if (reviews > 1 or duplicates >= 2) and (
        relative_path.endswith("NOTES.md") or relative_path == "docs/LESSONS.md"
    ):
        reasons.append("repeated_guidance")
    if relative_path.endswith("NOTES.md"):
        if dated_headings >= 3:
            reasons.append("notes_chronology_drift")
        if len(lines) >= 400:
            reasons.append("oversized_memory_doc")
        if not current_state_headings:
            reasons.append("stale_runbook_state")
    elif relative_path == "docs/LESSONS.md":
        if dated_bullets and typed_lessons < dated_bullets:
            reasons.append("lesson_not_distilled")
        if len(lines) >= 400:
            reasons.append("oversized_memory_doc")

    return {
        "line_count": len(lines),
        "cross_document_reviews": reviews,
        "repeated_prose_lines": duplicates,
        "possible_exception": exception,
        "dated_heading_count": dated_headings,
        "dated_bullet_count": dated_bullets,
        "typed_lesson_count": typed_lessons,
        "current_state_headings": current_state_headings,
        "review_reasons": reasons,
    }


def git_provenance(repo_name: str, root: Path) -> dict[str, Any]:
    base = {"repo": repo_name, "root": str(root)}
    if not (root / ".git").exists() or (root / ".git").is_symlink():
        return {**base, "is_git_worktree": False}
    inside = subprocess.run(
        ["git", "-C", str(root), "rev-parse", "--is-inside-work-tree"],
        text=True,
        capture_output=True,
        check=False,
    )
    if inside.returncode != 0 or inside.stdout.strip() != "true":
        return {**base, "is_git_worktree": False}

    head = subprocess.run(
        ["git", "-C", str(root), "rev-parse", "HEAD"],
        text=True,
        capture_output=True,
        check=False,
    )
    branch = subprocess.run(
        ["git", "-C", str(root), "symbolic-ref", "--quiet", "--short", "HEAD"],
        text=True,
        capture_output=True,
        check=False,
    )
    status = subprocess.run(
        ["git", "--no-optional-locks", "-C", str(root), "status", "--porcelain=v1",
         "-z", "--ignore-submodules=all"],
        capture_output=True,
        check=False,
    )
    return {
        **base,
        "is_git_worktree": True,
        "head": head.stdout.strip() if head.returncode == 0 else None,
        "branch": branch.stdout.strip() if branch.returncode == 0 else None,
        "dirty": status.returncode != 0 or bool(status.stdout),
    }


def file_record(repo_name: str, root: Path, path: Path, max_chars: int,
                progress: dict | None = None) -> dict[str, Any]:
    if owned_path(root, path) is None or not path.is_file():
        raise MemoryCtlError(f"Unsafe or missing source: {path}")
    data = path.read_bytes()
    decoded = data.decode("utf-8", errors="replace")
    if CREDENTIAL.search(decoded):
        raise MemoryCtlError("Possible credentials in project document")
    sha = sha256_bytes(data)
    relative = path.relative_to(root).as_posix()
    key = f"{repo_name}:{relative}"
    content = decoded[:max_chars]
    record = {}
    if len(decoded) > max_chars and progress is not None:
        # Carry only an exact reviewed prefix. On a changed tail, require a
        # reviewer to check effects on earlier judgments before accepting it.
        previous = progress
        parts = sections(decoded, max_chars)
        hashes = previous.get("reviewed", [])
        if hashes != [s["sha256"] for s in parts[:len(hashes)]] or len(hashes) >= len(parts):
            hashes = []
        part = parts[len(hashes)]
        content = decoded[part["start"]:part["end"]]
        record["section"] = dict(part, total=len(parts), reviewed=hashes,
                                 prior_review=previous.get("review") if hashes else None,
                                 check_dependencies=bool(hashes and previous.get("sha256") != sha))
        key += f":{sha}:{part['index']}:{part['sha256']}"
    return {
        **record,
        "source_id": sha256_bytes(key.encode())[:20],
        "repo": repo_name,
        "relative_path": relative,
        "sha256": sha,
        "mtime_ns": path.stat().st_mtime_ns,
        "size": len(data),
        "truncated": len(decoded) > max_chars and not record,
        "quality_metrics": memory_quality_metrics(relative, decoded),
        "content": content,
    }


def current_cursor(workspace: Path) -> dict[str, Any]:
    default = {"schema_version": SCHEMA_VERSION, "files": {}}
    cursor = read_json(workspace / "state" / "repo_cursors_v2.json", default=default)
    if cursor.get("schema_version") != SCHEMA_VERSION or not isinstance(
        cursor.get("files"), dict
    ):
        raise MemoryCtlError("Invalid repo_cursors_v2.json schema")
    return cursor


def current_quality_audit(workspace: Path) -> dict[str, Any]:
    default = {"schema_version": SCHEMA_VERSION, "files": {}}
    state = read_json(
        workspace / "state" / "quality_audit_v1.json", default=default
    )
    if state.get("schema_version") != SCHEMA_VERSION or not isinstance(
        state.get("files"), dict
    ):
        raise MemoryCtlError("Invalid quality_audit_v1.json schema")
    return state


def cursor_digest(cursor: dict[str, Any]) -> str:
    return sha256_bytes(canonical_json_bytes(cursor))


def command_doctor(args: argparse.Namespace) -> int:
    workspace = ensure_workspace(args.workspace)
    repos = scoped_repos(workspace, getattr(args, "repo", None))
    problems: list[str] = []
    print(f"Collector workspace: {workspace}")

    for repo in repos:
        try:
            root = repo_root(repo)
            if not root.is_dir():
                problems.append(f"{repo['name']}: missing root {root}")
                continue
            files = discover_files(repo)
            if files:
                files[0].open("rb").close()
            print(f"[READ OK] {repo['name']}: {root} ({len(files)} memory files)")
        except (OSError, ValueError) as exc:
            problems.append(f"{repo['name']}: cannot read monitored files: {exc}")

    try:
        test_path = workspace / "state" / f".memoryctl-write-test-{uuid.uuid4().hex}"
        atomic_write_text(test_path, "ok\n")
        test_path.unlink()
        print(f"[WRITE OK] {workspace}")
    except OSError as exc:
        problems.append(f"collector workspace is not writable: {exc}")

    if problems:
        for problem in problems:
            print(f"[ERROR] {problem}", file=sys.stderr)
        return 1
    return 0


def next_candidates(repo, cursor, audit, args):
    """Hash all monitored documents. Keep only pending versions in memory."""
    root = repo_root(repo)
    if not root.is_dir():
        raise MemoryCtlError(f"Repository unavailable: {root}")
    requested = {repo_path(repo, p) for p in (getattr(args, "path", None) or [])}
    files = set(discover_files(repo))
    if requested - files:
        raise MemoryCtlError(f"Missing or unregistered document: {sorted(requested - files)}")
    pending = []
    for path in sorted(requested or files):
        key = f"{repo['name']}::{path.relative_to(root)}"
        progress = cursor.get("sections", {}).get(key, {}) if args.sections else None
        record = file_record(repo["name"], root, path, args.max_chars, progress)
        previous = cursor["files"].get(key, {})
        if record["sha256"] != previous.get("sha256"):
            reason = "changed"
        elif (args.quality_audit_files and record["quality_metrics"]["review_reasons"]
              and record["sha256"] != audit["files"].get(key, {}).get("sha256")):
            reason = "quality_audit"
        else:
            continue
        record.update(cursor_key=key, collection_reason=reason,
                      growth_bytes=record["size"] - previous["size"] if "size" in previous else None)
        pending.append(record)
    return pending


def newest(record):
    return -record["mtime_ns"], record["cursor_key"]


def backlog(record):
    """Use the second slot for unfinished reads and older quality or exception checks."""
    metrics = record["quality_metrics"]
    lower = set(Path(record["relative_path"].lower()).parts)
    return (not record.get("section", {}).get("reviewed"),
            bool(lower & {"retained", "archive", "backups", "snapshots"}),
            not (metrics["review_reasons"] or metrics["possible_exception"]),
            not record["relative_path"].endswith("NOTES.md"),
            record["mtime_ns"], record["cursor_key"])


def select_sources(pending, args, cursor):
    eligible = [s for s in pending if not s["truncated"]]
    changed = [s for s in eligible if s["collection_reason"] == "changed"]
    quality = sorted((s for s in eligible if s["collection_reason"] == "quality_audit"),
                     key=lambda s: s["cursor_key"])
    by_repo, families, grouped = {}, set(), []
    for s in sorted(changed, key=newest):
        path = "/" + s["relative_path"]
        family = (s["repo"], path.partition("/runs/")[0])
        if "/runs/" in path and not s["quality_metrics"]["possible_exception"] and not s.get("section"):
            if family in families:
                grouped.append(s)
                continue
            families.add(family)
        by_repo.setdefault(s["repo"], []).append(s)

    # Visit each repo before a second turn. Break tight budgets by last service.
    last = {}
    for key, value in cursor["files"].items():
        name = key.partition("::")[0]
        last[name] = max(last.get(name, ""), value.get("processed_at", ""))
    selected = [by_repo[k][0] for k in sorted(by_repo, key=lambda k: last.get(k, ""))]
    others = [s for entries in by_repo.values() for s in entries[1:]]
    if args.repo and not getattr(args, "path", None):
        # Two primary reads. Use spare space for one family of short routine
        # variants. Each child still gets its own source ID and review.
        rest = sorted(others + grouped + quality, key=backlog)
        selected.extend(rest[:2 - len(selected)])
        budget = 2 * args.max_chars - sum(len(s["content"]) for s in selected)
        family = None
        for s in rest:
            parent, marker, _ = ("/" + s["relative_path"]).partition("/runs/")
            if (len(selected) >= args.max_files or not marker or s in selected
                    or (family is not None and parent != family)
                    or s.get("section") or s["quality_metrics"]["possible_exception"]
                    or s["quality_metrics"]["review_reasons"] or len(s["content"]) > budget):
                continue
            family = parent
            budget -= len(s["content"])
            selected.append(s)
        return selected[:args.max_files]
    available = max(args.max_files - len(selected), 0)
    reserved = min(args.quality_audit_files, available, len(quality))
    selected.extend(quality[:reserved])
    selected.extend(sorted(others, key=newest))
    selected.extend(sorted(grouped, key=newest))
    return selected[:args.max_files]


def run_id():
    return f"{utc_now().strftime('%Y%m%dT%H%M%SZ')}-{uuid.uuid4().hex[:8]}"


def command_inventory(args):
    """Friday routing only. No source is acknowledged or queued here."""
    workspace = ensure_workspace(args.workspace)
    data = {"run_id": run_id(), "created_at": utc_now().isoformat(), "repos": {}}
    with workspace_lock(workspace):
        cursor, audit = current_cursor(workspace), current_quality_audit(workspace)
    for repo in load_registry(workspace)["repos"]:
        name = repo["name"]
        try:
            pending = next_candidates(repo, cursor, audit, args)
            selected = select_sources(pending, args, cursor)
            data["repos"][name] = {
                "changed": sum(s["collection_reason"] == "changed" for s in pending),
                "quality": sum(s["collection_reason"] == "quality_audit" for s in pending),
                "candidates": [{
                    "relative_path": s["relative_path"], "sha256": s["sha256"],
                    "growth_bytes": s["growth_bytes"], "mtime_ns": s["mtime_ns"],
                    "signals": s["quality_metrics"]["review_reasons"],
                    "possible_exception": s["quality_metrics"]["possible_exception"],
                    "section": s.get("section", {}).get("index"),
                } for s in selected],
            }
        except (MemoryCtlError, OSError, ValueError) as exc:
            data["repos"][name] = {"unavailable": str(exc)}
    out = workspace / "logs" / "runs" / f"{data['run_id']}_weekly-inventory.json"
    atomic_write_json(out, data)
    print(out)
    for name, row in data["repos"].items():
        print(name, row.get("unavailable") or
              f"changed={row.get('changed')} quality={row.get('quality')} candidates={len(row.get('candidates', []))}")
    return int(any("unavailable" in row for row in data["repos"].values()))


def weekly_route(workspace, name, sources):
    # A worker may precede this week's inventory. Its local scan remains usable.
    path = max((workspace / "logs/runs").glob("*_weekly-inventory.json"), default=None)
    if path is None:
        return "missing"
    try:
        data = read_json(path)
        stamp = datetime.fromisoformat(data["created_at"]).astimezone()
        if stamp.isocalendar()[:2] != utc_now().astimezone().isocalendar()[:2]:
            return "missing this week"
        row = data["repos"][name]
        if "unavailable" in row:
            return "unavailable"
        planned = [(s["relative_path"], s["sha256"], s["section"]) for s in row["candidates"]]
        actual = [(s["relative_path"], s["sha256"], s.get("section", {}).get("index")) for s in sources]
        return "matched" if planned == actual else "changed since inventory"
    except (MemoryCtlError, KeyError, TypeError, ValueError):
        return "invalid"


def audit_inputs(repo, audit, workspace):
    """Worker-only change detector. This never establishes schema or file validity."""
    from validate_analysis_manifest import discover

    root = repo_root(repo)
    skipped = []
    paths = discover(root, repo.get("output_roots", []), skipped)
    names = ["AGENTS.md", ".gitignore", "ANALYSIS_INDEX.md", "docs/LESSONS.md"]
    docs = safe_files(root, names, skipped)
    inputs = {}
    for path in paths + docs:
        if owned_path(root, path) is None or not path.is_file():
            raise MemoryCtlError(f"Audit path changed: {path}")
        inputs[str(path.relative_to(root))] = sha256_bytes(path.read_bytes())
    checks = ("bootstrap_repo_memory.py", "validate_analysis_manifest.py",
              "verify_manifest_files.py", "repo_scope.py")
    known = read_json(workspace / "config/manifest-issues.json", {}).get("repos", {}).get(repo["name"])
    digest = cursor_digest({
        "hashes": inputs, "excluded": sorted(map(str, skipped)),
        "output_roots": repo.get("output_roots", []), "known": known,
        "tools": [sha256_bytes(Path(__file__).with_name(tool).read_bytes()) for tool in checks],
    })
    previous = audit.get("checks", {}).get(repo["name"], {})
    return {"digest": digest, "manifest_count": len(paths), "excluded": len(skipped),
            "known_issues": bool(known),
            "changed": previous.get("digest") != digest,
            "previous": previous.get("result")}


def scoped_digest(state, name):
    if not name:
        return cursor_digest(state)
    return cursor_digest({section: {k: v for k, v in state.get(section, {}).items()
                                    if k.startswith(name + "::") or k == name}
                          for section in ("files", "sections", "checks")})


def run_file(workspace, path):
    """Do not let a worker read outside its hub or replace its canonical state."""
    candidate = owned_path(workspace, path.expanduser().absolute())
    if candidate is None or candidate == workspace:
        raise MemoryCtlError("Keep packets and proposals inside the collector workspace")
    if candidate.relative_to(workspace).parts[0].lower() in {
        "state", "config", "principles", "observations", "reflections", "axioms", "mirrors",
    } or candidate.suffix != ".json":
        raise MemoryCtlError("Use a JSON run file separate from canonical state")
    return candidate


def command_collect(args: argparse.Namespace) -> int:
    workspace = ensure_workspace(args.workspace)
    output = run_file(workspace, args.output)
    if args.path and not args.repo:
        raise MemoryCtlError("--path requires --repo")
    repos = scoped_repos(workspace, args.repo)
    name = repos[0]["name"] if args.repo else None
    args.sections = bool(name or args.sections)
    args.max_files = args.max_files or (WORKER_FILES if name else 24)
    args.max_chars = args.max_chars or (WORKER_CHARS if name else 30_000)
    with workspace_lock(workspace):
        cursor = current_cursor(workspace)
        quality_audit = current_quality_audit(workspace)
        _, queue = load_queue(workspace)
    pending = [s for repo in repos for s in next_candidates(repo, cursor, quality_audit, args)]
    sources = select_sources(pending, args, cursor)
    oversized = [s for s in pending if s["truncated"]]
    done = {s["source_id"] for s in sources
            if not s.get("section") or s["section"]["index"] == s["section"]["total"]}
    remaining = [s for s in pending if s["source_id"] not in done]
    remaining_changed = sum(s["collection_reason"] == "changed" for s in remaining)
    remaining_quality = len(remaining) - remaining_changed
    refs = [{k: v for k, v in item.items() if k in {
        "idempotency_key", "issue_type", "status", "suggested_target", "owning_run_id", "variant"}}
        for item in queue["items"] if item.get("repo") == name
        and item.get("status") in {"open", "deferred", "claimed"}]
    packet = {
        "schema_version": SCHEMA_VERSION,
        "run_id": run_id(),
        "created_at": utc_now().isoformat(),
        "collector_workspace": str(workspace),
        "repo": name,
        "max_chars": args.max_chars,
        "sections": args.sections,
        "cursor_snapshot_sha256": scoped_digest(cursor, name),
        "quality_audit_snapshot_sha256": scoped_digest(quality_audit, name),
        "quality_audit_enabled": bool(args.quality_audit_files),
        "repo_provenance": [git_provenance(r["name"], repo_root(r)) for r in repos],
        "remaining_changed_files": remaining_changed,
        "remaining_quality_audit_files": remaining_quality,
        "quality_audit_source_count": sum(s["collection_reason"] == "quality_audit" for s in sources),
        "sources": sources,
        "deferred_oversized_sources": [
            {key: value for key, value in item.items() if key != "content"} for item in oversized
        ],
        "llm_contract": {
            "repo_provenance": "Dirty main worktrees remain eligible. Recheck targeted files. Keep other work.",
            "processed_source_ids": "Every source exactly once. Read the given section in context.",
            "memory_quality": {
                "reviews": "For each scoped note and lesson, key by source_id with findability and duplication.",
                "issue_types": sorted(QUALITY_ISSUE_TYPES),
                "changed_tail": "If section.check_dependencies, report dependencies on earlier judgments.",
                "rule": "Queue concrete risk or redundancy only. Include quality_evidence and NOTES.md rewrite_brief.",
            },
            "candidates": "Empty for --repo. Central candidates need statement, scope, confidence, source_ids, rationale.",
            "maintenance_items": ["repo", "issue_type", "suggested_target", "source_ids", "rationale",
                                  "protected_information.impact (none, possible, confirmed)"],
        },
    }
    if name:
        packet.update(queue=refs, output_roots=repos[0].get("output_roots", []),
                      targeted=bool(args.path))
        if not args.path:
            packet.update(inventory=weekly_route(workspace, name, sources),
                          audit_inputs=audit_inputs(repos[0], quality_audit, workspace))
    atomic_write_json(output, packet)
    print(f"Wrote {len(sources)} sources to {output}. Still pending after full review of these slices: "
          f"{remaining_changed} changed, {remaining_quality} legacy.")
    if oversized:
        print(f"Deferred {len(oversized)} oversized sources. Use --sections for bounded review.")
    return 0


def validate_target(target: str) -> None:
    path = ensure_relative_path(target, label="suggested_target")
    posix = path.as_posix()
    allowed = (
        posix == "AGENTS.md"
        or posix == ".gitignore"
        or posix == "ANALYSIS_INDEX.md"
        or posix == "docs/LESSONS.md"
        or (posix.startswith("docs/pipelines/") and posix.endswith(".md"))
        or posix.endswith("/NOTES.md")
        or posix == "NOTES.md"
    )
    if not allowed:
        raise MemoryCtlError(f"Maintenance target is outside the doc allowlist: {target}")


def verify_packet(workspace, packet, repo_name, proposal):
    if packet.get("collector_workspace") != str(workspace):
        raise MemoryCtlError("Packet belongs to another workspace")
    if not re.fullmatch(r"\d{8}T\d{6}Z-[0-9a-f]{8}", packet.get("run_id", "")):
        raise MemoryCtlError("Invalid collector run ID")
    repos = {r["name"]: r for r in scoped_repos(workspace, repo_name)}
    name = next(iter(repos)) if repo_name else None
    if packet.get("repo") != name or {p["repo"]: p["root"] for p in packet["repo_provenance"]} != {
        k: str(repo_root(v)) for k, v in repos.items()
    }:
        raise MemoryCtlError("Repository scope changed. Recollect with matching --repo")
    cursor, audit = current_cursor(workspace), current_quality_audit(workspace)
    if scoped_digest(cursor, name) != packet["cursor_snapshot_sha256"]:
        raise MemoryCtlError("Collector cursor changed after packet creation. Recollect before applying")
    if scoped_digest(audit, name) != packet["quality_audit_snapshot_sha256"]:
        raise MemoryCtlError("Quality-audit state changed. Recollect before applying")
    if packet.get("content_scrubbed_after_apply"):
        raise MemoryCtlError("Packet already applied")
    if name and proposal.get("candidates"):
        raise MemoryCtlError("Repo workers cannot create central observations")
    if "audit" in proposal:
        if not name or not isinstance(proposal["audit"], str) or not proposal["audit"].strip():
            raise MemoryCtlError("A worker audit needs a completed check result")
        if packet.get("targeted") or "audit_inputs" not in packet:
            raise MemoryCtlError("A targeted --path review does not attest to a repository-wide audit")
        if packet["audit_inputs"] != audit_inputs(repos[name], audit, workspace):
            raise MemoryCtlError("Audit inputs changed. Recollect before recording results")

    files, seen = {}, set()
    for source in packet["sources"]:
        owner, relative = source["repo"], source["relative_path"]
        if owner not in repos:
            raise MemoryCtlError("Source does not belong to the requested repository")
        path = repo_path(repos[owner], relative)
        if owner not in files:
            files[owner] = set(discover_files(repos[owner]))
        key = f"{owner}::{relative}"
        if path not in files[owner] or key != source["cursor_key"] or key in seen:
            raise MemoryCtlError(f"Missing, duplicate or unregistered source: {key}")
        seen.add(key)
        progress = cursor.get("sections", {}).get(key, {}) if packet["sections"] else None
        actual = file_record(owner, repo_root(repos[owner]), path,
                             packet["max_chars"], progress)
        if (actual["truncated"] or actual.get("section") != source.get("section")
                or any(source.get(k) != v for k, v in actual.items())):
            raise MemoryCtlError(f"Source changed or packet altered: {key}")
        review = proposal.get("reviews", {}).get(source["source_id"])
        if actual.get("section", {}).get("check_dependencies"):
            if (not isinstance(review, dict) or not isinstance(review.get("dependencies"), str)
                    or not review["dependencies"].strip()):
                raise MemoryCtlError(f"Record the check of earlier section dependencies: {key}")
        if name and (path.name == "NOTES.md" or relative == "docs/LESSONS.md"):
            if not isinstance(review, dict) or not all(
                isinstance(review.get(k), str) and review[k].strip()
                for k in ("findability", "duplication")
            ):
                raise MemoryCtlError(f"Report findability and duplication separately: {key}")
    return repos


def validate_proposal(
    workspace: Path, packet: dict[str, Any], proposal: dict[str, Any],
    repo_name: str | None = None,
) -> None:
    if contains_credential(proposal):
        raise MemoryCtlError("Possible credentials in proposal")
    if packet.get("schema_version") != SCHEMA_VERSION:
        raise MemoryCtlError("Unsupported packet schema version")
    if proposal.get("schema_version") != SCHEMA_VERSION:
        raise MemoryCtlError("Unsupported proposal schema version")
    if proposal.get("run_id") != packet.get("run_id"):
        raise MemoryCtlError("Proposal run_id does not match packet run_id")

    repos = verify_packet(workspace, packet, repo_name, proposal)
    refs = {source["source_id"]: source for source in packet.get("sources", [])}
    if len(refs) != len(packet["sources"]):
        raise MemoryCtlError("Duplicate source ID")
    source_ids = set(refs)
    processed = proposal.get("processed_source_ids")
    reviews = proposal.get("reviews", {})
    if not isinstance(reviews, dict) or not reviews.keys() <= source_ids:
        raise MemoryCtlError("Review only the current packet sources")
    if not isinstance(processed, list) or len(processed) != len(set(processed)):
        raise MemoryCtlError("processed_source_ids must be a unique list")
    if set(processed) != source_ids:
        raise MemoryCtlError("Proposal must explicitly process every packet source_id")

    for candidate in proposal.get("candidates", []):
        if not isinstance(candidate, dict):
            raise MemoryCtlError("Each candidate must be an object")
        statement = candidate.get("statement")
        if not isinstance(statement, str) or not statement.strip():
            raise MemoryCtlError("Each candidate needs a non-empty statement")
        if candidate.get("scope") not in ALLOWED_SCOPES:
            raise MemoryCtlError(f"Invalid candidate scope: {candidate.get('scope')}")
        if candidate.get("confidence") not in ALLOWED_CONFIDENCE:
            raise MemoryCtlError("Invalid candidate confidence")
        candidate_sources = candidate.get("source_ids")
        if not isinstance(candidate_sources, list) or not candidate_sources:
            raise MemoryCtlError("Each candidate needs source_ids")
        if not set(candidate_sources).issubset(source_ids):
            raise MemoryCtlError("Candidate cites an unknown source_id")
        if not isinstance(candidate.get("rationale"), str) or not candidate["rationale"].strip():
            raise MemoryCtlError("Each candidate needs a rationale")

    _, queue = load_queue(workspace)
    for item in proposal.get("maintenance_items", []):
        if not isinstance(item, dict) or item.get("repo") not in repos:
            raise MemoryCtlError("Maintenance item cites an unknown repo")
        validate_target(item.get("suggested_target", ""))
        target = item["suggested_target"]
        if Path(target).as_posix() != target:
            raise MemoryCtlError("Use the canonical target path")
        repo_path(repos[item["repo"]], target)
        if "variant" in item and (not isinstance(item["variant"], str) or not item["variant"].strip()):
            raise MemoryCtlError("A variant requires a non-empty identifier")
        if {"status", "disposition", "owning_run_id", "permission_source",
            "status_history", "idempotency_key", "sources"} & item.keys():
            raise MemoryCtlError("Only the controller can set queue state")
        item_sources = item.get("source_ids")
        if not isinstance(item_sources, list) or not item_sources:
            raise MemoryCtlError("Maintenance item needs source_ids")
        if not set(item_sources).issubset(source_ids):
            raise MemoryCtlError("Maintenance item cites an unknown source_id")
        for sid in item_sources:
            source = refs[sid]
            if source["repo"] != item["repo"]:
                raise MemoryCtlError("Maintenance sources must belong to the target repository")
            part = source.get("section")
            if part and part["index"] != part["total"]:
                raise MemoryCtlError("Finish the remaining sections before proposing edits")
        if not isinstance(item.get("issue_type"), str) or not item["issue_type"].strip():
            raise MemoryCtlError("Maintenance item needs issue_type")
        if not isinstance(item.get("rationale"), str) or not item["rationale"].strip():
            raise MemoryCtlError("Maintenance item needs rationale")
        override = item.get("requeue_closed_item")
        override_evidence = item.get("requeue_evidence")
        if "requeue_closed_item" in item or "requeue_evidence" in item:
            if not all(isinstance(value, str) and value.strip()
                       for value in (override, override_evidence)):
                raise MemoryCtlError(
                    "Requeue override needs both requeue_closed_item and non-empty "
                    "requeue_evidence describing material new facts"
                )
            previous = find_queue_item(queue, override)
            if (previous.get("status") != "rejected"
                    or previous.get("disposition") != "user_waived_historical"):
                raise MemoryCtlError("Requeue override must reference a dismissed historical item")
            if queue_issue_identity(workspace, previous) != queue_issue_identity(workspace, item):
                raise MemoryCtlError("Requeue override repo/target/issue does not match")
        protected = item.get("protected_information")
        if not isinstance(protected, dict) or protected.get("impact") not in {
            "none",
            "possible",
            "confirmed",
        }:
            raise MemoryCtlError(
                "Maintenance item needs protected_information.impact"
            )
        if item.get("suggested_target") == "AGENTS.md" and protected.get(
            "impact"
        ) == "none":
            protected["review_required"] = True
        if item["issue_type"] in QUALITY_ISSUE_TYPES:
            evidence = item.get("quality_evidence")
            if not isinstance(evidence, dict) or not evidence:
                raise MemoryCtlError(
                    f"Quality issue {item['issue_type']} needs quality_evidence"
                )
            target = item["suggested_target"]
            if target == "NOTES.md" or target.endswith("/NOTES.md"):
                rewrite_brief = item.get("rewrite_brief")
                if not isinstance(rewrite_brief, dict):
                    raise MemoryCtlError(
                        f"Quality issue {item['issue_type']} needs "
                        "rewrite_brief for NOTES.md"
                    )
                missing = NOTE_REWRITE_BRIEF_FIELDS - set(rewrite_brief)
                if missing:
                    raise MemoryCtlError(
                        "NOTES.md rewrite_brief is missing fields: "
                        f"{sorted(missing)}"
                    )


def command_validate(args: argparse.Namespace) -> int:
    workspace = ensure_workspace(args.workspace)
    packet = read_json(run_file(workspace, args.packet))
    proposal = read_json(run_file(workspace, args.proposal))
    validate_proposal(workspace, packet, proposal, getattr(args, "repo", None))
    print("Proposal is valid")
    return 0


def append_jsonl_atomic(path: Path, records: list[dict[str, Any]]) -> None:
    existing = path.read_text() if path.exists() else ""
    additions = "".join(json.dumps(record, sort_keys=True) + "\n" for record in records)
    atomic_write_text(path, existing + additions)


def load_queue(workspace: Path) -> tuple[Path, dict[str, Any]]:
    path = workspace / "state" / "maintenance_queue_v2.json"
    queue = read_json(
        path,
        default={"schema_version": SCHEMA_VERSION, "items": []},
    )
    if queue.get("schema_version") != SCHEMA_VERSION or not isinstance(
        queue.get("items"), list
    ):
        raise MemoryCtlError("Invalid maintenance_queue_v2.json schema")
    return path, queue


def find_queue_item(queue: dict[str, Any], key: str) -> dict[str, Any]:
    matches = [item for item in queue["items"] if item.get("idempotency_key") == key]
    if len(matches) != 1:
        raise MemoryCtlError(f"Expected one queue item for idempotency key {key}")
    return matches[0]


def queue_issue_identity(workspace: Path, item: dict[str, Any]) -> dict[str, str]:
    """Stable debt identity, deliberately independent of source content hashes."""
    validate_target(item["suggested_target"])
    return {
        "repo": canonical_queue_repo(workspace, item["repo"]),
        "suggested_target": Path(item["suggested_target"]).as_posix(),
        "issue_type": item["issue_type"].strip(),
    }


def command_apply(args: argparse.Namespace) -> int:
    workspace = ensure_workspace(args.workspace)
    packet_path = run_file(workspace, args.packet)
    packet = read_json(packet_path)
    proposal = read_json(run_file(workspace, args.proposal))

    with workspace_lock(workspace):
        validate_proposal(workspace, packet, proposal, getattr(args, "repo", None))
        cursor = current_cursor(workspace)
        quality_audit = current_quality_audit(workspace)
        now = utc_now()
        run_id = packet["run_id"]
        sources_by_id = {source["source_id"]: source for source in packet["sources"]}
        observation_records: list[dict[str, Any]] = []
        for index, candidate in enumerate(proposal.get("candidates", []), start=1):
            observation_records.append(
                {
                    "schema_version": SCHEMA_VERSION,
                    "observation_id": f"{run_id}-obs-{index:03d}",
                    "run_id": run_id,
                    "created_at": now.isoformat(),
                    **candidate,
                    "sources": [
                        {
                            "source_id": source_id,
                            "repo": sources_by_id[source_id]["repo"],
                            "relative_path": sources_by_id[source_id]["relative_path"],
                            "sha256": sources_by_id[source_id]["sha256"],
                        }
                        for source_id in candidate["source_ids"]
                    ],
                }
            )

        observations_path = (
            workspace
            / "observations"
            / "repo_events"
            / f"{now.strftime('%Y-%m')}.jsonl"
        )
        queue_path, queue = load_queue(workspace)
        existing_keys = {item.get("idempotency_key") for item in queue["items"]}
        dismissed = [item for item in queue["items"]
                     if item.get("status") == "rejected"
                     and item.get("disposition") == "user_waived_historical"]
        suppressed_items, existing_debt = [], []
        queue_size = len(queue["items"])
        for item in proposal.get("maintenance_items", []):
            identity = queue_issue_identity(workspace, item)
            matching_waivers = [closed for closed in dismissed
                               if closed["repo"] == identity["repo"]
                               and queue_issue_identity(workspace, closed) == identity]
            if matching_waivers and not item.get("requeue_closed_item"):
                suppressed_items.append({
                    **identity,
                    "dismissed_item_ids": [closed["idempotency_key"]
                                           for closed in matching_waivers],
                })
                continue
            # Active and deferred issues survive a note rewrite. A different
            # named analytical variant can still require a distinct assessment.
            prior = next((q for q in queue["items"]
                          if q.get("status") in {"open", "claimed", "deferred"}
                          and q.get("repo") == identity["repo"]
                          and q.get("issue_type", "").strip() == identity["issue_type"]
                          and q.get("suggested_target") == identity["suggested_target"]
                          and q.get("variant", "").strip() == item.get("variant", "").strip()), None)
            if prior:
                existing_debt.append(prior["idempotency_key"])
                continue
            key_payload = {
                "repo": item["repo"],
                "issue_type": item["issue_type"],
                "suggested_target": item["suggested_target"],
                "sources": sorted(
                    (
                        source_id,
                        sources_by_id[source_id]["sha256"],
                    )
                    for source_id in item["source_ids"]
                ),
            }
            if "variant" in item:
                key_payload["variant"] = item["variant"].strip()
            if item.get("requeue_closed_item"):
                key_payload["requeue_closed_item"] = item["requeue_closed_item"]
                key_payload["requeue_evidence"] = item["requeue_evidence"]
            key = sha256_bytes(canonical_json_bytes(key_payload))[:24]
            if key in existing_keys:
                continue
            queue["items"].append(
                {
                    **item,
                    "sources": [
                        {
                            "source_id": source_id,
                            "repo": sources_by_id[source_id]["repo"],
                            "relative_path": sources_by_id[source_id][
                                "relative_path"
                            ],
                            "sha256": sources_by_id[source_id]["sha256"],
                        }
                        for source_id in item["source_ids"]
                    ],
                    "idempotency_key": key,
                    "status": "open",
                    "created_at": now.isoformat(),
                    "attempts": 0,
                    "resolution_evidence": None,
                }
            )
            existing_keys.add(key)

        if "audit" in proposal:
            quality_audit.setdefault("checks", {})[packet["repo"]] = {
                "digest": packet["audit_inputs"]["digest"], "result": proposal["audit"], "run_id": run_id,
            }
        partial = 0
        for source_id in proposal["processed_source_ids"]:
            source = sources_by_id[source_id]
            part = source.get("section")
            if part and part["index"] < part["total"]:
                cursor.setdefault("sections", {})[source["cursor_key"]] = {
                    "sha256": source["sha256"], "reviewed": part["reviewed"] + [part["sha256"]],
                    "review": proposal.get("reviews", {}).get(source_id), "run_id": run_id,
                }
                partial += 1
                continue
            cursor.get("sections", {}).pop(source["cursor_key"], None)
            cursor["files"][source["cursor_key"]] = {
                "sha256": source["sha256"],
                "mtime_ns": source["mtime_ns"],
                "size": source["size"],
                "processed_at": now.isoformat(),
                "run_id": run_id,
            }
            if (
                packet.get("quality_audit_enabled")
                and source.get("quality_metrics", {}).get("review_reasons")
            ):
                quality_audit["files"][source["cursor_key"]] = {
                    "sha256": source["sha256"],
                    "audited_at": now.isoformat(),
                    "run_id": run_id,
                    "collection_reason": source.get("collection_reason"),
                    "metrics": source["quality_metrics"],
                }

        if observation_records:
            append_jsonl_atomic(observations_path, observation_records)
        if len(queue["items"]) != queue_size or not queue_path.exists():
            atomic_write_json(queue_path, queue)
        atomic_write_json(workspace / "state" / "quality_audit_v1.json", quality_audit)
        atomic_write_json(workspace / "state" / "repo_cursors_v2.json", cursor)

        log_lines = [
            f"# Weekly collector run — {run_id}",
            "",
            f"- Fully reviewed versions: {len(packet['sources']) - partial}",
            f"- Partial sections advanced: {partial}",
            f"- Existing issue IDs retained: {', '.join(existing_debt) or 'none'}",
            f"- Observation candidates: {len(observation_records)}",
            f"- Maintenance proposals: {len(proposal.get('maintenance_items', []))}",
            f"- New queue items: {len(queue['items']) - queue_size}",
            f"- User-waived historical proposals suppressed: {len(suppressed_items)}",
            f"- Remaining changed files: {packet.get('remaining_changed_files', 0)}",
            "- Quality-audit sources: "
            f"{packet.get('quality_audit_source_count', 0)}",
            "- Remaining quality-audit files: "
            f"{packet.get('remaining_quality_audit_files', 0)}",
            "- Canonical repo files edited: none",
            "",
        ]
        for suppressed in suppressed_items:
            log_lines.append("- Suppressed historical debt: " + json.dumps(suppressed, sort_keys=True))
        role = "worker-check" if packet.get("repo") else "weekly-collector"
        log_path = workspace / "logs" / "runs" / f"{run_id}_{role}.md"
        atomic_write_text(log_path, "\n".join(log_lines))

        scrubbed_packet = {
            **packet,
            "sources": [
                {key: value for key, value in source.items() if key != "content"}
                for source in packet["sources"]
            ],
            "content_scrubbed_after_apply": True,
        }
        atomic_write_json(packet_path, scrubbed_packet)

    print(f"Applied validated proposal for {run_id}")
    print(f"Run log: {log_path}")
    return 0


def canonical_queue_repo(workspace: Path, value: str) -> str:
    """Accept a maintained repo name or its exact root; reject silent misses."""
    repos = load_registry(workspace)["repos"]
    for repo in repos:
        if value == repo["name"]:
            return repo["name"]
    path = Path(value).expanduser()
    matches = [repo["name"] for repo in repos
               if path.is_absolute() and path == Path(repo["root"])]
    if len(matches) == 1:
        return matches[0]
    raise MemoryCtlError(
        f"Unknown or ambiguous maintenance repo: {value!r}; use a registered "
        "maintenance-enabled name or its exact root"
    )


def command_queue_list(args: argparse.Namespace) -> int:
    workspace = ensure_workspace(args.workspace)
    _, queue = load_queue(workspace)
    items = queue["items"]
    if args.repo:
        repo = canonical_queue_repo(workspace, args.repo)
        items = [item for item in items if item.get("repo") == repo]
    if args.status:
        items = [item for item in items if item.get("status") == args.status]
    roots = {repo["name"]: repo_root(repo)
             for repo in scoped_repos(workspace, args.repo)}

    def recency(item: dict[str, Any]) -> tuple[int, str, str]:
        root = roots.get(item.get("repo"))
        modified = 0
        if root is not None:
            target = owned_path(root, Path(item.get("suggested_target", "")))
            if target is not None:
                try:
                    modified = target.stat().st_mtime_ns
                except OSError:
                    pass
        return (-modified, str(item.get("repo", "")),
                str(item.get("idempotency_key", "")))

    items = sorted(items, key=recency)
    print(json.dumps(items, indent=2, sort_keys=True))
    return 0


def claim_inputs(workspace, name, item):
    """Bind a claim to current bytes. Let a stale item be inspected and closed."""
    repo = scoped_repos(workspace, name)[0]
    target = item["suggested_target"]
    validate_target(target)
    if target != Path(target).as_posix():
        raise MemoryCtlError("Use the canonical target path")
    path = repo_path(repo, target)
    before = sha256_bytes(path.read_bytes()) if path.is_file() else None
    stale = []
    sources = item.get("sources", [])
    if sources:
        allowed = set(discover_files(repo))
        for source in sources:
            if source["repo"] != name:
                raise MemoryCtlError("Queue source outside repository scope")
            linked = repo_path(repo, source["relative_path"])
            if linked not in allowed or sha256_bytes(linked.read_bytes()) != source["sha256"]:
                stale.append(source["source_id"])
    return before, stale


def command_queue_claim(args: argparse.Namespace) -> int:
    workspace = ensure_workspace(args.workspace)
    repo = canonical_queue_repo(workspace, args.repo)
    with workspace_lock(workspace):
        queue_path, queue = load_queue(workspace)
        item = find_queue_item(queue, args.idempotency_key)
        if item.get("repo") != repo:
            raise MemoryCtlError(
                f"Queue item belongs to {item.get('repo')}, not {args.repo}"
            )
        if item.get("status") != "open":
            raise MemoryCtlError(
                f"Queue item is {item.get('status')}, not open: {args.idempotency_key}"
            )
        if not args.run_id.strip():
            raise MemoryCtlError("A claim requires a non-empty run ID")
        before, stale = claim_inputs(workspace, repo, item)
        item.update(before_sha256=before, stale_source_ids=stale)
        item["status"] = "claimed"
        item["owning_run_id"] = args.run_id
        item["claimed_at"] = utc_now().isoformat()
        item["lease_expires_at"] = (
            utc_now() + timedelta(minutes=args.lease_minutes)
        ).isoformat()
        item["attempts"] = int(item.get("attempts", 0)) + 1
        atomic_write_json(queue_path, queue)
    print(f"Claimed {args.idempotency_key} for {args.run_id}. Target SHA-256: {before}")
    if stale:
        print(f"Changed or missing sources: {stale}. Do not edit against stale evidence.")
    return 0


def command_queue_finish(args: argparse.Namespace) -> int:
    workspace = ensure_workspace(args.workspace)
    repo = canonical_queue_repo(workspace, args.repo)
    with workspace_lock(workspace):
        queue_path, queue = load_queue(workspace)
        item = find_queue_item(queue, args.idempotency_key)
        if item.get("repo") != repo:
            raise MemoryCtlError(
                f"Queue item belongs to {item.get('repo')}, not {args.repo}"
            )
        if item.get("status") != "claimed":
            raise MemoryCtlError(
                f"Queue item is {item.get('status')}, not claimed: {args.idempotency_key}"
            )
        if item.get("owning_run_id") != args.run_id:
            raise MemoryCtlError("Only the owning run may finish a claimed queue item")
        protected_impact = item.get("protected_information", {}).get("impact", "none")
        if (
            args.status == "resolved"
            and item.get("suggested_target") == "AGENTS.md"
            and protected_impact in {"possible", "confirmed"}
            and not (args.permission_source or "").strip()
        ):
            raise MemoryCtlError(
                "Resolving this protected AGENTS.md item requires --permission-source"
            )
        if not args.evidence.strip() or not args.run_id.strip():
            raise MemoryCtlError("Finishing requires non-empty evidence and run ID")
        if args.status == "resolved" and "before_sha256" in item:
            result, stale = claim_inputs(workspace, repo, item)
            expected = getattr(args, "result_sha256", None)
            if result != item["before_sha256"]:
                changed = {s["source_id"] for s in item.get("sources", [])
                           if s["relative_path"] == item["suggested_target"]}
                if not result or result != expected or item.get("stale_source_ids") or set(stale) - changed:
                    raise MemoryCtlError("Check source freshness and provide the exact --result-sha256")
                if item["before_sha256"]:
                    from document_history import verify
                    check = verify(workspace, repo, item["suggested_target"], item["before_sha256"])
                    if check["after_sha256"] != result:
                        raise MemoryCtlError("Target changed during verification")
            elif expected and result != expected:
                raise MemoryCtlError("Unexpected target version at completion")
            item["result_sha256"] = result
        item["status"] = args.status
        item["resolution_evidence"] = args.evidence
        item["permission_source"] = args.permission_source
        item["finished_at"] = utc_now().isoformat()
        item["lease_expires_at"] = None
        atomic_write_json(queue_path, queue)
    print(f"Marked {args.idempotency_key} as {args.status}")
    return 0


def command_queue_reopen(args: argparse.Namespace) -> int:
    """Revisit a deferred dependency without discarding its previous outcome."""
    workspace = ensure_workspace(args.workspace)
    repo = canonical_queue_repo(workspace, args.repo)
    if not args.evidence.strip() or not args.run_id.strip():
        raise MemoryCtlError("Reopening requires non-empty evidence and run ID")
    with workspace_lock(workspace):
        queue_path, queue = load_queue(workspace)
        item = find_queue_item(queue, args.idempotency_key)
        if item.get("repo") != repo:
            raise MemoryCtlError(
                f"Queue item belongs to {item.get('repo')}, not {args.repo}"
            )
        if item.get("status") != "deferred":
            raise MemoryCtlError(
                f"Queue item is {item.get('status')}, not deferred: {args.idempotency_key}"
            )
        history = item.setdefault("status_history", [])
        if not isinstance(history, list):
            raise MemoryCtlError("Invalid queue status_history")
        timestamp = utc_now().isoformat()
        history.append({
            "from_status": "deferred", "to_status": "open",
            "run_id": args.run_id, "at": timestamp, "evidence": args.evidence,
            "previous": {key: item.get(key) for key in (
                "status", "resolution_evidence", "owning_run_id", "claimed_at",
                "finished_at", "lease_expires_at", "permission_source", "attempts",
                "before_sha256", "result_sha256", "stale_source_ids",
            )},
        })
        item["status"] = "open"
        item["reopened_at"] = timestamp
        item["reopened_by_run_id"] = args.run_id
        for key in ("resolution_evidence", "owning_run_id", "claimed_at",
                    "finished_at", "lease_expires_at", "permission_source"):
            item[key] = None
        atomic_write_json(queue_path, queue)
    print(f"Reopened {args.idempotency_key}; prior deferral retained")
    return 0


def command_queue_dismiss(args: argparse.Namespace) -> int:
    """Close explicitly waived historical debt without claiming it was repaired."""
    for label, value in (("repo", args.repo), ("key", args.idempotency_key),
                         ("run ID", args.run_id), ("evidence", args.evidence)):
        if not isinstance(value, str) or not value.strip():
            raise MemoryCtlError(f"Dismissing requires non-empty {label}")
    workspace = ensure_workspace(args.workspace)
    repo = canonical_queue_repo(workspace, args.repo)
    with workspace_lock(workspace):
        queue_path, queue = load_queue(workspace)
        item = find_queue_item(queue, args.idempotency_key)
        if item.get("repo") != repo:
            raise MemoryCtlError(f"Queue item belongs to {item.get('repo')}, not {repo}")
        if item.get("status") not in {"open", "deferred"}:
            raise MemoryCtlError("Only open or deferred historical items can be dismissed")
        history = item.setdefault("status_history", [])
        if not isinstance(history, list):
            raise MemoryCtlError("Invalid queue status_history")
        identity = queue_issue_identity(workspace, item)
        timestamp = utc_now().isoformat()
        # JSON round-trip retains all previous fields without sharing mutable values.
        previous = json.loads(json.dumps({k: v for k, v in item.items()
                                          if k != "status_history"}))
        history.append({
            "from_status": item["status"], "to_status": "rejected",
            "run_id": args.run_id, "at": timestamp, "evidence": args.evidence,
            "disposition": "user_waived_historical", "previous": previous,
        })
        item.update(status="rejected", disposition="user_waived_historical",
                    suppression_identity=identity, resolution_evidence=args.evidence,
                    dismissed_by_run_id=args.run_id, finished_at=timestamp,
                    owning_run_id=None, lease_expires_at=None)
        atomic_write_json(queue_path, queue)
    print(f"Dismissed {args.idempotency_key}; historical debt waived, not repaired")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Control bounded collection and validated memory proposals."
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    doctor = subparsers.add_parser("doctor", help="Check collector access and registry")
    doctor.add_argument("--workspace", type=Path, required=True)
    doctor.add_argument("--repo")
    doctor.set_defaults(func=command_doctor)

    inventory = subparsers.add_parser("inventory", help="Route two review candidates per active repository")
    inventory.add_argument("--workspace", type=Path, required=True)
    inventory.set_defaults(func=command_inventory, max_files=WORKER_FILES, max_chars=WORKER_CHARS,
                           repo=True, sections=True, quality_audit_files=1)

    collect = subparsers.add_parser("collect", help="Create a bounded LLM input packet")
    collect.add_argument("--repo", help="Restrict to one maintained repository and enable section review")
    collect.add_argument("--path", action="append", help="Restrict --repo to these registered paths")
    collect.add_argument("--sections", action="store_true", help="Read long files incrementally")
    collect.add_argument("--workspace", type=Path, required=True)
    collect.add_argument("--output", type=Path, required=True)
    collect.add_argument("--max-files", type=int, help="Default 24 centrally or 8 with --repo")
    collect.add_argument("--max-chars", type=int, help="Default 30000 centrally or 64000 with --repo")
    collect.add_argument(
        "--quality-audit-files",
        type=int,
        default=2,
        help="Reserve up to this many slots for unchanged legacy quality reviews",
    )
    collect.set_defaults(func=command_collect)

    validate = subparsers.add_parser("validate", help="Validate an LLM proposal")
    validate.add_argument("--workspace", type=Path, required=True)
    validate.add_argument("--packet", type=Path, required=True)
    validate.add_argument("--proposal", type=Path, required=True)
    validate.add_argument("--repo")
    validate.set_defaults(func=command_validate)

    apply = subparsers.add_parser("apply", help="Apply a validated proposal atomically")
    apply.add_argument("--workspace", type=Path, required=True)
    apply.add_argument("--packet", type=Path, required=True)
    apply.add_argument("--proposal", type=Path, required=True)
    apply.add_argument("--repo")
    apply.set_defaults(func=command_apply)

    queue_list = subparsers.add_parser("queue-list", help="List v2 queue items")
    queue_list.add_argument("--workspace", type=Path, required=True)
    queue_list.add_argument("--repo")
    queue_list.add_argument(
        "--status", choices=["open", "claimed", *sorted(QUEUE_TERMINAL_STATES)]
    )
    queue_list.set_defaults(func=command_queue_list)

    queue_claim = subparsers.add_parser("queue-claim", help="Claim one open item")
    queue_claim.add_argument("--workspace", type=Path, required=True)
    queue_claim.add_argument("--idempotency-key", required=True)
    queue_claim.add_argument("--repo", required=True)
    queue_claim.add_argument("--run-id", required=True)
    queue_claim.add_argument("--lease-minutes", type=int, default=120)
    queue_claim.set_defaults(func=command_queue_claim)

    queue_finish = subparsers.add_parser(
        "queue-finish", help="Resolve, defer, or reject a claimed item"
    )
    queue_finish.add_argument("--workspace", type=Path, required=True)
    queue_finish.add_argument("--idempotency-key", required=True)
    queue_finish.add_argument("--repo", required=True)
    queue_finish.add_argument("--run-id", required=True)
    queue_finish.add_argument("--status", choices=sorted(QUEUE_TERMINAL_STATES), required=True)
    queue_finish.add_argument("--evidence", required=True)
    queue_finish.add_argument("--permission-source")
    queue_finish.add_argument("--result-sha256", help="Verified version after an edit")
    queue_finish.set_defaults(func=command_queue_finish)

    queue_reopen = subparsers.add_parser(
        "queue-reopen", help="Reopen a deferred item after its dependency changes"
    )
    queue_reopen.add_argument("--workspace", type=Path, required=True)
    queue_reopen.add_argument("--idempotency-key", required=True)
    queue_reopen.add_argument("--repo", required=True)
    queue_reopen.add_argument("--run-id", required=True)
    queue_reopen.add_argument("--evidence", required=True)
    queue_reopen.set_defaults(func=command_queue_reopen)

    queue_dismiss = subparsers.add_parser(
        "queue-dismiss", help="Reject explicitly user-waived historical debt"
    )
    queue_dismiss.add_argument("--workspace", type=Path, required=True)
    queue_dismiss.add_argument("--key", "--idempotency-key", dest="idempotency_key", required=True)
    queue_dismiss.add_argument("--repo", required=True)
    queue_dismiss.add_argument("--run-id", required=True)
    queue_dismiss.add_argument("--evidence", required=True)
    queue_dismiss.set_defaults(func=command_queue_dismiss)
    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    if getattr(args, "max_files", None) is not None and args.max_files < 1:
        parser.error("--max-files must be positive")
    if getattr(args, "max_chars", None) is not None and args.max_chars < 1:
        parser.error("--max-chars must be positive")
    if hasattr(args, "quality_audit_files") and args.quality_audit_files < 0:
        parser.error("--quality-audit-files must be non-negative")
    if hasattr(args, "lease_minutes") and args.lease_minutes < 1:
        parser.error("--lease-minutes must be positive")
    try:
        return args.func(args)
    except (MemoryCtlError, ValueError, OSError, KeyError, TypeError) as exc:
        print(f"memoryctl: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
