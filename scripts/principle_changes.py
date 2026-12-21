"""Protect published guidance. Drafts live outside principles/ until approved."""
from __future__ import annotations

import hashlib
import re
from pathlib import Path
import memoryctl as ctl
from credential_checks import contains_credential

EDITIONS = "state/principle_editions.json"
SEAL = "<!-- Published editions checked by principle_library.py -->"


def editions(entries):
    return {e["meta"]["id"]: {"file": e["path"].name,
            "sha256": hashlib.sha256(e["text"].encode()).hexdigest()} for e in entries}


def check(workspace, entries, state=None):
    if state is None:
        from decision_memory import ledger
        state = ledger(workspace)
    latest = {}
    for run in state.get("runs", []):
        for key, doc in run.get("approved_change", {}).get("documents", {}).items():
            latest[key] = (run["run_id"], doc["after"])
    saved = ctl.read_json(workspace / EDITIONS, {})
    index = workspace / "principles/INDEX.md"
    if not (workspace / EDITIONS).exists() and index.is_file() and SEAL in index.read_text():
        raise ValueError("Missing principle editions. Restore the verified register before continuing.")
    current = editions(entries)
    for key, (run, expected) in latest.items():
        if current.get(key, {}).get("sha256") != hashlib.sha256(expected.encode()).hexdigest():
            raise ValueError(f"Check concurrent edits to {key} or resume-publication --run-id {run} "
                             "after an interrupted publication or removal")
    changed = [key for key in saved if any(saved[key].get(k) != current.get(key, {}).get(k)
               for k in ("file", "sha256"))]
    if changed:
        raise ValueError(f"Unapproved edit or removal {changed}. Restore the published version. "
                         "Show the exact change and obtain approval before applying it.")
    return saved


def seal(workspace, entries):
    current = editions(entries)
    for e in entries:
        if e.get("acknowledged"):
            current[e["meta"]["id"]]["acknowledged"] = e["acknowledged"]
    if not (workspace / EDITIONS).exists() or current != ctl.read_json(workspace / EDITIONS):
        ctl.atomic_write_json(workspace / EDITIONS, current)


def describe(workspace, state, proposal):
    """The approval binds the exact before/after pair, including affected evidence."""
    import principle_library as pl

    if contains_credential(proposal):
        raise ValueError("Possible credentials in proposal")
    old = {p["id"]: p for p in state["principles"]}
    new = {p["id"]: p for p in proposal.get("principles", [])}
    changed = {k: {"before": old[k], "after": v} for k, v in new.items()
               if k in old and old[k] != v}
    documents = proposal.get("documents", {})
    if not documents and not changed:
        return None
    entries = pl.entries_at(workspace, state)
    check(workspace, entries, state)
    revised = {**state, "principles": list({**old, **new}.values())}
    affected = {}
    names = set()
    for entry in entries:
        key = entry["meta"]["id"]
        draft = documents.get(key, entry["text"])
        updated = pl.parse(entry["path"], draft)
        if updated is None or updated["meta"]["id"] != key:
            raise ValueError("Keep published IDs. Retire by status and retain the original file.")
        if updated["meta"].get("evidence_digest") != entry["meta"].get("evidence_digest"):
            raise ValueError("Do not assign an evidence acknowledgement in a draft")
        for name in [key, *updated["meta"]["aliases"]]:
            if name in names:
                raise ValueError("Duplicate ID or alias")
            names.add(name)
        if key in documents or set(changed).intersection(entry["meta"]["ledger_ids"]):
            affected[key] = {"file": entry["path"].name, "before": entry["text"], "after": draft,
                             "before_evidence": entry["digest"],
                             "after_evidence": pl.fingerprint(pl.evidence_snapshot(updated, revised))}
    if set(documents) - affected.keys():
        raise ValueError("Unknown published document ID")
    delta = {"interpretations": changed, "documents": affected}
    return {**delta, "approval_code": pl.fingerprint(delta)[:16]}


def authorize(workspace, state, proposal):
    from decision_memory import explicit_user_source, full_source

    delta = describe(workspace, state, proposal)
    if not delta:
        if "approval" in proposal:
            raise ValueError("Approval has no matching change")
        return None
    ref = proposal.get("approval", {})
    if not ref.get("path") or not ref.get("line"):
        raise ValueError("Existing principle changes require explicit approval. Use describe-change first.")
    roots = ctl.read_json(workspace / "config/repos.json").get("dialog_roots", [])
    source = explicit_user_source(Path(ref["path"]), ref["line"], workspace.name, roots, workspace)
    code = delta["approval_code"]
    reply = full_source(source).strip()
    if (not re.fullmatch(r"(?:approve|approved|同意|批准)\s+" + code + r"[.!。！]?", reply, re.I)
            or not source.get("standalone") or source["origin"] == "automation"
            or any(r.get("approved_change", {}).get("source_id") == source["source_id"]
                   for r in state.get("runs", []))):
        raise ValueError("No unused explicit approval for this exact change")
    return {**delta, **{key: source[key] for key in ("source_id", "episode_id", "sha256", "line", "path")}}


def publish(workspace, state, delta, *, resume=False):
    """Complete an approved ledger transaction, even after interruption, without clobbering edits."""
    import principle_library as pl

    saved = ctl.read_json(workspace / EDITIONS, {})
    for key, doc in delta["documents"].items():
        path = pl.safe_path(workspace, "principles/" + doc["file"])
        if path.is_symlink() or path.read_text() not in (doc["before"], doc["after"]):
            raise ValueError("Concurrent edit in " + key)
        entry = pl.parse(path, doc["after"])
        # After commit, a new correction can arrive before recovery. Restore only
        # the approved text. The previous acknowledgement keeps new evidence blocked.
        if not resume and pl.fingerprint(pl.evidence_snapshot(entry, state)) != doc["after_evidence"]:
            raise ValueError("Stale approved evidence for " + key)
    for key, doc in delta["documents"].items():
        path = workspace / "principles" / doc["file"]
        if path.read_text() == doc["before"] and doc["before"] != doc["after"]:
            ctl.atomic_write_text(path, doc["after"])
        if path.read_text() != doc["after"]:
            raise ValueError("Concurrent edit in " + key)
        saved[key] = {**saved.get(key, {}), **editions([pl.parse(path)])[key]}
    ctl.atomic_write_json(workspace / EDITIONS, saved)
