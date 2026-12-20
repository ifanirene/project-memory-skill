"""Run the scheduled worker protocol against local fixtures only."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys

import pytest

from test_memoryctl import make_workspace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import memoryctl as ctl
from document_history import protect
from repo_scope import owned_path, safe_files


NOTE = "results/branch/NOTES.md"


def run(workspace, command, *options):
    args = ctl.build_parser().parse_args([command, "--workspace", str(workspace), *map(str, options)])
    return args.func(args)


def register(workspace, *repos):
    path = workspace / "config/repos.json"
    registry = ctl.read_json(path)
    registry["repos"].extend(repos)
    ctl.atomic_write_json(path, registry)


def collect(workspace, *extra, repo="project"):
    packet_path = workspace / "logs/runs" / f"{repo}-packet.json"
    proposal_path = packet_path.with_name(f"{repo}-proposal.json")
    scope = ["--repo", repo] if repo else []
    run(workspace, "collect", "--output", packet_path, *scope, *extra)
    packet = ctl.read_json(packet_path)
    ids = [s["source_id"] for s in packet["sources"]]
    proposal = {
        "schema_version": 1, "run_id": packet["run_id"], "processed_source_ids": ids,
        "reviews": {key: {"findability": "Current value leads.", "duplication": "None."}
                    for key in ids},
    }
    ctl.atomic_write_json(proposal_path, proposal)
    options = ["--packet", packet_path, "--proposal", proposal_path, *scope]
    return packet, options


def test_reject_links_and_nested_roots_before_directory_access(tmp_path, monkeypatch):
    _, repo = make_workspace(tmp_path)
    other, nested = tmp_path / "other", repo / "nested"
    for path in (other, nested):
        path.mkdir()
        (path / "NOTES.md").write_text("out of scope")
    (nested / ".git").write_text("gitdir: elsewhere")
    (repo / "linked").symlink_to(other, target_is_directory=True)
    (repo / "inward").symlink_to(repo / "results", target_is_directory=True)
    (repo / "NOTES.md").symlink_to(other / "NOTES.md")
    scandir = os.scandir

    def guarded(path):
        assert Path(path) not in {other, nested, repo / "linked", repo / "inward"}
        return scandir(path)

    monkeypatch.setattr(os, "scandir", guarded)
    assert safe_files(repo, ["**/NOTES.md", "linked/NOTES.md"]) == [repo / NOTE]
    for ref in ("../other/NOTES.md", "linked/NOTES.md", "inward/branch/NOTES.md", "NOTES.md",
                "nested/NOTES.md", ".git/HEAD", other / "NOTES.md"):
        assert owned_path(repo, Path(ref)) is None
    with pytest.raises(ValueError):
        safe_files(repo, ["../other/*.md"])


def test_inventory_is_advisory_scoped_access_does_not_probe_siblings(tmp_path, monkeypatch):
    hub, repo = make_workspace(tmp_path)
    missing = tmp_path / "missing"
    register(hub, {"name": "sibling", "root": str(missing)})
    assert run(hub, "inventory") == 1
    route = ctl.read_json(next((hub / "logs/runs").glob("*_weekly-inventory.json")))
    assert "unavailable" in route["repos"]["sibling"]
    assert "content" not in route["repos"]["project"]["candidates"][0]
    assert not (hub / "state/repo_cursors_v2.json").exists()
    assert not (hub / "state/maintenance_queue_v2.json").exists()
    resolve = Path.resolve

    def guarded(path, *a, **kw):
        assert path != missing
        return resolve(path, *a, **kw)

    monkeypatch.setattr(Path, "resolve", guarded)
    assert run(hub, "doctor", "--repo", repo) == 0
    packet, opts = collect(hub)
    assert packet["inventory"] == "matched"
    assert len(packet["sources"]) == 2
    run(hub, "validate", *opts)
    run(hub, "apply", *opts)
    assert not (hub / "observations").exists()


def test_worker_rechecks_scope_freshness_and_both_quality_checks_before_apply(tmp_path):
    hub, repo = make_workspace(tmp_path)
    sibling = tmp_path / "other"
    sibling.mkdir()
    register(hub, {"name": "other", "root": str(sibling)})
    (repo / "link").symlink_to(sibling, target_is_directory=True)
    with pytest.raises(ctl.MemoryCtlError):
        collect(hub, "--path", "link/NOTES.md")
    packet, opts = collect(hub, "--path", NOTE)
    assert packet["sources"][0]["relative_path"] == NOTE
    with pytest.raises(ctl.MemoryCtlError, match="scope"):
        run(hub, "apply", *opts[:-2])
    proposal = ctl.read_json(opts[3])
    source_id = packet["sources"][0]["source_id"]
    item = {"repo": "other", "suggested_target": "AGENTS.md", "source_ids": [source_id]}
    for update, pattern in [
        ({"reviews": {}}, "findability"),
        ({"candidates": [{}]}, "observations"),
        ({"maintenance_items": [item]}, "unknown repo"),
        ({"maintenance_items": [dict(item, repo="project", suggested_target="link/NOTES.md")]},
         "unsafe"),
    ]:
        ctl.atomic_write_json(opts[3], {**proposal, **update})
        with pytest.raises(ctl.MemoryCtlError, match=pattern):
            run(hub, "apply", *opts)
    ctl.atomic_write_json(opts[3], proposal)
    run(hub, "validate", *opts)
    (repo / NOTE).write_text("concurrent edit")
    with pytest.raises(ctl.MemoryCtlError, match="Source changed"):
        run(hub, "apply", *opts)
    assert not (hub / "state/repo_cursors_v2.json").exists()
    assert not (hub / "state/maintenance_queue_v2.json").exists()


def test_oversized_note_keeps_coverage_separate_and_restarts_on_changed_version(tmp_path):
    hub, repo = make_workspace(tmp_path)
    body = "".join(f"## Part {i}\nChanging evidence {i}\n" for i in range(6))
    (repo / NOTE).write_text(body)
    args = ["--path", NOTE, "--max-chars", "72"]
    first, opts = collect(hub, *args)
    key = first["sources"][0]["cursor_key"]
    run(hub, "apply", *opts)
    assert key not in ctl.current_cursor(hub)["files"]
    second, opts = collect(hub, *args)
    part = second["sources"][0]["section"]
    assert part["index"] == 2 and part["prior_review"]["duplication"] == "None."
    body = body.replace("evidence 0", "evidence A")
    (repo / NOTE).write_text(body)
    with pytest.raises(ctl.MemoryCtlError):
        run(hub, "apply", *opts)
    received = []
    for index in range(1, 10):
        packet, opts = collect(hub, *args)
        src = packet["sources"][0]
        received.append(src["content"])
        assert src["section"]["index"] == index
        assert len(src["content"]) <= 72
        run(hub, "apply", *opts)
        if packet["remaining_changed_files"] == 0:
            break
        assert key not in ctl.current_cursor(hub)["files"]
    assert "".join(received) == body
    current = ctl.current_cursor(hub)
    assert current["files"][key]["sha256"] == ctl.sha256_bytes(body.encode())
    assert key not in current["sections"]
    assert not collect(hub, *args)[0]["sources"]


def test_fair_routes_do_not_hide_an_exception_or_acknowledge_unread_children(tmp_path):
    hub, repo = make_workspace(tmp_path)
    sibling = tmp_path / "other"
    sibling.mkdir()
    register(hub, {"name": "other", "root": str(sibling)})
    other = sibling / "NOTES.md"
    other.write_text("## Answer\nOther project.\n")
    old = repo / NOTE
    old.write_text("## Answer\nAged pending choice.\n")
    os.utime(old, (1, 1))
    for i in range(12):
        child = repo / f"results/branch/runs/{i}/NOTES.md"
        child.parent.mkdir(parents=True)
        child.write_text("## Answer\n" + ("Withdrawn conclusion." if i == 0 else f"Variant {i}."))
    os.utime(repo / "results/branch/runs/0/NOTES.md", (2_000_000_000, 2_000_000_000))
    both, _ = collect(hub, "--max-files", "2", repo=None)
    assert {s["repo"] for s in both["sources"]} == {"project", "other"}
    batch, opts = collect(hub)
    selected = [s["relative_path"] for s in batch["sources"]]
    assert selected[0].endswith("/runs/0/NOTES.md")
    assert selected[1] == NOTE and len(selected) == 8
    assert sum(len(s["content"]) for s in batch["sources"]) <= 2 * ctl.WORKER_CHARS
    _, other_opts = collect(hub, repo="other")
    run(hub, "apply", *opts)
    run(hub, "apply", *other_opts)
    assert len(ctl.current_cursor(hub)["files"]) == 9
    following, _ = collect(hub)
    assert following["sources"]
    assert not set(selected) & {s["relative_path"] for s in following["sources"]}


def test_known_failures_remain_visible_without_idle_rescan(tmp_path):
    hub, repo = make_workspace(tmp_path)
    registry = hub / "config/repos.json"
    config = ctl.read_json(registry)
    config["repos"][0].update(output_roots=["legacy"], patterns=["**/NOTES.md"])
    ctl.atomic_write_json(registry, config)
    manifest = repo / "legacy/work/analysis_manifest.json"
    manifest.parent.mkdir(parents=True)
    manifest.write_text("{}")
    worker, opts = collect(hub)
    assert worker["inventory"] == "missing"
    assert worker["audit_inputs"]["manifest_count"] == 1
    proposal = ctl.read_json(opts[3])
    proposal["audit"] = "One schema failure. Producer follow-up pending."
    ctl.atomic_write_json(opts[3], proposal)
    run(hub, "apply", *opts)
    idle, _ = collect(hub)
    assert not idle["sources"] and not idle["audit_inputs"]["changed"]
    assert idle["audit_inputs"]["previous"] == proposal["audit"]
    manifest.write_text('{"new": true}')
    assert collect(hub)[0]["audit_inputs"]["changed"]


def test_deferred_issue_survives_rewording_and_named_variants_remain_distinct(tmp_path):
    hub, repo = make_workspace(tmp_path)
    issue = {"repo": "project", "issue_type": "missing_required_manifest",
             "suggested_target": NOTE, "rationale": "The named output lacks a record.",
             "protected_information": {"impact": "none"}}
    queue = hub / "state/maintenance_queue_v2.json"
    ctl.atomic_write_json(queue, {"schema_version": 1, "items": [
        {**issue, "idempotency_key": "prior", "status": "deferred"}]})
    (repo / NOTE).write_text("Reworded. The dependency is the same.")
    packet, opts = collect(hub, "--path", NOTE)
    proposal = ctl.read_json(opts[3])
    issue["source_ids"] = [packet["sources"][0]["source_id"]]
    proposal["maintenance_items"] = [issue, dict(issue, variant="alternative")]
    ctl.atomic_write_json(opts[3], proposal)
    run(hub, "apply", *opts)
    items = ctl.read_json(queue)["items"]
    assert len(items) == 2 and items[0]["status"] == "deferred" and items[1]["variant"] == "alternative"


def test_edit_resolution_verifies_exact_preimage_and_new_hash(tmp_path, monkeypatch):
    hub, repo = make_workspace(tmp_path)
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    monkeypatch.chdir(repo)
    packet, opts = collect(hub, "--path", NOTE)
    source = packet["sources"][0]
    item = {"repo": "project", "issue_type": "navigation", "source_ids": [source["source_id"]],
            "suggested_target": NOTE, "rationale": "Current link moved.",
            "protected_information": {"impact": "none"}}
    ctl.atomic_write_json(opts[3], {**ctl.read_json(opts[3]), "maintenance_items": [item]})
    run(hub, "apply", *opts)
    key = ctl.load_queue(hub)[1]["items"][0]["idempotency_key"]
    common = ["--repo", "project", "--idempotency-key", key, "--run-id", "owner"]
    run(hub, "queue-claim", *common)
    protect(hub, "project", NOTE, source["sha256"])
    (repo / NOTE).write_text("Updated current link.")
    finish = ["queue-finish", *common, "--status", "resolved", "--evidence", "Current link checked."]
    with pytest.raises(ctl.MemoryCtlError, match="result-sha256"):
        run(hub, *finish)
    run(hub, *finish, "--result-sha256", ctl.sha256_bytes((repo / NOTE).read_bytes()))
    assert ctl.load_queue(hub)[1]["items"][0]["status"] == "resolved"



def test_targeted_deployment_cannot_acknowledge_repository_validation(tmp_path, monkeypatch):
    hub, _ = make_workspace(tmp_path)
    monkeypatch.setattr(ctl, "audit_inputs", lambda *a: pytest.fail("unrelated audit read"))
    packet, opts = collect(hub, "--path", NOTE, "--max-chars", "400000")
    assert packet["targeted"] and "audit_inputs" not in packet
    proposal = ctl.read_json(opts[3])
    ctl.atomic_write_json(opts[3], {**proposal, "audit": "Unrelated checks"})
    with pytest.raises(ctl.MemoryCtlError, match="targeted"):
        run(hub, "apply", *opts)
    ctl.atomic_write_json(opts[3], proposal)
    run(hub, "apply", *opts)
    assert "checks" not in ctl.current_quality_audit(hub)
    assert not collect(hub, "--path", NOTE)[0]["sources"]


def test_tail_change_requires_explicit_dependency_review(tmp_path):
    hub, repo = make_workspace(tmp_path)
    body = "".join(f"## Part {i}\nEvidence {i}\n" for i in range(6))
    (repo / NOTE).write_text(body)
    args = ["--path", NOTE, "--max-chars", "50"]
    _, opts = collect(hub, *args)
    run(hub, "apply", *opts)
    (repo / NOTE).write_text(body + "## Limit\nClaim withdrawn.\n")
    packet, opts = collect(hub, *args)
    src = packet["sources"][0]
    assert src["section"]["index"] == 2 and src["section"]["check_dependencies"]
    with pytest.raises(ctl.MemoryCtlError, match="dependencies"):
        run(hub, "apply", *opts)
    proposal = ctl.read_json(opts[3])
    proposal["reviews"][src["source_id"]]["dependencies"] = "The original claim is now historical."
    ctl.atomic_write_json(opts[3], proposal)
    run(hub, "apply", *opts)


def test_current_change_precedes_older_warning_and_forbidden_paths_are_rejected(tmp_path):
    hub, repo = make_workspace(tmp_path)
    (repo / NOTE).write_text("## Warning\nWithdrawn conclusion.\n")
    new = repo / "docs/LESSONS.md"
    os.utime(new, ns=(2_100_000_000_000_000_000, 2_100_000_000_000_000_000))
    packet, _ = collect(hub)
    assert [s["relative_path"] for s in packet["sources"]] == ["docs/LESSONS.md", NOTE]
    with pytest.raises(ctl.MemoryCtlError):
        run(hub, "collect", "--output", hub / "state/decision_memory_v1.json")
    assert not (hub / "state/decision_memory_v1.json").exists()
