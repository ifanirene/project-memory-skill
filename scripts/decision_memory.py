#!/usr/bin/env python3
"""Collect and validate personal decision evidence, separately from doc upkeep.

Inputs: config/repos.json, configured Codex/Claude Code sessions and maintained notes.
Outputs: bounded pointer/excerpt packets; one atomic decision ledger; Markdown views.
Parameters: source and session limits bound semantic review, not proof of coverage.
Dependencies: Python 3.10+ standard library; sibling memoryctl.py; SSH for remote readers.
Example: python decision_memory.py collect --workspace hub --output hub/runs/new/packet.json
"""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import re
import shlex
import subprocess
import sys
import uuid

from credential_checks import CREDENTIAL, contains_credential
from memoryctl import atomic_write_json, atomic_write_text, workspace_lock
from memoryctl import discover_files
from session_formats import session_header, messages
from sections import sections
from decision_history import (
    refresh_axiom_health, retain_principle_history, validate_event_relations,
)

LEDGER = "state/decision_memory_v1.json"
SCHEMA = 1


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def now():
    return datetime.now(timezone.utc).isoformat()


def read(path, default=None):
    return json.loads(path.read_text()) if path.exists() else default


def ledger(workspace):
    return read(workspace / LEDGER, {
        "schema_version": SCHEMA, "reviews": {}, "scans": {}, "events": [],
        "principles": [], "runs": [],
    })


def clean_user(text):
    """Remove injected context; never interpret it as the person's own words."""
    for tag in ("in-app-browser-context", "recommended_plugins", "environment_context",
                "skill", "external_codex_apps_open_page"):
        text = re.sub(rf"<{tag}\b[^>]*>[\s\S]*?</{tag}>", "", text)
    # The selected response is assistant prose. Preserve only the person's comments.
    comments = []
    if text.startswith("# Response annotations:"):
        try:
            raw = text.split("<response-annotations>", 1)[1].split("</response-annotations>", 1)[0]
            comments = [x["annotation"] for x in json.loads(raw) if isinstance(x.get("annotation"), str)]
            text = text.split("</response-annotations>", 1)[1]
        except (ValueError, IndexError, TypeError, AttributeError):
            return ""
    for separator in ("## My request:", "## My request for Codex:"):
        if separator in text:
            text = text.split(separator, 1)[1]
    text = "\n".join([*comments, text]).strip()
    if text.startswith(("# AGENTS.md instructions", "<environment_context>",
                        "<recommended_plugins>", "<turn_aborted>",
                        "<codex_internal_context", "<subagent_notification",
                        "<skill>", "<external_codex_apps_")):
        return ""
    if text.startswith("<send_user_message_question_reply>"):
        try:
            body = text.split(">", 1)[1].rsplit("<", 1)[0]
            # Questions/options are assistant text; only answers are human evidence.
            text = "\n".join(str(x["answer"]) for x in json.loads(body))
        except (ValueError, KeyError, TypeError, AttributeError):
            return ""
    if re.search(r"(?i)(api.?key|password|access.?token|secret)", text) and re.search(
        r"[A-Za-z0-9_+/.=-]{20,}", text
    ):
        return ""  # Do not persist credential-bearing source excerpts.
    return "" if CREDENTIAL.search(text) else text


def session_records(path, repo, *, info=None, single_reply=False):
    """Keep one descriptor per completed message. Automation gets no text."""
    header = session_header(path)
    rows, counts = messages(path, header, digest, clean_context, context=True, single_reply=single_reply)
    if info is not None:
        info.update(counts)
    records = []
    for i, row in enumerate(rows):
        if row.get("completion") != "complete":
            continue
        text = row.pop("text")
        row.pop("role")
        records.append({**row, "repo": repo, "kind": "user_message", "path": str(path),
                        "episode_id": header["id"], "provider": header["provider"],
                        "origin": row.get("origin", "human_or_unverified"),
                        "context_digest": digest([m["sha256"] for m in rows[max(i-2, 0):i+3]]),
                        "text_digest": digest(text),
                        "excerpt": text[:900], "excerpt_truncated": len(text) > 900})
    return records


def _session_paths(roots):
    for root in roots:
        for path in Path(root).rglob("*.jsonl*"):
            if (path.name.endswith((".jsonl", ".jsonl.zst")) and "subagents" not in path.parts
                    and not path.name.startswith("agent-") and not path.is_symlink() and path.is_file()):
                yield path


def _scoped(path, roots):
    path = Path(path).absolute()
    if (path.resolve() != path or "subagents" in path.parts or path.name.startswith("agent-")
            or not path.name.endswith((".jsonl", ".jsonl.zst"))
            or roots and not any(path.is_relative_to(root) for root in map(Path, roots))):
        raise ValueError("Source session outside configured roots")
    return path


def explicit_user_source(path, line, repo, session_roots, cwd):
    """Accept one completed local answer, including an explicit reply to a scheduled question."""
    if not session_roots:
        raise ValueError("No configured session roots")
    path = _scoped(path, session_roots)
    if not path.exists() and path.suffix == ".jsonl":
        path = _scoped(path.with_suffix(".jsonl.zst"), session_roots)
    for item in session_records(path, repo, single_reply=True):
        if (item["line"] == line and item["origin"] != "automation"
                and item.get("cwd") == str(cwd)):
            return {**item, "session_roots": list(map(str, session_roots)), "single_reply": True}
    raise ValueError("No eligible completed user reply at requested location")


def _candidates(path, roots, episode):
    yield path
    if path.suffix == ".zst":
        yield path.with_suffix("")
    else:
        yield path.with_suffix(".jsonl.zst")
    # Native Codex and Claude names include the episode. Try these first.
    files = sorted(_session_paths(roots), key=lambda p: episode not in p.name)
    yield from files


def _dialogue(source, *, context=False, include_unfinished=False):
    roots = source.get("session_roots", [])
    original = Path(source["path"]).absolute()
    if not roots:
        for parent in original.parents:
            if parent.name in ("sessions", "archived_sessions"):
                roots = [parent.parent / name for name in ("sessions", "archived_sessions")]
                break
    error = "Source session missing or changed"
    seen = set()
    for path in _candidates(original, roots, source["episode_id"]):
        if roots and not any(path.is_relative_to(root) for root in roots):
            continue
        if path in seen or not path.is_file():
            continue
        seen.add(path)
        _scoped(path, roots)
        try:
            header = session_header(path)
        except (OSError, ValueError):
            if path == original:
                raise
            continue
        if (header.get("id") != source["episode_id"]
                or header.get("provider") != source.get("provider", "codex")):
            if path == original:
                error = "Source session ID changed"
            continue
        rows, _ = messages(path, header, digest, clean_context, context=context,
                           single_reply=source.get("single_reply", False))
        matches = [m for m in rows if m["role"] == "user" and m["sha256"] == source["sha256"]
                   and m.get("origin") != "automation" and m["source_id"] == source["source_id"]
                   and (not source.get("cwd") or m.get("cwd") == source["cwd"])
                   and (not source.get("turn_id") or m.get("turn_id") == source["turn_id"])]
        if len(matches) > 1:
            matches = [m for m in matches if m["line"] == source["line"]]
            if len(matches) != 1:
                raise ValueError("Ambiguous source row identity")
        if matches:
            target = matches[0]
            scope = source.get("evidence_scope")
            if scope and not all(_belongs(row.get("cwd"), scope) for row in (header, target)):
                raise ValueError("Source session outside registered project")
            if target["completion"] != "complete" and not include_unfinished:
                raise ValueError("Source turn " + target["completion"])
            if context:
                target["launch_cwd"] = header.get("cwd")
            return path, target, rows
        if path == original:
            error = "Source row changed or author not eligible"
    raise ValueError(f"{error}: {original}")


def recover_session_path(source):
    return _dialogue(source)[0]


SECTION_LIMIT = 24000
SIGNAL = re.compile(r"(?i)\b(?:X\d{2,}|correct(?:ed|ion)?|supersed\w*|reject\w*|"
                    r"withdr\w*|overrid\w*|instead|trade[- ]?off|stop|retract\w*)\b|纠正|应当|改为|撤回")


def _section(text, progress):
    if len(text) <= SECTION_LIMIT:
        return None
    parts = sections(text, SECTION_LIMIT)
    if progress != [part["sha256"] for part in parts[:len(progress)]] or len(progress) >= len(parts):
        raise ValueError("Section history does not match this document version")
    return {**parts[len(progress)], "count": len(parts)}


def document_record(path, repo, root, state=None):
    data = path.read_bytes()
    content = data.decode(errors="replace")
    if CREDENTIAL.search(content):
        raise ValueError("Possible credentials in note")
    sha = hashlib.sha256(data).hexdigest()
    sid = "doc-" + digest([repo, str(path.relative_to(root)), sha])[:24]
    progress = (state or {}).get("section_progress", {}).get(sid, {})
    section = _section(content, progress.get("hashes", []))
    if section:
        content = content[section["start"]:section["end"]]
    prior = [e["id"] for e in (state or {}).get("events", [])
             if any(i["source"]["path"] == str(path) and i["quote"] in content for i in e["evidence"])]
    return {
        "source_id": sid, "repo": repo, "kind": "document", "path": str(path), "sha256": sha,
        "timestamp": datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).isoformat(),
        "episode_id": "unattributed-document:" + str(path),
        "origin": "authorship_unverified", "excerpt": content[:4000],
        "excerpt_truncated": len(content) > 4000, "priority": bool(SIGNAL.search(content)),
        **({"section": section} if section else {}),
        **({"prior_event_ids": prior} if prior else {}),
    }


def _documents(repo):
    root = Path(repo["root"]).resolve()
    patterns = repo.get("decision_patterns", repo.get("patterns", ["**/NOTES.md"]))
    paths = set(discover_files({**repo, "patterns": patterns}))
    # A personal register may explicitly name one nested note. A glob never opts in.
    for value in patterns:
        if not re.search(r"[*?\[]", value):
            path = root / value
            if (path.resolve() == path and path.is_relative_to(root)
                    and ".git" not in path.parts and path.is_file()):
                paths.add(path)
    return sorted(paths)


def _catalog(session_roots):
    """Inspect headers once for all projects. Distinct containers may have different tails."""
    entries, health = [], []
    for root in session_roots:
        check = {"root": str(root), "status": "available", "unclassified_sessions": 0,
                 "unreadable_sessions": 0, "sdk_sessions_excluded": 0, "exec_sessions_excluded": 0}
        health.append(check)
        if not Path(root).is_dir() or Path(root).is_symlink():
            check["status"] = "unavailable"
            continue
        for path in _session_paths([root]):
            try:
                meta = session_header(path)
                if meta.get("source") == "exec":
                    check["exec_sessions_excluded"] += 1
                    continue
                if not meta.get("id") or not meta.get("cwd"):
                    check["unclassified_sessions"] += 1
                    continue
                if meta.get("sdk"):
                    check["sdk_sessions_excluded"] += 1
                    continue
                if isinstance(meta.get("source"), dict) or meta.get("thread_source") == "agent_created_thread":
                    continue
                stamp = path.stat()
                entries.append((path, [stamp.st_size, stamp.st_mtime_ns], meta))
            except (OSError, ValueError):
                check["unreadable_sessions"] += 1
                check["status"] = "partial"
    return entries, health


def _belongs(cwd, repo, *, remote=False):
    if not isinstance(cwd, str):
        return False
    path = Path(cwd)
    if not path.is_absolute() or ".." in path.parts:
        return False
    roots = [repo["root"], *repo.get("cwd_aliases", [])]
    exact = repo.get("exact_cwd", False)
    if not isinstance(exact, bool):
        raise ValueError("exact_cwd must be a boolean")
    if exact:
        return any(path == Path(root) for root in roots)
    # Remote paths are resolved by the reader on their own filesystem.
    return any(path.is_relative_to(root) and (remote or path.resolve().is_relative_to(Path(root).resolve()))
               for root in roots)


def _choose(pending, attempts, limit):
    selected, counts = [], Counter()
    while pending and len(selected) < limit:
        # Rotate attempts. Alternate older and newer containers within each provider.
        def rank(item):
            path, signature, meta = item
            seen = counts[meta["provider"]]
            return seen, attempts.get(str(path), ""), signature[1] * (1 if seen % 2 else -1), path
        best = min(pending, key=rank)
        pending.remove(best)
        selected.append(best)
        counts[best[2]["provider"]] += 1
    return selected


def inventory_repo(repo, session_roots, state, session_limit, *, catalog=None):
    root = Path(repo["root"]).resolve()
    if not root.is_dir():
        raise ValueError("Unavailable repository: " + str(root))
    records, scans, issues = {}, [], []
    paths = _documents(repo)
    for path in paths:
        try:
            source = document_record(path, repo["name"], root, state)
        except (OSError, ValueError) as exc:
            issues.append({"path": str(path), "reason": str(exc)})
            continue
        if source["source_id"] not in state["reviews"]:
            records[source["source_id"]] = source
    remaining_docs = len(records)
    entries, health = catalog if catalog is not None else _catalog(session_roots)
    entries = [item for item in entries if _belongs(item[2]["cwd"], repo)]
    pending = [item for item in entries if state["scans"].get(str(item[0])) != item[1]]
    chosen = _choose(pending, state.get("scan_attempts", {}), session_limit)
    counts, bad, failed = Counter(), set(), []
    for path, signature, meta in chosen:
        try:
            info = {}
            found = session_records(path, repo["name"], info=info)
            counts.update(info)
            if info.get("malformed"):
                raise ValueError("Malformed history row")
            ids = []
            for record in found:
                if record["origin"] == "automation" or not _belongs(record["cwd"], repo):
                    continue
                sid = record["source_id"]
                ids.append(sid)
                if sid in state["reviews"]:
                    review = state["reviews"][sid] or {}
                    if review.get("text_digest", record["text_digest"]) != record["text_digest"]:
                        bad.add(sid)
                    continue
                record["session_roots"] = list(map(str, session_roots))
                other = records.setdefault(sid, record)
                if other["text_digest"] != record["text_digest"]:
                    bad.add(sid)
            scans.append({"path": str(path), "signature": signature, "source_ids": ids})
        except (OSError, ValueError) as exc:
            issues.append({"path": str(path), "reason": str(exc)})
            failed.append((path, signature, meta))
    for scan in scans:
        if bad.intersection(scan["source_ids"]):
            scan["incomplete"] = True
    for sid in bad:
        records.pop(sid, None)
        issues.append({"source_id": sid, "reason": "Divergent messages share one ID"})
    providers = {meta["provider"] for _, _, meta in entries}
    def count(items, provider):
        return sum(m["provider"] == provider for _, _, m in items)
    return list(records.values()), scans, {
        "repo": repo["name"], "documents_discovered": len(paths),
        "documents_pending": remaining_docs, "root_sessions_discovered": len(entries),
        "distinct_episodes": len({(m["provider"], m["id"]) for _, _, m in entries}),
        "sessions_scanned": len(scans), "sessions_not_scanned": len(pending) + len(failed),
        "status": "partial" if issues or any(h["status"] != "available" for h in health) else "available",
        "issues": issues, "turns": dict(counts), "dialog_roots": health,
        "dialog_providers": {provider: {
            "sessions_discovered": count(entries, provider),
            "sessions_scanned": count(chosen, provider) - count(failed, provider),
            "sessions_not_scanned": count(pending + failed, provider),
        } for provider in sorted(providers)},
    }


REMOTE_FIELDS = ("host", "remote_python", "remote_script")


def _absolute(value):
    return (isinstance(value, str) and Path(value).is_absolute() and ".." not in Path(value).parts
            and len(Path(value).parts) > 1 and not re.search(r"[\x00-\x1f]", value))


def _session_path(path, roots):
    return (_absolute(path) and path.endswith((".jsonl", ".jsonl.zst"))
            and "subagents" not in Path(path).parts and not Path(path).name.startswith("agent-")
            and any(Path(path).is_relative_to(root) for root in roots))


def _remote_endpoint(repo):
    host = repo["host"]
    if (not isinstance(host, str) or not re.fullmatch(r"(?:[\w.][\w.-]*@)?[\w][\w.-]*", host)
            or not all(_absolute(repo[k]) for k in ("python", "decision_script", "root"))
            or not isinstance(repo.get("cwd_aliases", []), list)
            or not all(map(_absolute, repo.get("cwd_aliases", [])))
            or not isinstance(repo.get("exact_cwd", False), bool)
            or not isinstance(repo.get("dialog_roots", []), list)
            or not all(map(_absolute, repo.get("dialog_roots", [])))):
        raise ValueError("Invalid remote reader registration")
    return dict(host=host, remote_python=repo["python"], remote_script=repo["decision_script"])


def registered_repo(cfg, source):
    """Match a unique registry row before using any routing information."""
    name = source["repo"]
    local = [r for r in cfg["repos"] if r["name"] == name]
    remote = [r for r in cfg.get("remote_repos", []) if r["name"] == name]
    if not isinstance(name, str) or not name.strip() or len(local) + len(remote) != 1:
        raise ValueError("Unregistered personal source or ambiguous project name")
    if local:
        if "host" in local[0] or any(k in source for k in REMOTE_FIELDS):
            raise ValueError("Unregistered personal source with remote metadata")
        return local[0]
    repo = remote[0]
    if any(source.get(k) != v for k, v in _remote_endpoint(repo).items()):
        raise ValueError("Remote reader differs from registry")
    if source["kind"] == "user_message":
        roots = repo["dialog_roots"]
        if (not roots
                or not isinstance(source.get("session_roots"), list)
                or sorted(source["session_roots"]) != sorted(roots)
                or not _session_path(source["path"], roots)
                or not _belongs(source["cwd"], repo, remote=True)):
            raise ValueError("Unregistered session or project")
    return repo


def _pointer(source):
    """Do not forward excerpts, neighboring turns, transport details or unrelated fields."""
    if source["kind"] == "document":
        pointer = {k: source[k] for k in ("kind", "path", "source_id", "sha256")}
        if section := source.get("section"):
            pointer["section"] = {k: section[k] for k in ("index", "count", "start", "end", "sha256")}
        return pointer
    keys = ("kind", "path", "source_id", "sha256", "episode_id", "provider", "line",
            "cwd", "turn_id", "session_roots", "evidence_scope")
    return {k: source[k] for k in keys if k in source}


def remote_message_text(source, registry):
    """Verify a completed turn with a fresh bounded read, never a stored excerpt."""
    repo = registered_repo(registry, source)
    if ("host" not in repo or source["kind"] != "user_message" or source.get("single_reply")
            or source.get("section") is not None or source["completion"] != "complete"
            or source["origin"] != "human_or_unverified"
            or source["provider"] not in ("codex", "claude_code")
            or not re.fullmatch(r"dialog-(?:claude-)?[0-9a-f]{24}", source["source_id"])
            or not re.fullmatch(r"[0-9a-f]{64}", source["sha256"])
            or not isinstance(source["episode_id"], str) or not source["episode_id"].strip()
            or type(source["line"]) is not int or source["line"] < 1
            or ("turn_id" in source and not isinstance(source["turn_id"], str))):
        raise ValueError("Invalid remote evidence pointer")
    scope = {k: repo[k] for k in ("root", "cwd_aliases", "exact_cwd") if k in repo}
    pointer = dict(_pointer(source), **_remote_endpoint(repo), evidence_scope=scope,
                   session_roots=repo["dialog_roots"])
    result = read_context(pointer, SECTION_LIMIT)
    if (result["turn_protocol"] != 2 or result["completion"] != "complete"
            or result["evidence_sha256"] != source["sha256"]
            or result["episode_id"] != source["episode_id"] or result["source_id"] != source["source_id"]
            or result["provider"] != source["provider"]
            or not _session_path(result["resolved_path"], repo["dialog_roots"])
            or not _belongs(result["launch_cwd"], repo, remote=True)):
        raise ValueError("Remote evidence identity or scope changed")
    target, = result["messages"]
    if (target["role"] != "user" or target["is_evidence"] is not True
            or target.get("origin", "human_or_unverified") != "human_or_unverified"
            or any(target.get(k) != source.get(k) for k in
                   ("completion", "cwd", "turn_id", "source_id", "sha256", "line"))
            or not isinstance(target["text"], str) or not 0 < len(target["text"]) <= SECTION_LIMIT):
        raise ValueError("Remote user turn changed or not eligible")
    return target["text"]


def full_source(source, *, registry=None):
    if source.get("host"):
        if source["kind"] != "document":
            if registry is None:
                raise ValueError("Use the registered bounded reader for remote messages")
            return remote_message_text(source, registry)
        command = [source["remote_python"], source["remote_script"],
                   "read-source", "--source-json", json.dumps(_pointer(source))]
        result = subprocess.run(
            ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", source["host"],
             shlex.join(command)], capture_output=True, text=True, timeout=60,
        )
        if result.returncode:
            raise ValueError("Remote source unavailable: " + source["path"])
        text = json.loads(result.stdout)["text"]
        if not isinstance(text, str) or len(text) > SECTION_LIMIT:
            raise ValueError("Remote reader returned an unbounded document")
    elif source["kind"] == "document":
        path = Path(source["path"])
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != source["sha256"]:
            raise ValueError("Source changed: " + str(path))
        text = data.decode(errors="replace")
    else:
        return _dialogue(source)[1]["text"]
    if CREDENTIAL.search(text):
        raise ValueError("Possible credentials in note")
    return text


def clean_context(text):
    """Omit injected context and common credential-bearing messages entirely."""
    return clean_user(text)


def read_context(source, max_chars=6000, *, include_unfinished=False):
    """Read two retained messages on either side; never certify understanding."""
    if not 1 <= max_chars <= 24000:
        raise ValueError("Context max_chars must be between 1 and 24000")
    if source["kind"] != "user_message":
        raise ValueError("read-context requires a user_message source; read documents directly")
    if source.get("host"):
        remote_source = _pointer(source)
        command = [source["remote_python"], source["remote_script"], "read-context",
                   "--source-json", json.dumps(remote_source), "--max-chars", str(max_chars)]
        result = subprocess.run(
            ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", source["host"],
             shlex.join(command)], capture_output=True, text=True, timeout=60,
        )
        if result.returncode:
            raise ValueError("Remote context unavailable: " + source["path"])
        context = json.loads(result.stdout)
        if contains_credential(context):
            raise ValueError("Possible credentials in remote context")
        return context
    path, target, rows = _dialogue(source, context=True, include_unfinished=include_unfinished)
    target_only = source.get("single_reply") or source.get("evidence_scope")
    items = [m for m in rows if m["text"] and (not target_only or m is target)]
    middle = items.index(target)
    messages = items[max(0, middle-2):middle+3]
    for message in messages:
        message["is_evidence"] = message is target and target["completion"] == "complete"
    # Reserve a share for each message so a long target cannot hide all alternatives.
    per_message = max_chars // len(messages)
    remaining = max_chars - per_message * len(messages)
    for message in messages:
        budget = per_message + (remaining if message is target else 0)
        message["text_truncated"] = len(message["text"]) > budget
        message["text"] = message["text"][:budget]
    return {"turn_protocol": 2, "provider": source.get("provider", "codex"),
            "launch_cwd": target["launch_cwd"],
            "source_id": source["source_id"], "episode_id": source["episode_id"],
            "resolved_path": str(path), "evidence_sha256": source["sha256"],
            "completion": target["completion"],
            "messages": messages, "max_chars": max_chars,
            "text_chars": sum(len(m["text"]) for m in messages),
            "context_truncated": any(m["text_truncated"] for m in messages),
            "notice": "Bounded context retrieval only; not proof of understanding or full coverage."}


def review_text(source, state=None):
    """Verify the entire document version. Restrict new evidence to the assigned range."""
    text = full_source(source)
    if source["kind"] != "document":
        return text
    section = source.get("section")
    if source.get("host"):
        # The remote read-source already verified the full file and sliced it once.
        if section:
            if state is not None:
                progress = state.get("section_progress", {}).get(source["source_id"], {})
                if section["index"] != 1 + len(progress.get("hashes", [])):
                    raise ValueError("Expected the next unreviewed section of this document")
            if (len(text) != section["end"] - section["start"]
                    or hashlib.sha256(text.encode()).hexdigest() != section["sha256"]):
                raise ValueError("Remote section changed")
        return text
    if state is not None:
        progress = state.get("section_progress", {}).get(source["source_id"], {})
        if section != _section(text, progress.get("hashes", [])):
            raise ValueError("Expected the next unreviewed section of this document")
    elif section:
        # read-source may be running on the remote reader without a local ledger.
        parts = sections(text, SECTION_LIMIT)
        if (not 1 <= section["index"] <= len(parts) or section["count"] != len(parts)
                or any(section[k] != parts[section["index"] - 1][k] for k in ("start", "end", "sha256"))):
            raise ValueError("Section changed")
    if section:
        text = text[section["start"]:section["end"]]
        if hashlib.sha256(text.encode()).hexdigest() != section["sha256"]:
            raise ValueError("Section changed")
    return text


def _pin(packet):
    # Tie the reviewed run ID to the issued scan list, sections, metadata and excerpts.
    # This detects drift between collection and review. Source identity is checked again.
    return digest({k: v for k, v in packet.items() if k != "run_id"})[:24]


def _check_scope(w, packet, proposal):
    cfg = read(w / "config/repos.json")
    if not cfg and not packet.get("registry_digest"):
        if any(any(k in s for k in REMOTE_FIELDS) for s in packet["sources"]):
            raise ValueError("Remote sources require a registered reader")
        return  # Legacy standalone packets lack a registry digest.
    if not cfg or packet.get("registry_digest", digest(cfg)) != digest(cfg):
        raise ValueError("Registry changed since collection")
    if not packet["run_id"].endswith("-" + _pin(packet)):
        raise ValueError("Collection packet changed or predates this reader. Recollect for review.")
    paths = {}
    deferred = {r["source_id"] for r in proposal["reviews"] if r["disposition"] == "deferred"}
    for s in packet["sources"]:
        path, name = Path(s["path"]), s["repo"]
        if (s.get("single_reply") and name == w.name and s["kind"] == "user_message"
                and not any(k in s for k in REMOTE_FIELDS)
                and len(packet["sources"]) == 1 and not packet["scans"] and s.get("cwd") == str(w)):
            repo = {"name": name, "root": str(w)}
        else:
            repo = registered_repo(cfg, s)
        if s["kind"] == "user_message":
            if s.get("host"):
                continue  # Remote roots and cwd were checked against the remote row.
            roots = cfg.get("dialog_roots", [])
            if (not roots or sorted(s["session_roots"]) != sorted(roots)
                    or not any(path.is_relative_to(r) for r in roots) or not _belongs(s["cwd"], repo)):
                raise ValueError("Unregistered session or project")
        elif s["kind"] == "document":
            root = Path(repo["root"])
            relative = path.relative_to(root)
            if ".." in relative.parts or s["source_id"] != "doc-" + digest(
                    [name, str(relative), s["sha256"]])[:24]:
                raise ValueError("Document identity changed")
            if s["source_id"] not in deferred and not s.get("host"):
                if name not in paths:
                    paths[name] = set(_documents(repo))
                if path not in paths[name]:
                    raise ValueError("Unregistered or unavailable document")
        else:
            raise ValueError("Unknown personal source kind")


def _record_reviews(state, packet, proposal, sources):
    run, when = packet["run_id"], packet.get("created_at", now())
    deferred = partial = 0
    for review in proposal["reviews"]:
        sid = review["source_id"]
        source = sources[sid]
        state.setdefault("source_attempts", {})[sid] = when
        if review["disposition"] == "deferred":
            deferred += 1
            state.setdefault("deferrals", {})[sid] = {
                "run_id": run, "reason": review["reason"], "context_digest": _input_digest(source),
                "retry_after": (datetime.now(timezone.utc) + timedelta(days=7)).isoformat()}
            continue
        state.get("deferrals", {}).pop(sid, None)
        row = {**review, "repo": source["repo"], "run_id": run}
        if source.get("text_digest"):
            row["text_digest"] = source["text_digest"]
        if section := source.get("section"):
            progress = state.setdefault("section_progress", {}).setdefault(sid, {
                "repo": source["repo"], "path": source["path"], "sha256": source["sha256"],
                "count": section["count"], "hashes": []})
            progress["hashes"].append(section["sha256"])
            if row["disposition"] == "signal":
                progress.setdefault("first_signal", row["reason"])
            if section["index"] < section["count"]:
                partial += 1
                continue
            row["sections_reviewed"] = section["count"]
            if "first_signal" in progress:
                row.update(disposition="signal", reason=progress["first_signal"])
            del state["section_progress"][sid]
        state["reviews"][sid] = row
    for scan in packet["scans"]:
        path = scan["path"]
        if scan.get("host"):
            path = scan["host"] + ":" + path
        state.setdefault("scan_attempts", {})[path] = when
        if not scan.get("incomplete") and all(sid in state["reviews"] for sid in scan["source_ids"]):
            state["scans"][path] = scan["signature"]
    state["runs"].append({"run_id": run, "at": now(), "coverage": packet["coverage"],
                          "attempted": len(sources), "deferred": deferred, "partial_documents": partial,
                          "completed_sources": len(sources) - deferred - partial,
                          "events_added": len(proposal.get("events", [])),
                          "remaining_discovered_sources": packet["remaining_discovered_sources"] + deferred + partial})


def _ledger_text(source, registry):
    """Never reconnect to an endpoint just because an old ledger named it."""
    if not any(k in source for k in REMOTE_FIELDS):
        if registry and source.get("kind") == "user_message" and not source.get("single_reply"):
            repo = registered_repo(registry, source)
            if repo.get("exact_cwd"):
                source = dict(source, evidence_scope=repo)
        return full_source(source)
    try:
        return remote_message_text(source, registry)
    except (KeyError, TypeError, AttributeError, RuntimeError) as exc:
        raise ValueError("Unverified remote evidence") from exc


def validate_events(packet, proposal, state=None, *, registry=None):
    if contains_credential(proposal):
        raise ValueError("Possible credentials in proposal")
    if packet.get("schema_version") != SCHEMA or proposal.get("schema_version") != SCHEMA:
        raise ValueError("Unsupported decision schema")
    sources = {s["source_id"]: s for s in packet["sources"]}
    if len(sources) != len(packet["sources"]):
        raise ValueError("Duplicate packet source")
    if state and sources.keys() & state["reviews"].keys():
        raise ValueError("Source already reviewed")
    if proposal.get("principles") or proposal.get("weekly"):
        raise ValueError("L1 cannot submit a principle or weekly interpretation")
    reviews = proposal.get("reviews", [])
    if len(reviews) != len(sources) or {r["source_id"] for r in reviews} != set(sources):
        raise ValueError("Review each packet source exactly once")
    deferred = {r["source_id"] for r in reviews if r.get("disposition") == "deferred"}
    texts = {key: (_ledger_text(s, registry) if s["kind"] == "user_message"
                   else review_text(s, state)) for key, s in sources.items() if key not in deferred}
    events = proposal.get("events", [])
    if len({e["id"] for e in events}) != len(events):
        raise ValueError("Duplicate event ID")
    required = ("context", "choice", "alternative", "reason", "tradeoff", "scope",
                "attribution", "uncertainty", "future_test")
    # A changed note can restate an old decision. Distinct judgments may still share a quote.
    def identity(e):
        refs = []
        for item in e["evidence"]:
            source = item.get("source") or sources[item["source_id"]]
            owner = source["path"] if source.get("kind") == "document" else item["source_id"]
            refs.append((owner, item["quote"]))
        return e["attribution"], e["choice"], e["scope"], tuple(sorted(refs))

    seen = {identity(e) for e in (state or {}).get("events", [])}
    used = set()
    for event in events:
        if any(not isinstance(event.get(k), str) or not event[k].strip() for k in required):
            raise ValueError("Decision event missing context, alternatives or limits")
        if event["attribution"] not in {"direct_user", "attributed_user", "agent_inference",
                                        "automation_operations"}:
            raise ValueError("Unknown attribution")
        evidence = event.get("evidence", [])
        if not evidence:
            raise ValueError("Event needs evidence")
        for item in evidence:
            sid, quote = item["source_id"], item["quote"]
            if sid in deferred:
                raise ValueError("Deferred source cannot be event evidence")
            if not 1 <= len(quote) <= 600 or quote not in texts.get(sid, ""):
                raise ValueError("Evidence quote absent from verified source")
            source = sources[sid]
            if event["attribution"] == "direct_user" and (
                source["kind"] != "user_message" or source["origin"] == "automation"
            ):
                raise ValueError("Nonhuman or unattributed source cannot be direct user evidence")
            if "source" in item:
                raise ValueError("Only the controller may attach a source")
            used.add(sid)
        key = identity(event)
        if key in seen:
            raise ValueError("Decision already recorded from this evidence")
        seen.add(key)
    for review in reviews:
        if review.get("disposition") not in {"signal", "no_signal", "deferred"}:
            raise ValueError("Unknown source disposition")
        if not review.get("reason"):
            raise ValueError("No-signal/deferred reviews need an explanation")
        if review["disposition"] == "signal" and review["source_id"] not in used:
            raise ValueError("Signal review has no event")
        if review["disposition"] != "signal" and review["source_id"] in used:
            raise ValueError("Event evidence contradicts review disposition")
    return sources


def validate_principles(state, principles, *, registry=None):
    if contains_credential(principles):
        raise ValueError("Possible credentials in proposed principles")
    events = {event["id"]: event for event in state["events"]}
    if len({p["id"] for p in principles}) != len(principles):
        raise ValueError("Duplicate principle ID")
    for principle in principles:
        for key in ("statement", "scope", "boundary", "predicted_choice", "cost",
                    "counterevidence_search", "review_rationale"):
            if not principle.get(key):
                raise ValueError("Principle missing " + key)
        status = principle.get("status")
        if status not in {"candidate", "reflection", "axiom", "retired"}:
            raise ValueError("Unknown principle status")
        refs = principle.get("support_event_ids", [])
        counters = principle.get("counter_event_ids", [])
        if not refs or len(set(refs)) != len(refs) or not set(refs + counters) <= set(events):
            raise ValueError("Invalid principle evidence IDs")
        if not any(events[k]["attribution"] in {"direct_user", "attributed_user"} for k in refs):
            raise ValueError("Operational feedback cannot be personal support")
        direct = [events[key] for key in refs if events[key]["attribution"] == "direct_user"]
        episodes = {item["source"]["episode_id"] for e in direct for item in e["evidence"]}
        if status == "reflection" and len(episodes) < 2:
            raise ValueError("Reflection needs two independent human episodes")
        if status == "axiom":
            dates = [datetime.fromisoformat(item["source"]["timestamp"].replace("Z", "+00:00"))
                     for e in direct for item in e["evidence"]]
            # Passage of time/no-change runs never count as confirmation.
            if len(episodes) < 3 or not dates or (max(dates) - min(dates)).days < 28:
                raise ValueError("Axiom needs three human episodes spanning 28 days")
            if counters and not principle.get("counterevidence_resolution"):
                raise ValueError("Axiom has unresolved counterevidence")
            if not principle.get("retrieval_tags"):
                raise ValueError("Axiom needs task retrieval tags")
            for event in [events[key] for key in dict.fromkeys(refs + counters)]:
                for item in event["evidence"]:
                    if ((item["source"].get("host") and event["attribution"] != "direct_user")
                            or item["quote"] not in _ledger_text(item["source"], registry)):
                        raise ValueError("Axiom evidence is no longer recoverable")


def _view(path, lines):
    text = "\n".join(lines)
    if not path.exists() or path.read_text() != text:
        atomic_write_text(path, text)


def render(workspace, state):
    # Library documents are authored separately. Refresh only the derived index;
    # changed evidence must never silently acknowledge its own semantic review.
    from principle_library import sync_if_managed
    try:
        library = sync_if_managed(workspace, state)
        if library and library["needs_review"]:
            print("Working principles need evidence review: " + ", ".join(library["needs_review"]))
    except (ValueError, OSError) as exc:
        print(f"Working-principle index needs repair: {exc}", file=sys.stderr)
    working_index = workspace / "principles/INDEX.md"
    working_link = (["[Working principles for this task](../principles/INDEX.md) — "
                     "scoped L2 and borrowed guidance; L3 promotion is not required.", ""]
                    if working_index.is_file() else [])
    lines = ["# Personal decision evidence", "", "Generated from state/decision_memory_v1.json.", ""]
    children = {}
    for event in state["events"]:
        for previous in event.get("supersedes_event_ids", []):
            children.setdefault(previous, []).append(event["id"])
    for e in state["events"]:
        lines += [f"## {e['id']} — {e['choice']}", ""]
        for key in ("attribution", "context", "alternative", "reason", "tradeoff", "scope",
                    "uncertainty", "future_test"):
            lines += [f"- **{key}**: {e[key]}"]
        for item in e["evidence"]:
            s = item["source"]
            location = (s.get("host", "") + ":" if s.get("host") else "") + s["path"]
            lines += [f"- Evidence: `{location}` line {s.get('line', 'document')}; "
                      f"date {s.get('timestamp', 'not recorded')}; "
                      f"episode `{s['episode_id']}`; “{item['quote']}”"]
        if e.get("supersedes_event_ids"):
            lines += [f"- Supersedes: {', '.join(e['supersedes_event_ids'])}",
                      f"- Relation reason: {e['relation_reason']}"]
        successors = children.get(e["id"])
        if successors:
            lines += [f"- Superseded by: {', '.join(successors)} (historical evidence retained)"]
        lines.append("")
    _view(workspace / "observations/DECISIONS.md", lines)
    lines = ["# Personal judgment principles", "", "Candidates are interpretations, not endorsed identity.", ""] + working_link
    for p in state["principles"]:
        lines += [f"## {p['id']} [{p['status']}] {p['statement']}", ""]
        for key in ("scope", "predicted_choice", "cost", "boundary", "support_event_ids",
                    "counter_event_ids", "counterevidence_search", "counterevidence_resolution",
                    "review_rationale"):
            lines += [f"- **{key}**: {p.get(key, [])}"]
        for revision in state.get("principle_revisions", []):
            if revision['principle_id'] != p['id']:
                continue
            before = revision['before']
            after = revision['after']
            previous = f"{before['status']}: {before['statement']}" if before else "not previously retained"
            lines += [f"- History ({revision['kind']}, {revision['timestamp']}, run `{revision['run_id']}`): "
                      f"{previous} → {after['status']}: {after['statement']}; {revision['reason']}"]
        lines.append("")
    _view(workspace / "reflections/PERSONAL_JUDGMENT.md", lines)
    lines = ["# Axioms — task routing", "",
             "Derived from verified human decision episodes, not immutable traits.",
             "Current instructions and evidence take precedence. The JSON ledger is authoritative.", ""] + working_link
    for p in state["principles"]:
        if p["status"] == "axiom":
            lines += [f"## {p['id']}", "", p["statement"], "",
                      f"- Scope: {p['scope']}", f"- Cost: {p['cost']}",
                      f"- Boundary: {p['boundary']}",
                      f"- Evidence: {', '.join(p['support_event_ids'])}",
                      f"- Retrieval: {', '.join(p['retrieval_tags'])}", ""]
            if p.get("counter_event_ids"):
                lines += [f"- Counterevidence: {', '.join(p['counter_event_ids'])}",
                          f"- Resolution: {p.get('counterevidence_resolution', 'Not recorded')}"]
            health = state.get("principle_source_health", {}).get(p['id'], {})
            lines += [f"- Source health: {health.get('status', 'unchecked')}; "
                      f"checked at {health.get('checked_at', 'not recorded')}; "
                      f"last fully verified {health.get('last_verified_at') or 'not recorded'}."]
            for check in health.get('checks', []):
                if check['status'] != 'verified':
                    lines += [f"  - {check['event_id']}: {check['status']} — {check['detail']}"]
            if health.get('status') != 'verified':
                lines += ["  Retained quotes remain available; original context is not currently fully verified."]
            lines.append("")
    lines += ["[Decision evidence](../observations/DECISIONS.md) · "
              "[Reflections and candidates](../reflections/PERSONAL_JUDGMENT.md)", ""]
    if (workspace / "axioms/LEGACY_AXIOMS_2026-09-17.md").exists():
        lines += ["[Legacy axioms](LEGACY_AXIOMS_2026-09-17.md) are preserved as historical",
                  "operations/technical guidance with unresolved personal attribution.",
                  "They are not active personal axioms or independent confirmations.", ""]
    _view(workspace / "axioms/AXIOMS.md", lines)


def _input_digest(source):
    return source.get("context_digest") or source.get("section", {}).get("sha256") or source["sha256"]


def _pending(records, report, state):
    """Reserve attention for a correction/outcome and an older source in each active project."""
    eligible = []
    for record in records:
        key = record["source_id"]
        pause = state.get("deferrals", {}).get(key)
        if pause and pause["context_digest"] == _input_digest(record) and pause["retry_after"] > now():
            continue
        eligible.append(record)
    report["deferred_waiting"] = len(records) - len(eligible)
    report["oldest_pending"] = min((s["timestamp"] for s in records if s.get("timestamp")), default=None)
    report["eligible"] = len(eligible)
    attempts = state.get("source_attempts", {})
    eligible.sort(key=lambda s: s.get("timestamp") or "", reverse=True)
    eligible.sort(key=lambda s: (not (s.get("priority") or SIGNAL.search(s["excerpt"])
                                      or s["source_id"] in state.get("section_progress", {})),
                                 attempts.get(s["source_id"], "")))
    if not eligible:
        return []
    first = eligible.pop(0)
    group = [first]
    if eligible:
        # Historical capacity also rotates when every source in a project is of one kind.
        older = min(eligible, key=lambda s: (s["kind"] == first["kind"], s.get("timestamp") or ""))
        group.append(older)
        eligible.remove(older)
    while eligible:
        next_item = next((s for s in eligible if s["kind"] != group[-1]["kind"]), eligible[0])
        group.append(next_item)
        eligible.remove(next_item)
    return group


def _remote_state(repo, state, config):
    """Only send the remote reader its own paths and progress, never local session paths."""
    allowed = {k for k, v in state["reviews"].items() if v.get("repo") == repo["name"]}
    allowed.update(i["source_id"] for e in state["events"] for i in e["evidence"]
                   if i["source"].get("repo") == repo["name"] and i["source"].get("host") == repo["host"])
    result = {"reviews": dict.fromkeys(allowed),
              "section_progress": {k: {"hashes": v["hashes"]}
                                   for k, v in state.get("section_progress", {}).items()
                                   if v["repo"] == repo["name"]}}
    # Older cursors had no host. Only reuse those paths when their owner is unambiguous.
    other = list(config.get("dialog_roots", []))
    for row in config.get("remote_repos", []):
        if row.get("host") != repo["host"]:
            other.extend(row.get("dialog_roots", []))
    prefix = repo["host"] + ":"
    for key in ("scans", "scan_attempts"):
        result[key] = {}
        for stored, value in state.get(key, {}).items():
            path = stored.removeprefix(prefix)
            if (_session_path(path, repo.get("dialog_roots", []))
                    and (stored != path or not _session_path(path, other))):
                if stored != path or path not in result[key]:
                    result[key][path] = value
    return result


def collect(args):
    w = args.workspace.resolve()
    state = ledger(w)
    config = read(w / "config/repos.json")
    if not config or not config.get("repos"):
        raise ValueError("Missing memory workspace or empty registry")
    if args.max_sources < 1 or args.session_limit < 0:
        raise ValueError("Invalid intake limits")
    requested = getattr(args, "source_id", None) or []
    if len(requested) > args.max_sources:
        raise ValueError("Requested source IDs exceed --max-sources")
    wanted = set(requested)
    if len(wanted) != len(requested) or any(not sid.strip() for sid in requested):
        raise ValueError("Use distinct, nonempty --source-id values")
    groups, scans, coverage = [], [], []
    catalog = None
    repos = config["repos"] + config.get("remote_repos", [])
    if len({r["name"] for r in repos}) != len(repos):
        raise ValueError("Ambiguous project name in registry")
    for repo in repos:
        if args.repo and repo["name"] not in args.repo:
            continue
        try:
            if repo in config.get("remote_repos", []):
                endpoint = _remote_endpoint(repo)
                command = [repo["python"], repo["decision_script"], "remote-export",
                           "--repo-json", json.dumps(repo), "--session-limit", str(args.session_limit),
                           "--state-stdin"]
                result = subprocess.run(
                    ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", repo["host"],
                     shlex.join(command)], text=True, capture_output=True, timeout=60,
                    input=json.dumps(_remote_state(repo, state, config)),
                )
                if result.returncode:
                    raise ValueError("Remote export failed")
                data = json.loads(result.stdout)
                if contains_credential(data):
                    raise ValueError("Possible credentials in remote export")
                records, remote_scans, report = data["records"], data["scans"], data["coverage"]
                if data.get("turn_protocol") != 2:
                    report.update(status="partial", reason="Legacy exporter cannot verify turn completion")
                    records = [s for s in records if s["kind"] == "document"]
                    remote_scans = []
                if (report["repo"] != repo["name"] or any(
                        not _session_path(scan["path"], repo.get("dialog_roots", []))
                        for scan in remote_scans)):
                    raise ValueError("Remote inventory outside registered project")
                for s in records:
                    if s["repo"] != repo["name"] or any(k in s for k in REMOTE_FIELDS):
                        raise ValueError("Remote source origin differs from the requested project")
                    s.update(endpoint)
                    registered_repo(config, s)
                records = [s for s in records if s["source_id"] not in state["reviews"]]
                new_scans = [dict(scan, host=repo["host"]) for scan in remote_scans]
            else:
                if "host" in repo:
                    raise ValueError("Register remote readers under remote_repos")
                if catalog is None:
                    catalog = _catalog(config.get("dialog_roots", [])) if args.session_limit else ([], [])
                records, new_scans, report = inventory_repo(
                    repo, config.get("dialog_roots", []), state, args.session_limit, catalog=catalog)
                if not args.session_limit:
                    report.update(status="partial", reason="Dialogue discovery not requested")
            groups.append(_pending(records, report, state))
            scans.extend(new_scans)
            coverage.append(report)
        except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
            coverage.append({"repo": repo["name"], "status": "unavailable", "reason": str(exc)})
    # Select only after normal inventory, eligibility and deferral checks. Keep every
    # scan's original ID list so a partial review cannot consume the whole session.
    eligible = {s["source_id"] for group in groups for s in group}
    matches = {}
    if wanted:
        for group in groups:
            for source in group:
                sid = source["source_id"]
                if sid in wanted:
                    if sid in matches:
                        raise ValueError("Ambiguous source ID. Narrow the project scope with --repo")
                    matches[sid] = source
        if wanted - matches.keys():
            raise ValueError("Requested source IDs not eligible in this scan: " +
                             ", ".join(sorted(wanted - matches.keys())))
    selected = [matches[sid] for sid in requested]
    seen = set()
    while not wanted and any(groups) and len(selected) < args.max_sources:
        for group in groups:
            if group and len(selected) < args.max_sources:
                source = group.pop(0)
                if source["source_id"] not in seen:
                    selected.append(source)
                    seen.add(source["source_id"])
    waiting = sum(r.get("deferred_waiting", 0) for r in coverage)
    for report in coverage:
        report["selected"] = sum(s["repo"] == report["repo"] for s in selected)
    packet = {"schema_version": SCHEMA, "registry_digest": digest(config), "run_id": now().replace(":", "-") + "-" + uuid.uuid4().hex[:6],
              "state_digest": digest(state), "sources": selected, "scans": scans,
              "coverage": coverage, "remaining_discovered_sources": len(eligible) - len(selected) + waiting,
              "deferred_waiting": waiting, "selected_count": len(selected),
              "created_at": now()}
    packet["run_id"] += "-" + _pin(packet)
    output = args.output.resolve()
    with workspace_lock(w):
        if (not output.is_relative_to(w / "runs") or output.exists()
                or args.output.is_symlink() or output.suffix != ".json"):
            raise ValueError("Use a new JSON packet path in runs/")
        atomic_write_json(output, packet)
    print(json.dumps({k: packet[k] for k in ("run_id", "coverage", "remaining_discovered_sources")}, indent=2))
    print(f"Wrote {len(selected)} sources to {output}")


def monthly_reply(args):
    """Pass one explicit completed answer to L1. Do not register the hub for general intake."""
    w = args.workspace.resolve()
    config = read(w / "config/repos.json")
    output = args.output.resolve()
    if not output.is_relative_to(w / "runs") or output.exists():
        raise ValueError("Use a new packet path in runs/")
    source = explicit_user_source(args.path, args.line, w.name, config["dialog_roots"], w)
    if source["sha256"] != args.sha256 or source["episode_id"] != args.episode:
        raise ValueError("The supplied reply pointer changed")
    with workspace_lock(w):
        state = ledger(w)
        if source["source_id"] in state["reviews"]:
            raise ValueError("Already reviewed this reply")
        packet = dict(schema_version=SCHEMA, run_id=uuid.uuid4().hex, created_at=now(),
                      registry_digest=digest(config),
                      state_digest=digest(state), sources=[source], scans=[],
                      coverage=[{"repo": w.name, "status": "one_explicit_monthly_reply"}],
                      remaining_discovered_sources=0)
        packet["run_id"] += "-" + _pin(packet)
        if output.exists() or args.output.is_symlink():
            raise ValueError("Use a new packet path in runs/")
        atomic_write_json(output, packet)
    print("One completed reply selected. Verify the question and scope before L1 apply.")


def resume_publication(workspace, run_id):
    """Replay the latest committed approval, never a new draft or an old decision."""
    import principle_changes as changes
    with workspace_lock(workspace):
        state = ledger(workspace)
        last = next((r for r in reversed(state["runs"]) if r.get("approved_change")), None)
        if not last or last["run_id"] != run_id:
            raise ValueError("Expected the latest committed approval run ID")
        changes.publish(workspace, state, last["approved_change"], resume=True)
        render(workspace, state)


def apply(args):
    w = args.workspace.resolve()
    if not w.is_dir():
        raise ValueError("Missing memory workspace")
    proposal = read(args.proposal)
    if contains_credential(proposal):
        raise ValueError("Possible credentials in proposal")
    with workspace_lock(w):
        state = ledger(w)
        registry = read(w / "config/repos.json")
        approval = None
        if args.packet:
            packet = read(args.packet)
            if packet["state_digest"] != digest(state) or proposal.get("run_id") != packet["run_id"]:
                raise ValueError("Stale ledger snapshot or wrong run ID")
            _check_scope(w, packet, proposal)
            sources = validate_events(packet, proposal, state, registry=registry)
            existing = {e["id"] for e in state["events"]}
            validate_event_relations(state["events"] + proposal.get("events", []))
            retain_principle_history(state, [], packet["run_id"], now())
            for event in proposal.get("events", []):
                if event["id"] in existing:
                    raise ValueError("Event ID already exists")
                for item in event["evidence"]:
                    item["source"] = {k: v for k, v in sources[item["source_id"]].items()
                                      if k not in {"excerpt", "excerpt_truncated", "priority",
                                                   "context_digest", "text_digest", "prior_event_ids"}}
                state["events"].append(event)
            _record_reviews(state, packet, proposal, sources)
        else:
            if proposal.get("state_digest") != digest(state):
                raise ValueError("Stale reflection snapshot")
            import principle_changes as changes
            from weekly_review import prepare, verify_new_support
            principles = proposal.get("principles", [])
            validate_principles(state, principles, registry=registry)
            validate_event_relations(state["events"])
            verify_new_support(w, state, principles)
            approval = changes.authorize(w, state, proposal)
            run = {"run_id": proposal["run_id"], "at": now(), "kind": "reflection"}
            if approval:
                run["approved_change"] = approval
            if "weekly" in proposal:
                prepare(w, state, run, proposal["weekly"], args.validate_only)
            merged = {p["id"]: p for p in state["principles"]}
            updates = [p for p in principles if merged.get(p["id"]) != p]
            retain_principle_history(state, updates, run["run_id"], run["at"])
            merged.update({p["id"]: p for p in updates})
            state["principles"] = list(merged.values())
            state["runs"].append(run)
        refresh_axiom_health(state, lambda source: _ledger_text(source, registry), now())
        if not args.validate_only:
            atomic_write_json(w / LEDGER, state)  # sole authoritative transaction
            if approval:
                changes.publish(w, state, approval)
            render(w, state)  # repairable views; never use views as independent evidence
    print("VALID" if args.validate_only else "APPLIED; ledger committed and views regenerated")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("collect")
    p.add_argument("--workspace", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--repo", action="append")
    p.add_argument("--source-id", action="append", help="Select an exact eligible ID in this scan (repeatable)")
    p.add_argument("--max-sources", type=int, default=24)
    p.add_argument("--session-limit", type=int, default=4)
    p = sub.add_parser("apply")
    p.add_argument("--workspace", type=Path, required=True)
    p.add_argument("--proposal", type=Path, required=True)
    p.add_argument("--packet", type=Path)
    p.add_argument("--validate-only", action="store_true")
    p = sub.add_parser("resume-publication")
    p.add_argument("--workspace", type=Path, required=True)
    p.add_argument("--run-id", required=True)
    p = sub.add_parser("describe-change")
    p.add_argument("--workspace", type=Path, required=True)
    p.add_argument("--proposal", type=Path, required=True)
    p = sub.add_parser("monthly-reply")
    p.add_argument("--workspace", type=Path, required=True)
    p.add_argument("--path", type=Path, required=True)
    p.add_argument("--line", type=int, required=True)
    p.add_argument("--sha256", required=True)
    p.add_argument("--episode", required=True)
    p.add_argument("--output", type=Path, required=True)
    p = sub.add_parser("render")
    p.add_argument("--workspace", type=Path, required=True)
    p = sub.add_parser("remote-export")
    p.add_argument("--repo-json", required=True)
    p.add_argument("--session-limit", type=int, default=4)
    p.add_argument("--state-stdin", action="store_true")
    p = sub.add_parser("read-source")
    p.add_argument("--source-json", required=True)
    p = sub.add_parser("read-context")
    p.add_argument("--source-json", required=True)
    p.add_argument("--max-chars", type=int, default=6000)
    args = parser.parse_args()
    if hasattr(args, "workspace") and not (args.workspace / "config/repos.json").is_file():
        raise ValueError("Missing memory workspace registry")
    if args.command == "resume-publication":
        resume_publication(args.workspace.resolve(), args.run_id)
    elif args.command == "monthly-reply":
        monthly_reply(args)
    elif args.command == "describe-change":
        import principle_changes as changes
        w = args.workspace.resolve()
        with workspace_lock(w):
            state, proposal = ledger(w), read(args.proposal)
            if proposal.get("state_digest") != digest(state):
                raise ValueError("Stale reflection snapshot")
            print(json.dumps(changes.describe(w, state, proposal), indent=2, ensure_ascii=False))
    elif args.command == "collect":
        collect(args)
    elif args.command == "apply":
        apply(args)
    elif args.command == "render":
        with workspace_lock(args.workspace):
            render(args.workspace, ledger(args.workspace))
    elif args.command == "remote-export":
        repo = json.loads(args.repo_json)
        state = json.load(sys.stdin) if args.state_stdin else {"reviews": {}, "scans": {}}
        records, scans, coverage = inventory_repo(
            repo, repo.get("dialog_roots", []), state, args.session_limit)
        print(json.dumps({"records": records, "scans": scans, "coverage": coverage, "turn_protocol": 2}))
    else:
        source = json.loads(args.source_json)
        if args.command == "read-context":
            # SSH invokes the same CLI with host removed to avoid recursive routing.
            print(json.dumps(read_context(source, args.max_chars)))
        else:
            source.pop("host", None)
            text = review_text(source)
            if source["kind"] == "document" and len(text) > SECTION_LIMIT:
                raise ValueError("Use the assigned section for a long document")
            print(json.dumps({"text": text}))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, RuntimeError, KeyError, TypeError) as exc:
        sys.exit(str(exc))
