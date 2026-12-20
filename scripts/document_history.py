"""Keep the path and version of a maintained note. Never reset a working tree."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys

import memoryctl as ctl
from repo_scope import owned_path

INDEX = "state/document_versions.json"


def _git(root, *args):
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True,
                          env={**os.environ, "GIT_NO_LAZY_FETCH": "1", "GIT_OPTIONAL_LOCKS": "0"},
                          timeout=20, check=False)


def target(workspace, name, relative):
    repo = next((r for r in ctl.load_registry(workspace)["repos"] if r["name"] == name), None)
    if not repo:
        raise ValueError("Unknown or observation-only project")
    root = Path(repo["root"])
    path = owned_path(root, Path(relative))
    if path is None or Path(relative).is_absolute() or path.relative_to(root).as_posix() != relative:
        raise ValueError("Expected an owned relative path")
    ctl.validate_target(relative)
    return root, path


def registered_note(workspace, name, path):
    """An explicit decision note in a nested Git repo is readable only for observation."""
    from fnmatch import fnmatchcase

    def matches(parts, pattern):
        if not pattern:
            return not parts
        if pattern[0] == "**":
            return any(matches(parts[i:], pattern[1:]) for i in range(len(parts) + 1))
        return bool(parts and fnmatchcase(parts[0], pattern[0]) and matches(parts[1:], pattern[1:]))

    repo = next((r for r in ctl.read_json(workspace / "config/repos.json")["repos"]
                 if r["name"] == name), None)
    if not repo:
        raise ValueError("Unregistered project")
    root = Path(repo["root"])
    rel = path.relative_to(root)
    patterns = repo.get("decision_patterns", repo.get("patterns", ["**/NOTES.md"]))
    if (".." in rel.parts or ".git" in rel.parts or path.resolve() != path
            or not any(matches(rel.parts, Path(p).parts) for p in patterns)
            or (owned_path(root, path) is None and rel.as_posix() not in patterns)):
        raise ValueError("Unregistered decision source")
    return root, rel.as_posix()


def _location(w, name, relative):
    try:
        return target(w, name, relative)[0]
    except (ValueError, ctl.MemoryCtlError):
        repos = ctl.read_json(w / "config/repos.json")["repos"]
        repo = next((r for r in repos if r["name"] == name), None)
        if not repo or Path(relative).is_absolute():
            raise ValueError("Not a registered document")
        root, _ = registered_note(w, name, Path(repo["root"]) / relative)
        return root


def _identity(name, relative, version):
    if not re.fullmatch("[0-9a-f]{64}", version):
        raise ValueError("Expected a complete SHA-256 hash")
    return ctl.sha256_bytes(ctl.canonical_json_bytes([name, relative, version]))


def recover(root, relative, version, locator):
    """The caller has checked project ownership. Verify every byte on each use."""
    if owned_path(root, Path(relative)) is None:
        raise ValueError("Document outside project scope")
    if "commit" in locator:
        commit = locator["commit"]
        if not re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", commit):
            raise ValueError("Require the full local commit ID")
        result = _git(root, "cat-file", "blob", f"{commit}:{relative}")
        if result.returncode:
            raise ValueError("Git version unavailable")
        data = result.stdout
    else:
        name = locator["copy"]
        copy = owned_path(root, Path(name))
        if (copy is None or Path(name).is_absolute() or copy.suffix != ".bak"
                or not copy.is_file() or copy.stat().st_mode & 0o077
                or _git(root, "check-ignore", "-q", "--", name).returncode):
            raise ValueError("Expected a private, ignored recovery file in the same project")
        data = copy.read_bytes()
    if ctl.sha256_bytes(data) != version:
        raise ValueError("Recovery version changed")
    return data


def remember(workspace, name, relative, version, locator):
    root = _location(workspace, name, relative)
    key = _identity(name, relative, version)
    recover(root, relative, version, locator)
    with ctl.workspace_lock(workspace):
        locators = ctl.read_json(workspace / INDEX, {})
        if locators.get(key) != locator:
            locators[key] = locator
            ctl.atomic_write_json(workspace / INDEX, locators)


def original(workspace, name, relative, version):
    key = _identity(name, relative, version)
    root = _location(workspace, name, relative)
    locator = ctl.read_json(workspace / INDEX, {}).get(key)
    if not locator:
        raise ValueError("No saved locator for this document version")
    return recover(root, relative, version, locator)


def evidence(workspace, source, quote):
    """A preserved excerpt proves less than access to the original file."""
    name, version = source["repo"], source["sha256"]
    current = ""
    try:
        path = Path(source["path"])
        _, relative = registered_note(workspace, name, path)
        if path.is_file():
            data = path.read_bytes()
            current = data.decode(errors="replace")
            if ctl.sha256_bytes(data) == version and quote in current:
                return "current"
        if quote in original(workspace, name, relative, version).decode(errors="replace"):
            return "historical"
    except (StopIteration, OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        pass
    return "excerpt_only" if quote and quote in current else "unavailable"


def protect(w, name, relative, version):
    root, path = target(w, name, relative)
    if Path.cwd().resolve() != root.resolve():
        raise ValueError("Run protect from the owning project root")
    key = _identity(name, relative, version)
    data = path.read_bytes()
    if ctl.sha256_bytes(data) != version:
        raise ValueError("Concurrent edit before backup")
    locator = ctl.read_json(w / INDEX, {}).get(key)
    if locator:
        recover(root, relative, version, locator)
    else:
        head = _git(root, "rev-parse", "HEAD")
        if _git(root, "rev-parse", "--show-toplevel").stdout.strip() != os.fsencode(root):
            raise ValueError("The registered project must own its checkout")
        locator = {"commit": head.stdout.decode().strip()}
        try:
            recover(root, relative, version, locator)
        except ValueError:
            directory = owned_path(root, Path(".project-memory-recovery"))
            if directory is None:
                raise ValueError("Unsafe recovery directory")
            directory.mkdir(mode=0o700, exist_ok=True)
            if directory.stat().st_mode & 0o077:
                raise ValueError("Recovery directory must be private")
            ignore = directory / ".gitignore"
            if not ignore.exists() and not ignore.is_symlink():
                ctl.atomic_write_text(ignore, "*\n")
            dest = directory / (key + ".bak")
            locator = {"copy": dest.relative_to(root).as_posix()}
            if _git(root, "check-ignore", "-q", "--", locator["copy"]).returncode:
                raise ValueError("Recovery path must be ignored and untracked")
            if not dest.exists():
                fd = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, "wb") as out:
                    out.write(data)
                    out.flush()
                    os.fsync(out.fileno())
        remember(w, name, relative, version, locator)
    if path.read_bytes() != data:
        raise ValueError("Concurrent edit during backup")
    return {"before_sha256": version, **locator}


def verify(w, name, relative, version):
    _, path = target(w, name, relative)
    old = original(w, name, relative, version).decode(errors="replace")
    new = path.read_bytes()
    current = new.decode(errors="replace")
    lost, checked = [], 0
    for event in ctl.read_json(w / "state/decision_memory_v1.json", {"events": []})["events"]:
        for item in event["evidence"]:
            source = item["source"]
            if (source.get("repo") == name and source["path"] == str(path)
                    and item["quote"] in old):
                checked += 1
                if item["quote"] not in current:
                    lost.append(event["id"])
    if path.read_bytes() != new:
        raise ValueError("Concurrent edit during verification")
    if lost:
        raise ValueError(f"Lost cited passages for {sorted(set(lost))}")
    return {"before_sha256": version, "after_sha256": ctl.sha256_bytes(new),
            "preserved_excerpts": checked, "semantic_review_required": True}


def evidence_report(w, source_id):
    """Resolve only the cited version. Return pointers and status, not document bodies."""
    from decision_memory import ledger
    result = []
    for event in ledger(w)["events"]:
        for item in event["evidence"]:
            source = item["source"]
            if item["source_id"] != source_id or source.get("kind") != "document":
                continue
            status = "remote_unchecked" if source.get("host") else evidence(w, source, item["quote"])
            row = dict(event=event["id"], status=status, path=source["path"], sha256=source["sha256"])
            if status == "historical":
                _, rel = registered_note(w, source["repo"], Path(source["path"]))
                key = _identity(source["repo"], rel, source["sha256"])
                row["locator"] = ctl.read_json(w / INDEX)[key]
            result.append(row)
    if not result:
        raise ValueError("No cited document with this source ID")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for command in ("protect", "verify", "check", "evidence"):
        p = commands.add_parser(command)
        p.add_argument("--workspace", type=Path, required=True)
        for name in (("source-id",) if command == "evidence" else ("repo", "path", "sha256")):
            p.add_argument("--" + name, required=True)
    args = parser.parse_args()
    w = args.workspace.resolve()
    if args.command == "evidence":
        result = evidence_report(w, args.source_id)
    elif args.command == "check":
        _, path = target(w, args.repo, args.path)
        if ctl.sha256_bytes(path.read_bytes()) != args.sha256:
            raise ValueError("Concurrent edit before replacement")
        original(w, args.repo, args.path, args.sha256)
        result = {"unchanged": True}
    else:
        fn = protect if args.command == "protect" else verify
        result = fn(w, args.repo, args.path, args.sha256)
    print(json.dumps(result))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, RuntimeError, subprocess.SubprocessError) as exc:
        sys.exit(str(exc))
