"""Opt-in file verification reports real drift without reading large data."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from verify_manifest_files import verify_files
from test_validate_analysis_manifest import valid_manifest, SCRIPT


def fixture(tmp_path):
    manifest = valid_manifest()
    script = tmp_path / "analysis.py"
    script.write_text("pass\n")
    source = tmp_path / "input.csv"
    source.write_text("old\n")
    manifest["execution"].update(working_directory=str(tmp_path), script="analysis.py",
                                 script_sha256=hashlib.sha256(script.read_bytes()).hexdigest())
    manifest["inputs"] = [{"path": "input.csv", "size_bytes": source.stat().st_size,
                           "sha256": hashlib.sha256(source.read_bytes()).hexdigest()}]
    manifest["outputs"] = {"directory": "output", "artifacts": ["result.csv"]}
    return manifest, source


def test_actual_hash_drift_and_missing_output_make_opt_in_cli_fail(tmp_path):
    manifest, source = fixture(tmp_path)
    source.write_text("new\n")
    path = tmp_path / "analysis_manifest.json"
    path.write_text(json.dumps(manifest))
    normal = subprocess.run([sys.executable, str(SCRIPT), str(path)], capture_output=True, text=True)
    assert normal.returncode == 0
    result = subprocess.run([sys.executable, str(SCRIPT), str(path), "--verify-files"],
                            capture_output=True, text=True)
    assert result.returncode == 1
    report = json.loads(result.stdout.split("FILE_CHECK ", 1)[1])
    assert report["failures"] == 2
    assert {c["status"] for c in report["checks"]} == {"verified", "drift", "missing"}
    assert "not proof" in report["claim"]


def test_large_file_is_not_read_and_absent_hash_is_not_full_verification(tmp_path, monkeypatch):
    manifest, source = fixture(tmp_path)
    (tmp_path / "output").mkdir()
    (tmp_path / "output/result.csv").write_text("saved result")
    original = Path.open

    def guarded(path, *args, **kwargs):
        if path == source:
            raise AssertionError("Above-limit input was opened")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", guarded)
    report = verify_files(manifest, 2)
    assert report["failures"] == 0
    input_check = next(c for c in report["checks"] if c["role"] == "input")
    assert input_check["status"] == "not_checked" and "byte limit" in input_check["reason"]
    output_check = next(c for c in report["checks"] if c["role"] == "output")
    assert output_check["exists"] is True
    assert output_check["status"] == "not_checked"


def test_directory_artifacts_and_inputs_exist_without_content_verification(tmp_path):
    manifest, _ = fixture(tmp_path)
    (tmp_path / "dataset").mkdir()
    (tmp_path / "output" / "curation").mkdir(parents=True)
    manifest["inputs"] = [{"path": "dataset"}]
    manifest["outputs"]["artifacts"] = ["curation"]
    report = verify_files(manifest, 50_000_000)
    assert report["failures"] == 0
    for check in report["checks"]:
        if check["role"] in {"input", "output"}:
            assert check["status"] == "not_checked" and check["exists"]
            assert "Directory exists" in check["reason"]


def test_scope_guards_every_file_role_before_metadata_or_content_reads(tmp_path, monkeypatch):
    root = tmp_path / "repo"
    root.mkdir()
    manifest, source = fixture(root)
    external = tmp_path / "sibling"
    external.mkdir()
    linked = root / "link"
    linked.symlink_to(external, target_is_directory=True)
    nested = root / "embedded"
    (nested / ".git").mkdir(parents=True)
    forbidden = [external / "input", linked / "input", nested / "input",
                 root / ".." / "sibling" / "input", root / ".git" / "config"]
    script_hash = manifest["execution"]["script_sha256"]
    manifest["execution"].update(script=str(forbidden[0]), implementation_script=str(forbidden[1]),
                                 step_scripts=[{"script": str(forbidden[2])}])
    manifest["inputs"].extend({"path": str(path), "sha256": script_hash} for path in forbidden)
    manifest["outputs"] = {"directory": "output", "artifacts": [str(p) for p in forbidden]}
    original_stat, original_open = Path.stat, Path.open

    def check(path):
        assert path not in forbidden
        assert not path.is_relative_to(external)

    def stat(path, *args, **kwargs):
        check(path)
        return original_stat(path, *args, **kwargs)

    def opened(path, *args, **kwargs):
        check(path)
        return original_open(path, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", stat)
    monkeypatch.setattr(Path, "open", opened)
    report = verify_files(manifest, 1024, scope=root)
    assert report["failures"] == 0 and report["not_checked"] == 13
    for row in report["checks"]:
        if row["path"] == str(source):
            assert row["status"] == "verified"
        else:
            assert row["status"] == "not_checked" and "scope" in row["reason"]
            assert "exists" not in row


def test_declared_output_hashes_cover_exact_artifacts_and_detect_drift(tmp_path):
    manifest, _ = fixture(tmp_path)
    output = tmp_path / "output"
    (output / "sub").mkdir(parents=True)
    paths = ["result.csv", "sub/result.csv", "other.csv"]
    for item in paths:
        (output / item).write_text(item)
    hashes = {item: hashlib.sha256(item.encode()).hexdigest().upper() for item in paths}
    manifest["outputs"].update(artifacts=paths, sha256={paths[0]: hashes[paths[0]]},
                               file_records=[{"path": str(output / paths[1]), "sha256": hashes[paths[1]]}])
    manifest["output_sha256"] = {paths[2]: hashes[paths[2]]}
    (output / paths[1]).write_text("changed")
    path = tmp_path / "analysis_manifest.json"
    path.write_text(json.dumps(manifest))
    result = subprocess.run([sys.executable, str(SCRIPT), "--scope", str(tmp_path),
                             "--verify-files", str(path)], capture_output=True, text=True)
    report = json.loads(result.stdout.split("FILE_CHECK ", 1)[1])
    assert result.returncode == 1 and report["failures"] == 1 and report["not_checked"] == 0
    assert [row["status"] for row in report["checks"] if row["role"] == "output"] == [
        "verified", "drift", "verified"]


def test_conflicting_or_unlisted_output_hashes_remain_unchecked(tmp_path):
    manifest, _ = fixture(tmp_path)
    (tmp_path / "output").mkdir()
    (tmp_path / "output/result.csv").write_text("unexpected")
    manifest["outputs"]["sha256"] = {"result.csv": "a" * 64}
    manifest["output_hashes"] = {"result.csv": "b" * 64, "missing.csv": "a" * 64}
    report = verify_files(manifest, 200, scope=tmp_path)
    assert report["not_checked"] == 2 and report["failures"] == 0
    assert all("sha256" not in row for row in report["checks"] if row["role"] == "output")
