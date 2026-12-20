"""Live-format intake, section resumption and coverage boundaries."""
from argparse import Namespace
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import decision_memory as dm
from sections import sections


def fixture(tmp_path):
    w, repo = tmp_path / "hub", tmp_path / "project"
    repo.mkdir()
    roots = [tmp_path / x for x in ("sessions", "archived_sessions")]
    for root in roots:
        root.mkdir()
    cfg = {"repos": [{"name": "project", "root": str(repo), "decision_patterns": ["**/NOTES.md"]}],
           "dialog_roots": list(map(str, roots))}
    dm.atomic_write_json(w / "config/repos.json", cfg)
    return w, repo, roots, cfg


def packet(w, limit=24):
    out = w / "runs" / f"{dm.uuid.uuid4().hex}.json"
    dm.collect(Namespace(workspace=w, repo=None, session_limit=4, max_sources=limit, output=out))
    return dm.read(out)


def apply(w, pkt, disposition="no_signal", events=None):
    dm.atomic_write_json(w / "packet.json", pkt)
    dm.atomic_write_json(w / "proposal.json", {"schema_version": 1, "run_id": pkt["run_id"],
        "reviews": [{"source_id": s["source_id"], "disposition": disposition, "reason": "Reviewed in context"}
                    for s in pkt["sources"]], "events": events or []})
    dm.apply(Namespace(workspace=w, packet=w / "packet.json", proposal=w / "proposal.json",
                       validate_only=False))
    return dm.ledger(w)


def meta(repo, thread="user"):
    return {"type": "session_meta", "payload": {"id": "episode", "cwd": str(repo), "thread_source": thread}}


def marker(kind, tid, trigger="composer"):
    return {"type": "event_msg", "payload": {"type": kind, "turn_id": tid,
            "turn_attribution": {"turn_trigger": trigger}}}


def user(text, uid="message"):
    return {"type": "response_item", "payload": {"role": "user", "id": uid,
            "content": [{"type": "input_text", "text": text}]}}


def turn(uid, text, trigger="composer"):
    return [marker("task_started", uid, trigger), user(text, uid), marker("task_complete", uid)]


def save(path, rows):
    path.write_bytes(b"".join(json.dumps(r).encode() + b"\n" for r in rows))
    return path


def compress(data):
    try:
        import zstandard
    except ImportError:
        if not shutil.which("zstd"):
            pytest.skip("No Zstandard backend installed")
        return subprocess.check_output(["zstd", "-qc"], input=data)
    return zstandard.ZstdCompressor().compress(data)


def test_completed_turn_must_match_own_stop_and_role(tmp_path):
    w, repo, (active, _), _ = fixture(tmp_path)
    path = active / "s.jsonl"
    rows = [meta(repo), marker("task_started", "a"), user("Unresolved", "a"),
            marker("task_complete", "wrong"), marker("task_started", "b"), user("Aborted", "b"),
            marker("turn_aborted", "b"), *turn("c", "Accepted"), *turn("d", "secret: short"),
            *turn("e", "Injected task", "app_tool_create_thread"),
            *turn("f", "Scheduled", "automation_cron_scheduled")]
    save(path, rows)
    report = packet(w)
    assert [s["excerpt"] for s in report["sources"]] == ["Accepted"]
    assert report["coverage"][0]["turns"]["interrupted"] == 1
    assert report["coverage"][0]["turns"]["unmatched"] == 1
    source = report["sources"][0]
    rows[9] = marker("turn_aborted", "c")
    save(path, rows)
    with pytest.raises(ValueError, match="interrupted"):
        dm.full_source(source)
    ctx = dm.read_context(source, include_unfinished=True)
    assert ctx["completion"] == "interrupted" and not any(m["is_evidence"] for m in ctx["messages"])
    rows[8]["payload"]["role"] = "assistant"
    save(path, rows)
    with pytest.raises(ValueError, match="changed"):
        dm.full_source(source)


def test_zstd_relocation_hash_and_divergent_tail(tmp_path):
    w, repo, (active, archive), _ = fixture(tmp_path)
    original = save(active / "p.jsonl", [meta(repo), *turn("a", "Keep original")])
    source = packet(w)["sources"][0]
    tail = save(active / "tail.jsonl", [*turn("b", "Distinct archived choice")])
    compressed = archive / "moved.jsonl.zst"
    compressed.write_bytes(compress(original.read_bytes()) + compress(tail.read_bytes()))
    tail.unlink()
    save(original, [meta(repo), *turn("a", "Keep original"), *turn("c", "Distinct active choice")])
    pkt = packet(w)
    assert len(pkt["scans"]) == 2 and len(pkt["sources"]) == 3
    assert pkt["coverage"][0]["distinct_episodes"] == 1
    original.unlink()
    assert dm.full_source(source) == "Keep original"
    assert dm.read_context(source)["resolved_path"] == str(compressed)
    compressed.write_bytes(compressed.read_bytes()[:-2])
    with pytest.raises(ValueError, match="compressed"):
        dm.full_source(source)


def test_feedback_and_injected_annotations(tmp_path):
    selected = {"text": "assistant claim", "annotation": "My correction"}
    prompt = "# Response annotations:\n<response-annotations>\n" + json.dumps([selected])
    prompt += "\n</response-annotations>\n\n## My request:\nCheck scope"
    assert dm.clean_user(prompt).splitlines() == ["My correction", "", "Check scope"]
    assert not dm.clean_context("Bearer abc")
    w, repo, (active, _), cfg = fixture(tmp_path)
    a = user('<send_user_message_question_reply>[{"question":"Your aim?","answer":"Current goal"}]'
             '</send_user_message_question_reply>', "reply")
    f = save(active / "job.jsonl", [meta(w, "automation"), marker("task_started", "a", "automation_cron_scheduled"),
             user("Scheduled question"), a, marker("task_complete", "a")])
    assert not packet(w)["sources"]
    item = dm.explicit_user_source(f, 4, w.name, cfg["dialog_roots"], w)
    assert [m["text"] for m in dm.read_context(item)["messages"]] == ["Current goal"]
    with pytest.raises(ValueError, match="eligible"):
        dm.explicit_user_source(f, 3, w.name, cfg["dialog_roots"], w)
    out = w / "runs" / "reply.json"
    dm.monthly_reply(Namespace(workspace=w, path=f, line=4, episode="episode", sha256=item["sha256"], output=out))
    assert apply(w, dm.read(out))["reviews"][item["source_id"]]["repo"] == w.name


def test_section_coverage_and_exact_progress(tmp_path):
    w, repo, _, _ = fixture(tmp_path)
    chunks = ["# Study\n## A\nA choice\n" + "x" * 13000 + "\n",
              "## B\nB choice\n" + "y" * 13000 + "\n", "## C\n" + "z" * 13000]
    doc = repo / "NOTES.md"
    doc.write_text("".join(chunks))
    pkt = packet(w)
    source = pkt["sources"][0]
    sid = source["source_id"]
    assert dm.review_text(source) == chunks[0]
    assert source["section"]["count"] == 3
    event = {"id": "first", "attribution": "attributed_user",
             **{k: "In the study" for k in (
                 "context", "choice", "alternative", "reason", "tradeoff", "scope", "uncertainty", "future_test")},
             "evidence": [{"source_id": sid, "quote": "B choice"}]}
    with pytest.raises(ValueError, match="quote"):
        apply(w, pkt, "signal", [event])
    event["evidence"][0]["quote"] = "A choice"
    state = apply(w, pkt, "signal", [event])
    assert sid not in state["reviews"] and len(state["section_progress"][sid]["hashes"]) == 1
    second = packet(w)
    assert dm.review_text(second["sources"][0]) == chunks[1]
    second["sources"][0]["section"]["index"] = 3
    with pytest.raises(ValueError, match="packet changed"):
        apply(w, second)
    with pytest.raises(ValueError, match="next unreviewed"):
        dm.review_text(second["sources"][0], dm.ledger(w))
    apply(w, packet(w))
    third = packet(w)
    assert dm.review_text(third["sources"][0]) == chunks[2]
    state = apply(w, third)
    assert state["reviews"][sid]["disposition"] == "signal"
    assert state["reviews"][sid]["sections_reviewed"] == 3
    assert not state["section_progress"] and not packet(w)["sources"]
    doc.write_text(doc.read_text() + "\nCurrent revision")
    changed = packet(w)
    assert changed["sources"][0]["section"]["index"] == 1
    doc.write_text(doc.read_text() + "\nConcurrent change")
    with pytest.raises(ValueError, match="changed"):
        apply(w, changed)


def test_oversized_sections_reassemble_and_keep_context():
    text = "# Header\n## Topic\n\n" + "瞭" * 100 + "\n\n## Next\nNew decision"
    slices = sections(text, 27)
    assert any(part["continued"] and "Topic" in part["heading"] for part in slices)
    assert "".join(text[p["start"]:p["end"]] for p in slices) == text
    for p in slices:
        assert 0 < p["end"] - p["start"] <= 27
        assert hashlib.sha256(text[p["start"]:p["end"]].encode()).hexdigest() == p["sha256"]


def test_deferral_waits_for_context_or_retry_and_preserves_scan(tmp_path):
    w, repo, (active, _), _ = fixture(tmp_path)
    rows = [meta(repo), *turn("a", "Which one?")]
    fn = save(active / "session.jsonl", rows)
    pkt = packet(w)
    sid = pkt["sources"][0]["source_id"]
    state = apply(w, pkt, "deferred")
    assert state["deferrals"][sid]["reason"] and not state["scans"]
    waiting = packet(w)
    assert not waiting["sources"] and waiting["deferred_waiting"] == 1
    assert waiting["remaining_discovered_sources"] == 1
    state["deferrals"][sid]["retry_after"] = "2000-01-01"
    dm.atomic_write_json(w / dm.LEDGER, state)
    assert packet(w)["sources"][0]["source_id"] == sid
    state = apply(w, packet(w), "deferred")
    save(fn, rows + turn("b", "Clarifying decision"))
    changed = packet(w)
    assert sid in {s["source_id"] for s in changed["sources"]}
    state = apply(w, changed)
    assert not state["deferrals"] and str(fn) in state["scans"]
    assert not packet(w)["sources"]


def test_once_per_run_catalog_and_scoped_documents(tmp_path):
    w, repo, (active, _), cfg = fixture(tmp_path)
    other = tmp_path / "other"
    other.mkdir()
    (other / "NOTES.md").write_text("Other decision")
    nested = repo / "sub"
    (nested / ".git").mkdir(parents=True)
    (nested / "NOTES.md").write_text("Nested")
    (nested / "approved.md").write_text("Explicitly approved")
    (repo / "NOTES.md").symlink_to(other / "NOTES.md")
    (repo / "bad.md").write_text("secret: too-short")
    cfg["repos"][0]["decision_patterns"] += ["sub/approved.md", "bad.md"]
    cfg["repos"].append({"name": "other", "root": str(other)})
    dm.atomic_write_json(w / "config/repos.json", cfg)
    save(active / "ok.jsonl", [meta(repo), *turn("a", "Ordinary choice")])
    with patch.object(dm, "_catalog", wraps=dm._catalog) as index:
        pkt = packet(w)
        assert index.call_count == 1
    assert {r["excerpt"] for r in pkt["sources"]} == {"Other decision", "Explicitly approved", "Ordinary choice"}
    assert pkt["coverage"][0]["status"] == "partial"
    assert "too-short" not in json.dumps(pkt)
    cfg["repos"][0]["decision_patterns"] = []
    dm.atomic_write_json(w / "config/repos.json", cfg)
    with pytest.raises(ValueError, match="Registry changed"):
        apply(w, pkt)


def test_native_interruption_is_not_closed_by_another_decision(tmp_path):
    w, repo, (active, _), _ = fixture(tmp_path)
    def row(uid, prev, role, text):
        return dict(type=role, uuid=uid, parentUuid=prev, sessionId="native", cwd=str(repo),
                    message=dict(role=role, content=text, stop_reason="end_turn" if role == "assistant" else None))
    rows = [row("a", None, "user", "Old draft"),
            row("b", "a", "user", "[Request interrupted by user]"),
            row("c", "b", "user", "New choice"),
            row("d", "c", "assistant", "Understood")]
    save(active / "native.jsonl", rows + rows)
    pkt = packet(w)
    assert len(pkt["sources"]) == 1
    assert dm.full_source(pkt["sources"][0]) == "New choice"


def test_sdk_header_and_row_filters_preserve_desktop_humans(tmp_path):
    w, repo, (active, _), _ = fixture(tmp_path)
    def turn_pair(label, entry, origin):
        fields = dict(sessionId=label, entrypoint=entry, cwd=str(repo), promptSource="sdk", turnOrigin=origin)
        return [dict(type="user", uuid=label, message=dict(role="user", content=label), **fields),
                dict(type="assistant", uuid=label+"-a", parentUuid=label,
                     message=dict(role="assistant", content="Done", stop_reason="end_turn"), **fields)]
    generated = save(active / "child.jsonl", turn_pair("Generated child", "sdk-py", "sdk"))
    assert not dm.session_records(generated, "project")
    for n, (entry, origin) in enumerate([("sdk-cli", None), ("claude-desktop", "sdk"),
                                        ("claude-desktop", "scheduled"), ("claude-desktop", "human")]):
        label = f"test-{n}"
        header = dict(type="attachment", sessionId=label, cwd=str(repo), entrypoint="claude-desktop")
        save(active / f"{n}.jsonl", [header, *turn_pair(label, entry, origin)])
    pkt = packet(w)
    assert [s["excerpt"] for s in pkt["sources"]] == ["test-3"]
    assert pkt["coverage"][0]["dialog_roots"][0]["sdk_sessions_excluded"] == 1


def test_equal_previews_do_not_hide_divergent_messages(tmp_path):
    w, repo, (active, archive), _ = fixture(tmp_path)
    for root, suffix in [(active, "A"), (archive, "B")]:
        save(root / "p.jsonl", [meta(repo), *turn("duplicate", "Common " * 140 + suffix)])
    pkt = packet(w)
    assert not pkt["sources"] and pkt["coverage"][0]["status"] == "partial"
    assert "Divergent" in pkt["coverage"][0]["issues"][0]["reason"]
    assert not apply(w, pkt)["scans"]


def test_invalid_session_cwd_and_missing_workspace(tmp_path):
    w, repo, (active, _), _ = fixture(tmp_path)
    (repo / "redirect").symlink_to(w)
    for n, cwd in enumerate([repo / ".." / "hub", "project", repo / "redirect"]):
        save(active / f"{n}.jsonl", [meta(cwd), *turn(str(n), "External work")])
    assert not packet(w)["sources"]
    missing = tmp_path / "mistyped"
    with pytest.raises(ValueError, match="Missing memory workspace"):
        dm.apply(Namespace(workspace=missing, packet=None, proposal=tmp_path / "unused"))
    result = subprocess.run([sys.executable, str(Path(dm.__file__)), "render", "--workspace", str(missing)],
                            capture_output=True)
    assert result.returncode and not missing.exists()


def test_remote_unknown_turn_status_is_partial_and_does_not_send_local_paths(tmp_path, monkeypatch):
    w, repo, _, cfg = fixture(tmp_path)
    (repo / "NOTES.md").write_text("Available local note")
    cfg.update(remote_repos=[dict(name="distant", root="/distant", python="python", decision_script="helper",
                                   dialog_roots=["/remote-sessions"], host="fixture")])
    dm.atomic_write_json(w / "config/repos.json", cfg)
    state = dm.ledger(w)
    state["scans"][str(repo / "session.jsonl")] = [1, 2]
    dm.atomic_write_json(w / dm.LEDGER, state)
    def remote(*args, **kwargs):
        assert str(repo) not in kwargs["input"]
        return Namespace(returncode=0, stdout=json.dumps({
            "records": [{"kind": "user_message", "excerpt": "Cannot verify completion"}],
            "scans": [{"path": "/remote-sessions/excluded"}], "coverage": {"repo": "distant"}}))
    monkeypatch.setattr(dm.subprocess, "run", remote)
    pkt = packet(w)
    assert pkt["coverage"][-1]["status"] == "partial"
    assert len(pkt["sources"]) == 1 and not pkt["scans"]
    assert "Cannot verify completion" not in json.dumps(pkt)


def test_edited_note_reissues_no_duplicate_decision(tmp_path):
    w, repo, _, _ = fixture(tmp_path)
    note = repo / "NOTES.md"
    note.write_text("Investigator chose A.")
    first = packet(w)
    event = {"id": "old", "attribution": "attributed_user",
             **{k: "Study A" for k in (
                 "context", "choice", "alternative", "reason", "tradeoff", "scope", "uncertainty", "future_test")},
             "evidence": [{"source_id": first["sources"][0]["source_id"], "quote": "Investigator chose A."}]}
    apply(w, first, "signal", [event])
    note.write_text("Investigator chose A.\nCopyedited")
    second = packet(w)
    assert second["sources"][0]["prior_event_ids"] == ["old"]
    event["id"] = "repeat"
    event["evidence"][0]["source_id"] = second["sources"][0]["source_id"]
    with pytest.raises(ValueError, match="already recorded"):
        apply(w, second, "signal", [event])
    assert len(apply(w, second)["events"]) == 1


def test_cannot_consume_unread_session_by_altering_scan_or_timestamp(tmp_path):
    w, repo, (active, _), cfg = fixture(tmp_path)
    save(active / "ok.jsonl", [meta(repo), *turn("a", "Original"), *turn("b", "Another")])
    for field in ("scan", "timestamp"):
        pkt = packet(w, limit=1)
        if field == "scan":
            pkt["scans"][0]["source_ids"] = [pkt["sources"][0]["source_id"]]
        else:
            pkt["sources"][0]["timestamp"] = "2035-12-07T14:20:00Z"
        with pytest.raises(ValueError, match="packet changed"):
            apply(w, pkt)
        assert not dm.ledger(w)["scans"]
