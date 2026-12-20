from __future__ import annotations

import json
import hashlib
import re
import subprocess
import sys
from pathlib import Path


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "validate_analysis_manifest.py"


def test_completed_documented_template_passes(tmp_path: Path) -> None:
    doc = SCRIPT.parents[1] / "references" / "analysis_manifest.md"
    block = re.search(r"```json\n(.*?)\n```", doc.read_text(), re.S)
    assert block is not None
    value = json.loads(block.group(1))
    script = tmp_path / "analysis.py"
    script.write_text("print('example fixture')\n")
    value["execution"].update({
        "script": str(script),
        "script_sha256": hashlib.sha256(script.read_bytes()).hexdigest(),
        "working_directory": str(tmp_path),
        "git_commit": "test-fixture",
        "interpreter": sys.executable,
        "command": [sys.executable, str(script)],
    })
    # The optional relationship field must not be needed to validate this shape.
    value.pop("relationships")
    path = tmp_path / "analysis_manifest.json"
    path.write_text(json.dumps(value))
    result = subprocess.run([sys.executable, str(SCRIPT), str(path)],
                            text=True, capture_output=True, check=False)
    assert result.returncode == 0, result.stdout + result.stderr


def valid_manifest() -> dict:
    return {
        "schema_version": 1,
        "analysis_id": "T1-01",
        "variant_id": "shared_control_min200",
        "created_at": "2026-07-11T20:00:00Z",
        "provenance_mode": "native",
        "execution": {
            "command": ["python", "scripts/analysis.py", "--min-cells", "200"],
            "working_directory": "/repo",
            "script": "scripts/analysis.py",
            "script_sha256": "a" * 64,
            "git_commit": "abc123",
            "git_dirty": False,
            "interpreter": "/env/bin/python",
        },
        "inputs": [{"path": "/data/input.h5ad", "role": "input"}],
        "parameters": {"min_cells": 200},
        "outputs": {
            "directory": "results/goal/analysis/runs/shared_control_min200",
            "artifacts": ["summary.csv"],
        },
        "validation": {"status": "passed", "checks": ["row counts"]},
    }


def test_valid_manifest_passes(tmp_path: Path) -> None:
    path = tmp_path / "analysis_manifest.json"
    path.write_text(json.dumps(valid_manifest()))
    result = subprocess.run(
        [sys.executable, str(SCRIPT), str(path)],
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0
    assert "VALID" in result.stdout


def test_missing_execution_provenance_fails(tmp_path: Path) -> None:
    value = valid_manifest()
    del value["execution"]["script_sha256"]
    path = tmp_path / "analysis_manifest.json"
    path.write_text(json.dumps(value))
    result = subprocess.run(
        [sys.executable, str(SCRIPT), str(path)],
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 1
    assert "script_sha256" in result.stdout


def test_repo_discovers_both_output_roots_and_keeps_explicit_paths(tmp_path: Path) -> None:
    paths = [tmp_path / name / "branch" / "analysis_manifest.json"
             for name in ("results", "output", "legacy")]
    for path in paths:
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps(valid_manifest()))
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--repo", str(tmp_path), str(paths[2]), str(paths[0])],
        text=True, capture_output=True, check=False,
    )
    assert result.returncode == 0
    assert len(result.stdout.strip().splitlines()) == 3
    for path in paths:
        assert result.stdout.count(str(path)) == 1


def test_output_only_repository_cannot_hide_invalid_manifest(tmp_path: Path) -> None:
    path = tmp_path / "output" / "branch" / "analysis_manifest.json"
    path.parent.mkdir(parents=True)
    path.write_text("{}")
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--repo", str(tmp_path)],
        text=True, capture_output=True, check=False,
    )
    assert result.returncode == 1
    assert f"INVALID {path}" in result.stdout


def test_ignored_custom_roots_are_included_without_entering_other_projects(tmp_path):
    repo = tmp_path / "project"
    docs = repo / "analysis assets"
    docs.mkdir(parents=True)
    (repo / ".gitignore").write_text("analysis assets/\n")
    record = docs / "analysis_manifest.json"
    record.write_text(json.dumps(valid_manifest()))
    nested = docs / "nested"
    nested.mkdir()
    (nested / ".git").write_text("gitdir: elsewhere\n")
    (nested / record.name).write_text("{}")
    sibling = tmp_path / "sibling"
    sibling.mkdir()
    (sibling / record.name).write_text("{}")
    (repo / "output").symlink_to(sibling, target_is_directory=True)
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--repo", str(repo), "--output-root", docs.name,
         "--output-root", "unavailable"],
        text=True, capture_output=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"VALID {record}" in result.stdout and "INVALID" not in result.stdout
    assert f"SKIPPED {nested}" in result.stdout and f"SKIPPED {repo / 'output'}" in result.stdout
    assert f"SKIPPED {repo / 'unavailable'}" in result.stdout
    for blocked in (nested / record.name, sibling / record.name, repo / "output" / record.name):
        result = subprocess.run(
            [sys.executable, str(SCRIPT), "--scope", str(repo), str(blocked)],
            text=True, capture_output=True,
        )
        assert result.returncode != 0 and "SKIPPED" in result.stdout
        assert "INVALID" not in result.stdout


def test_explicit_scope_limits_discovery_and_invalid_hashes_stop_file_checks(tmp_path):
    (tmp_path / "output").mkdir()
    (tmp_path / "output" / "analysis_manifest.json").write_text("{}")
    selected = tmp_path / "selected.json"
    value = valid_manifest()
    value["outputs"]["sha256"] = {"summary.csv": "bad"}
    selected.write_text(json.dumps(value))
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--scope", str(tmp_path), "--verify-files", str(selected)],
        text=True, capture_output=True,
    )
    assert result.returncode == 1
    assert result.stdout.count("INVALID") == 1 and "outputs.sha256" in result.stdout
    assert "FILE_CHECK" not in result.stdout


def test_unsafe_output_roots_are_rejected(tmp_path):
    for path in ("../sibling", str(tmp_path.parent), "**"):
        result = subprocess.run(
            [sys.executable, str(SCRIPT), "--repo", str(tmp_path), "--output-root", path],
            text=True, capture_output=True,
        )
        assert result.returncode != 0 and "output directory" in result.stderr


def test_known_issues_match_only_this_repository_path_and_bytes(tmp_path):
    repo = tmp_path / "repo"
    root = repo / "output"
    root.mkdir(parents=True)
    path = root / "analysis_manifest.json"
    path.write_text("{}")
    inventory = tmp_path / "known.json"
    name = "output/analysis_manifest.json"
    known = {name: hashlib.sha256(path.read_bytes()).hexdigest()}
    inventory.write_text(json.dumps({"version": 1, "repos": {
        "registered": {"root": str(repo), "groups": {"legacy": {"sources": known}}},
        "other": {"root": str(tmp_path), "groups": {"legacy": {"sources": {"ignored": "x"}}}},
    }}))

    def run(code):
        result = subprocess.run(
            [sys.executable, str(SCRIPT), "--repo", str(repo), "--known-issues", str(inventory)],
            text=True, capture_output=True,
        )
        assert result.returncode == code, result.stdout + result.stderr
        body, summary = result.stdout.split("SCHEMA_SUMMARY ")
        return body, json.loads(summary)

    body, counts = run(1)
    assert body == "" and counts["known_invalid"] == 1 and counts["prior_not_seen"] == []
    path.write_text("[]")
    body, counts = run(1)
    assert counts["changed_invalid"] == 1 and f"INVALID {path}" in body
    path.write_text(json.dumps(valid_manifest()))
    body, counts = run(0)
    assert counts["now_valid"] == counts["valid"] == 1
    path.rename(tmp_path / "old.json")
    body, counts = run(0)
    assert counts["prior_not_seen"] == [name] and counts["now_valid"] == 0
    (repo / "results").mkdir()
    (repo / "results/analysis_manifest.json").write_text("{}")
    body, counts = run(1)
    assert counts["new_invalid"] == 1 and counts["known_invalid"] == 0
