"""Review the decisions a task could change. Findings are receipts, never new evidence."""
from __future__ import annotations

import json
from pathlib import Path
import re
import subprocess

import memoryctl as ctl
from credential_checks import contains_credential
from decision_memory import (_belongs, clean_context, digest, full_source,
                             registered_repo, remote_message_text)


def versions(state):
    """A later correction also puts the earlier choice back on the agenda."""
    events = {e["id"]: e for e in state["events"]}
    children = {}
    for key, e in events.items():
        for parent in e.get("supersedes_event_ids", []):
            children.setdefault(parent, []).append(key)
    hashes = {}

    def version(key):
        if key not in hashes:
            hashes[key] = digest([events[key], sorted(version(k) for k in children.get(key, []))])
        return hashes[key]

    return {k: version(k) for k in events}, set(children)


def history(w, state):
    """Use only receipts pinned by completed ledger transactions, never a count/mtime."""
    from principle_library import safe_path

    seen, cases, months, gaps = {}, {}, set(), []
    for run in state.get("runs", []):
        if "findings_digest" not in run:
            continue
        path = safe_path(w, "runs/" + run["run_id"] + "/findings.json")
        try:
            receipt = json.loads(path.read_text())
            if digest(receipt) != run["findings_digest"]:
                raise ValueError("changed")
        except (ValueError, OSError):
            gaps.append(run["run_id"])
            continue
        seen.update(receipt["versions"])
        if receipt.get("month"):
            months.add(receipt["month"])
        for name in receipt.get("withdraw", []):
            cases.pop(name, None)
        for case in receipt.get("cases", []):
            cases[case["id"]] = case, receipt["source_versions"], run["run_id"]
    return seen, cases, months, gaps


def due(w, state):
    hashes, superseded = versions(state)
    seen, cases, months, gaps = history(w, state)
    pending = [e for e in state["events"] if hashes[e["id"]] != seen.get(e["id"])]
    # Corrections and real use get an early look. Old unreviewed decisions retain capacity.
    urgent = [e for e in pending if e.get("supersedes_event_ids") or e["id"] in superseded
              or e["attribution"] == "automation_operations"]
    order = dict.fromkeys(k["id"] for pair in zip(urgent, pending) for k in pair)
    order.update(dict.fromkeys(e["id"] for e in pending))
    return list(order), cases, months, gaps


def source_ok(w, event, registry):
    """Read only a registered, live source. An old quote cannot authorize action."""
    from document_history import evidence
    try:
        if event["attribution"] not in ("direct_user", "attributed_user"):
            return False
        for item in event["evidence"]:
            s, quote = item["source"], item["quote"]
            if (not isinstance(quote, str) or not quote.strip() or len(quote) > 600
                    or item["source_id"] != s["source_id"]):
                return False
            if s.get("host"):
                if event["attribution"] != "direct_user" or quote not in remote_message_text(s, registry):
                    return False
                continue
            repo = registered_repo(registry, s)
            if s["kind"] == "document":
                if evidence(w, s, quote) != "current":
                    return False
            elif s["kind"] == "user_message":
                roots = [Path(p).resolve() for p in registry.get("dialog_roots", [])]
                if (s.get("origin") == "automation" or not any(
                        Path(s["path"]).resolve().is_relative_to(p) for p in roots)
                        or not _belongs(s.get("cwd"), repo)):
                    return False
                if quote not in full_source(dict(s, session_roots=list(map(str, roots)), evidence_scope=repo)):
                    return False
            else:
                return False
        return bool(event["evidence"])
    except (KeyError, TypeError, AttributeError, OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        return False


def verify_new_support(w, state, principles):
    """Keep old evidence even when unavailable. Only count verifiable new support."""
    known = {p["id"] for p in state["principles"]}
    new = [p for p in principles if p["id"] not in known]
    if not new:
        return
    registry = ctl.read_json(w / "config/repos.json")
    events = {e["id"]: e for e in state["events"]}
    _, superseded = versions(state)
    for p in new:
        usable = [events[k] for k in p["support_event_ids"]
                  if k not in superseded and source_ok(w, events[k], registry)]
        if not usable:
            raise ValueError("A new interpretation needs verified current human evidence")
        if p["status"] in ("reflection", "axiom"):
            from decision_memory import validate_principles
            validate_principles(state, [dict(p, support_event_ids=[e["id"] for e in usable])],
                                registry=registry)


def case_sources_ok(w, case, events, registry):
    """A local report of an outcome is never eligible as human support."""
    from document_history import evidence, registered_note

    if "project_note_sha256" not in case:
        return all(source_ok(w, events[k], registry) for k in case["sources"])
    if (case["scope"] == "shared" or case.get("safe_to_share")
            or len(case["sources"]) != 1):
        return False
    event = events[case["sources"][0]]
    if event["attribution"] != "automation_operations" or len(event["evidence"]) != 1:
        return False
    item = event["evidence"][0]
    s, quote = item["source"], item["quote"]
    if s.get("host") or s["kind"] != "document" or s["repo"] != case["scope"]:
        return False
    try:
        path = Path(s["path"])
        root, _ = registered_note(w, s["repo"], path)
        if ctl.owned_path(root, path) is None or not path.is_file():
            return False
        if evidence(w, s, quote) not in ("current", "historical"):
            return False
        data = path.read_bytes()
        return (ctl.sha256_bytes(data) == case["project_note_sha256"]
                and quote in data.decode(errors="replace"))
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        return False


def prepare(w, state, run, weekly, validate_only):
    """Pin a compact findings file before the single atomic ledger replacement."""
    from principle_library import safe_path

    if contains_credential(weekly):
        raise ValueError("Possible credentials in weekly proposal")
    run_id = run["run_id"]
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,99}", run_id):
        raise ValueError("Unsafe run ID")
    if any(r["run_id"] == run_id for r in state["runs"]):
        raise ValueError("Review already applied")
    pending, known, months, gaps = due(w, state)
    if gaps:
        raise ValueError(f"Missing or changed completed findings {gaps}. Restore their verified copies.")
    screened = weekly.get("screened")
    if (not isinstance(screened, list) or len(screened) != len(set(screened))
            or not set(screened) <= set(pending)):
        raise ValueError("Use only distinct pending event IDs actually screened")
    if not all(isinstance(weekly.get(k), str) and weekly[k].strip() for k in ("discovery", "feedback")):
        raise ValueError("Separate discovery about choices from observed feedback")
    month = weekly.get("month")
    if month and (month != run["at"][:7] or month in months or not weekly.get("discussion")):
        raise ValueError("Invalid or repeated monthly discussion")
    withdrawn = weekly.get("withdraw", [])
    if not set(withdrawn) <= known.keys():
        raise ValueError("Unknown case to withdraw")
    hashes, superseded = versions(state)
    events = {e["id"]: e for e in state["events"]}
    registry = ctl.read_json(w / "config/repos.json", {"repos": []})
    sources, used = set(), set(known)
    for case in weekly.get("cases", []):
        key = case["id"]
        if key in used or not re.fullmatch(r"[a-z][a-z0-9-]{2,60}", key):
            raise ValueError("Use a new case ID. Withdraw a previous case explicitly.")
        used.add(key)
        refs = set(case["sources"])
        if (not refs or not refs <= events.keys() or refs & superseded
                or (refs & set(pending)) - set(screened)):
            raise ValueError("A case needs reviewed current evidence")
        if not case_sources_ok(w, case, events, registry):
            raise ValueError(f"Case {key} lacks verified current human evidence or an eligible local report")
        origins = {i["source"]["repo"] for k in refs for i in events[k]["evidence"]}
        if not (origins == {case["scope"]} or
                (case["scope"] == "shared" and case.get("safe_to_share") is True)):
            raise ValueError("Keep examples within their project or explicitly check shared reasoning")
        for field in ("question", "alternative", "action", "reason", "exception"):
            value = case.get(field, "")
            if (not isinstance(value, str) or not value.strip() or len(value) > 360
                    or clean_context(value) != value or "\n" in value):
                raise ValueError(f"Expected a short safe {field}")
            if case["scope"] == "shared" and (re.search(r"(?:https?://|[/\\]|@|\b[DO]\d{8}-)", value)
                    or any(len(s) > 3 and s in value for s in origins)):
                raise ValueError("Remove private identifiers and paths from shared reasoning")
        groups = case.get("match")
        if (not isinstance(groups, list) or len(groups) < 2 or any(
                not isinstance(g, list) or not g or any(not isinstance(t, str) or
                len(t.strip()) < 2 for t in g) for g in groups)):
            raise ValueError("Match at least two distinct concepts, with alternatives per group")
        terms = [" ".join(t.casefold().split()) for group in groups for t in group]
        if len(set(terms)) != len(terms):
            raise ValueError("Use distinct terms for separate concepts")
        sources.update(refs)
    receipt = {k: weekly[k] for k in ("discovery", "feedback", "cases", "withdraw", "month",
               "discussion", "limits", "comparisons") if k in weekly}
    receipt["versions"] = {k: hashes[k] for k in screened}
    receipt["source_versions"] = {k: hashes[k] for k in sorted(sources)}
    run.update(kind="weekly", findings_digest=digest(receipt), screened=len(screened),
               remaining=len(pending) - len(screened))
    path = safe_path(w, f"runs/{run_id}/findings.json")
    if path.exists():
        if digest(ctl.read_json(path)) != run["findings_digest"]:
            raise ValueError("Choose a unique run ID. An unrelated findings file exists.")
    elif not validate_only:
        ctl.atomic_write_json(path, receipt)


def lookup(w, state, question, project=None):
    """Match independent concepts in the question. Abstain on ties or changed evidence."""
    registry = ctl.read_json(w / "config/repos.json")
    cwd = Path.cwd().resolve()
    own = next((r["name"] for r in registry["repos"]
                if ctl.owned_path(Path(r["root"]), cwd) is not None), None)
    if project is None:
        project = own
    seen, cases, _, gaps = history(w, state)
    if gaps:
        return "Case lookup paused. Check missing or changed review receipts."
    hashes, superseded = versions(state)
    events = {e["id"]: e for e in state["events"]}
    matches = []
    query = " ".join(question.casefold().split())

    def found(term):
        term = term.strip().casefold()
        if term.isascii():
            # Han text can touch an acronym directly. Keep ASCII identifiers intact.
            return re.search(r"(?<!\w)" + re.escape(term) + r"(?:s|es|ing|ed)?(?!\w)", query, re.ASCII)
        return term in query

    for key, (case, frozen, run) in cases.items():
        local = case["scope"] == project and (project == own or cwd == w)
        if not local and case["scope"] != "shared":
            continue
        if not all(any(found(t) for t in group) for group in case["match"]):
            continue
        if any(k in superseded or k not in hashes or hashes[k] != frozen.get(k)
               or hashes[k] != seen.get(k) for k in case["sources"]):
            continue
        matches.append(((local, len(case["match"])), key, case, run))
    matches.sort(reverse=True)
    for i, (rank, key, case, run) in enumerate(matches):
        if i + 1 < len(matches) and matches[i + 1][0] == rank:
            break
        if not case_sources_ok(w, case, events, registry):
            continue
        standing = "This is an interpretation of a past decision."
        if "project_note_sha256" in case:
            standing = "Project observation reported by an agent. No personal endorsement."
        return "\n".join([f"## Reviewed case · {key}", case["question"],
            f"Alternative — {case['alternative']}", f"Action — {case['action']}",
            f"Reason — {case['reason']}", f"Exception — {case['exception']}",
            f"Private source reference — runs/{run}/findings.json · {key}",
            f"{standing} Check current evidence. "
            "It grants no permission. Do not reproduce private context in deliverables."])
    return "No sufficiently specific, current case."
