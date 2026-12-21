"""Exercise the bounded remote reader in process. No external connection is made."""
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import shlex
import subprocess
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import decision_memory as dm
import weekly_review as wr
from test_intake_progress import marker, meta, save, turn


@pytest.fixture
def remote(tmp_path, monkeypatch):
    alias = str(tmp_path / "alias")
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    repo = dict(name="sample", root=str(tmp_path / "parent"), cwd_aliases=[alias],
                exact_cwd=True, host="reader-fixture", python="/bin/python3",
                decision_script="/tools/decision_memory.py", dialog_roots=[str(sessions)])
    registry = dict(repos=[], remote_repos=[repo], dialog_roots=[str(tmp_path / "local")])
    rows = [meta(alias), *turn("first", "Check the baseline."),
            *turn("second", "Keep the original units.")]
    rows[-2]["cwd"] = alias  # A row can retain its cwd even if the launch header moves.
    path = save(sessions / "episode.jsonl", rows)
    source = dm.session_records(path, repo["name"])[1]
    source.update(host=repo["host"], remote_python=repo["python"],
                  remote_script=repo["decision_script"], session_roots=[str(sessions)])
    item = dict(source_id=source["source_id"], source=source, quote="Keep the original")
    event = dict(attribution="direct_user", evidence=[item])
    calls = []

    def transport(command, **kwargs):
        calls.append(command)
        assert command[-2] == "reader-fixture"
        args = shlex.split(command[-1])
        assert args[:3] == ["/bin/python3", "/tools/decision_memory.py", "read-context"]
        assert 0 < int(args[args.index("--max-chars") + 1]) <= 24000
        pointer = json.loads(args[args.index("--source-json") + 1])
        assert "host" not in pointer
        assert "Keep the original" not in str((command, kwargs))
        assert registry["dialog_roots"][0] not in str((command, kwargs))
        output = StringIO()
        with monkeypatch.context() as patch, redirect_stdout(output):
            patch.setattr(sys, "argv", args[1:])
            try:
                dm.main()
            except (OSError, ValueError) as exc:
                return subprocess.CompletedProcess(command, 1, "", str(exc))
        return subprocess.CompletedProcess(command, 0, output.getvalue(), "")

    monkeypatch.setattr(dm.subprocess, "run", transport)
    return SimpleNamespace(repo=repo, registry=registry, rows=rows, path=path, calls=calls,
                           source=source, item=item, event=event,
                           ok=lambda: wr.source_ok(tmp_path, event, registry))


def test_remote_claim_requires_exact_target_quote_and_fresh_row(remote):
    assert remote.ok()
    remote.item["quote"] = "Check the baseline."  # Real text in a neighboring turn.
    assert not remote.ok()
    remote.item["quote"] = "Keep the original"
    remote.rows[-2]["payload"]["content"][0]["text"] = "Keep the original scale."
    save(remote.path, remote.rows)
    assert not remote.ok()  # Quote survives, but the source hash changed.
    assert len(remote.calls) == 3


@pytest.mark.parametrize("change", ["launch", "automation", "exec", "incomplete", "identity"])
def test_remote_live_turn_must_still_be_eligible(remote, change):
    # Keep the user row intact throughout, even if the session header changes.
    if change == "launch":
        remote.rows[0]["payload"]["cwd"] += "/child"
    elif change == "automation":
        remote.rows[-3] = marker("task_started", "second", "automation_cron_scheduled")
    elif change == "exec":
        remote.rows[0]["payload"]["source"] = "exec"
    elif change == "incomplete":
        remote.rows.pop()
    else:
        remote.rows[0]["payload"]["id"] = "different-episode"
    save(remote.path, remote.rows)
    assert not remote.ok()
    assert len(remote.calls) == 1


@pytest.mark.parametrize("field,value", [
    ("repo", "unregistered"), ("host", "another-fixture"),
    ("remote_python", "/other/python"), ("remote_script", "/other/reader.py"),
    ("session_roots", ["/other"]), ("path", "/other/session.jsonl"),
    ("origin", "automation"), ("completion", "unfinished"), ("kind", "document"),
])
def test_remote_invalid_pointers_never_contact_reader(remote, field, value):
    remote.source[field] = value
    assert not remote.ok()
    assert not remote.calls


def test_remote_invalid_scope_and_attribution_never_contact_reader(remote):
    for attribution in ("automation_operations", "agent_inference", "attributed_user"):
        remote.event["attribution"] = attribution
        assert not remote.ok()
    remote.event["attribution"] = "direct_user"
    remote.source["cwd"] += "/child"
    assert not remote.ok()
    remote.source["cwd"] = remote.repo["root"]
    remote.source["path"] = str(remote.path.parent / ".." / "other.jsonl")
    assert not remote.ok()
    assert not remote.calls


def test_remote_source_cannot_impersonate_local_project(remote):
    remote.registry["repos"] = [dict(name="local", root=remote.source["cwd"])]
    remote.registry["dialog_roots"] = remote.repo["dialog_roots"]
    remote.source["repo"] = "local"
    assert not remote.ok()
    remote.source.pop("host")
    assert not remote.ok()  # Still carries the remote interpreter and reader.
    assert not remote.calls


@pytest.mark.parametrize("key,pointer,value", [
    ("host", "host", "-invalid"),
    ("python", "remote_python", "python3"),
    ("decision_script", "remote_script", "reader.py"),
    ("dialog_roots", "session_roots", []),
])
def test_remote_invalid_registry_even_when_pointer_matches(remote, key, pointer, value):
    remote.repo[key] = remote.source[pointer] = value
    assert not remote.ok()
    assert not remote.calls


@pytest.mark.parametrize("reply", [None, "malformed", '{"text":"Keep the original units."}'])
def test_remote_reader_error_or_legacy_reply_is_unverified(remote, monkeypatch, reply):
    def fail(command, **kwargs):
        if reply is None:
            raise subprocess.TimeoutExpired(command, 1)
        return subprocess.CompletedProcess(command, 0, reply, "")

    monkeypatch.setattr(dm.subprocess, "run", fail)
    assert not remote.ok()


@pytest.mark.parametrize("field,value", [
    ("completion", None), ("evidence_sha256", "0" * 64),
    ("source_id", "other-message"), ("resolved_path", "/other/session.jsonl"),
])
def test_remote_response_must_match_request(remote, monkeypatch, field, value):
    transport = dm.subprocess.run

    def altered(command, **kwargs):
        result = transport(command, **kwargs)
        response = json.loads(result.stdout)
        response[field] = value
        result.stdout = json.dumps(response)
        return result

    monkeypatch.setattr(dm.subprocess, "run", altered)
    assert not remote.ok()


def test_remote_pointer_uses_bounded_target_and_rejects_sensitive_reply(remote, monkeypatch):
    assert dm.full_source(remote.source, registry=remote.registry) == "Keep the original units."
    value = dm.digest(["synthetic", "remote"])[:32]
    response = {"messages": [{"text": "Token: " + value}]}
    monkeypatch.setattr(dm.subprocess, "run", lambda *a, **kw:
                        subprocess.CompletedProcess(a, 0, json.dumps(response), ""))
    with pytest.raises(ValueError, match="credentials") as caught:
        dm.read_context(remote.source)
    assert value not in str(caught.value)


def test_remote_pointer_requires_unique_registration_and_evidence_identity(remote):
    remote.item["source_id"] = "another"
    assert not remote.ok()
    remote.item["source_id"] = remote.source["source_id"]
    remote.registry["repos"].append(dict(name=remote.repo["name"], root=remote.repo["root"]))
    assert not remote.ok()
    assert not remote.calls


def test_stale_endpoint_is_not_used_during_ledger_recheck(remote):
    remote.repo["host"] = "replaced"
    with pytest.raises(ValueError, match="reader differs"):
        dm._ledger_text(remote.source, remote.registry)
    assert not remote.calls


def test_cursor_paths_are_private_to_the_reader_when_roots_overlap(remote):
    path = str(remote.path)
    prefix = remote.repo["host"] + ":"
    other = dict(remote.repo, name="another", host="another-reader")
    state = {"scans": {path: [1, 2]}, "reviews": {}, "events": []}
    assert dm._remote_state(remote.repo, state, remote.registry)["scans"] == {path: [1, 2]}
    remote.registry["remote_repos"].append(other)
    assert not dm._remote_state(remote.repo, state, remote.registry)["scans"]
    state["scans"][prefix + path] = [2, 3]
    assert not dm._remote_state(other, state, remote.registry)["scans"]
    assert dm._remote_state(remote.repo, state, remote.registry)["scans"] == {path: [2, 3]}


def test_one_host_reuses_legacy_scans_and_attempts_across_registered_projects(remote):
    root = Path(remote.repo["root"])
    root.mkdir()
    remote.registry["remote_repos"].append(dict(remote.repo, name="child", root=str(root / "child")))
    path = str(remote.path)
    stamp = remote.path.stat()
    signature = [stamp.st_size, stamp.st_mtime_ns]
    state = {"reviews": {}, "events": [], "scans": {path: signature}, "scan_attempts": {path: "earlier"}}
    prior = dm._remote_state(remote.repo, state, remote.registry)
    assert prior["scan_attempts"] == {path: "earlier"}
    records, scans, report = dm.inventory_repo(remote.repo, remote.repo["dialog_roots"], prior, 4)
    assert report["root_sessions_discovered"] == 1
    assert not records and not scans
    key = remote.repo["host"] + ":" + path
    state["scans"][key] = [1, 2]
    state["scan_attempts"][key] = "later"
    current = dm._remote_state(remote.repo, state, remote.registry)
    assert current["scan_attempts"] == {path: "later"}
    records, scans, _ = dm.inventory_repo(remote.repo, remote.repo["dialog_roots"], current, 4)
    assert len(records) == 2 and len(scans) == 1


def test_remote_section_is_verified_and_sliced_once(tmp_path, monkeypatch):
    note = tmp_path / "NOTES.md"
    last = "## Next\nKeep this decision.\n"
    note.write_text("x" * 23999 + "\n" + last)
    first = dm.document_record(note, "project", tmp_path)
    state = {"section_progress": {first["source_id"]: {"hashes": [first["section"]["sha256"]]}}}
    source = dm.document_record(note, "project", tmp_path, state)
    source.update(host="fixture", remote_python="/bin/python", remote_script="/reader.py")

    def transport(command, **kwargs):
        args = shlex.split(command[-1])
        assert args[2] == "read-source" and "Keep this decision" not in command[-1]
        pointer = json.loads(args[-1])
        assert pointer["section"]["index"] == 2 and "host" not in pointer
        out = StringIO()
        with monkeypatch.context() as patch, redirect_stdout(out):
            patch.setattr(sys, "argv", args[1:])
            dm.main()
        assert json.loads(out.getvalue())["text"] == last
        return subprocess.CompletedProcess(command, 0, out.getvalue(), "")

    monkeypatch.setattr(dm.subprocess, "run", transport)
    assert dm.review_text(source, state) == last
    with pytest.raises(ValueError, match="next unreviewed"):
        dm.review_text(source, {})
    note.write_text("Different original\n" + last)
    with pytest.raises(ValueError, match="changed"):
        dm.review_text(source, state)


@pytest.mark.parametrize("wrong", ["repo", "host", "scan", "coverage"])
def test_foreign_export_cannot_be_relabelled_as_requested_project(remote, tmp_path, monkeypatch, wrong):
    from test_intake_progress import fixture, packet

    (tmp_path / "local").mkdir()
    w, _, _, cfg = fixture(tmp_path / "local")
    cfg["remote_repos"] = [remote.repo]
    dm.atomic_write_json(w / "config/repos.json", cfg)
    record = {k: v for k, v in remote.source.items() if k not in dm.REMOTE_FIELDS}
    report = {"repo": record["repo"]}
    scan = {"path": str(remote.path), "signature": [1, 2], "source_ids": [record["source_id"]]}
    if wrong == "scan":
        scan["path"] = "/other/session.jsonl"
    elif wrong == "coverage":
        report["repo"] = "other"
    else:
        record[wrong] = "other"
    payload = dict(records=[record], coverage=report, scans=[scan], turn_protocol=2)
    monkeypatch.setattr(dm.subprocess, "run", lambda *a, **kw:
                        subprocess.CompletedProcess(a, 0, json.dumps(payload), ""))
    pkt = packet(w)
    assert not pkt["sources"] and not pkt["scans"]
    assert pkt["coverage"][-1]["status"] == "unavailable"
