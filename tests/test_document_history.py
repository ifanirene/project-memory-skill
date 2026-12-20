"""Post-edit checks protect exact dirty sources, quotations and project boundaries."""
from pathlib import Path
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import document_history as history
import memoryctl as ctl


def checkout(tmp_path, monkeypatch):
    root, w = tmp_path / "owner", tmp_path / "hub"
    root.mkdir()
    monkeypatch.chdir(root)
    subprocess.run(["git", "init", "-q"], check=True)
    path = root / "NOTES.md"
    path.write_text("Initial reason\n")
    subprocess.run(["git", "add", "NOTES.md"], check=True)
    subprocess.run(["git", "-c", "user.name=Reviewer", "-c", "user.email=review@example.org",
                    "commit", "-q", "-m", "Initial note"], check=True)
    ctl.atomic_write_json(w / "config/repos.json", dict(schema_version=1, repos=[
        dict(name="repo", root=str(root), decision_patterns=["**/NOTES.md"])]))
    return w, path


def test_verified_original_private_dirty_copy_and_quoted_passages(tmp_path, monkeypatch):
    w, path = checkout(tmp_path, monkeypatch)
    git_id = ctl.sha256_bytes(path.read_bytes())
    assert "commit" in history.protect(w, "repo", path.name, git_id)
    path.write_text("Initial reason\nException\n")
    version = ctl.sha256_bytes(path.read_bytes())
    src = dict(kind="document", repo="repo", sha256=version, path=str(path))
    assert history.evidence(w, src, "Exception") == "current"
    ctl.atomic_write_json(w / "state/decision_memory_v1.json", dict(events=[dict(
        id="first", evidence=[dict(source_id="doc", source=src, quote="Exception")])]))
    saved = history.protect(w, "repo", path.name, version)
    assert saved == history.protect(w, "repo", path.name, version)
    copy = Path(saved["copy"])
    assert copy.stat().st_mode & 0o777 == 0o600 and copy.read_bytes() == path.read_bytes()
    path.write_text("Initial reason\n")
    assert history.evidence(w, src, "Exception") == "historical"
    report = history.evidence_report(w, "doc")
    assert report[0]["locator"] == {"copy": saved["copy"]}
    assert report[0]["status"] == "historical" and "Exception" not in str(report)
    with pytest.raises(ValueError, match="Lost cited"):
        history.verify(w, "repo", path.name, version)
    path.write_text("Exception\n")
    assert history.verify(w, "repo", path.name, version)["preserved_excerpts"] == 1
    copy.write_text("Other")
    assert history.evidence(w, src, "Exception") == "excerpt_only"
    path.write_text("Changed again")
    assert history.evidence(w, src, "Exception") == "unavailable"
    assert history.original(w, "repo", path.name, git_id) == b"Initial reason\n"
    with pytest.raises(ValueError, match="Concurrent"):
        history.protect(w, "repo", path.name, git_id)


def test_reject_sibling_nested_and_unsafe_recovery(tmp_path, monkeypatch):
    w, path = checkout(tmp_path, monkeypatch)
    root = path.parent
    sub = root / "nested"
    sub.mkdir()
    (sub / ".git").mkdir()
    (root / "link").symlink_to(tmp_path)
    for name in ("../NOTES.md", "nested/NOTES.md", "link/NOTES.md", str(path)):
        with pytest.raises(ValueError):
            history.target(w, "repo", name)
    copy = root / "test.bak"
    copy.write_bytes(path.read_bytes())
    copy.chmod(0o600)
    with pytest.raises(ValueError, match="private"):
        history.remember(w, "repo", path.name, ctl.sha256_bytes(copy.read_bytes()), dict(copy="test.bak"))
    monkeypatch.chdir(w)
    with pytest.raises(ValueError, match="owning"):
        history.protect(w, "repo", path.name, ctl.sha256_bytes(path.read_bytes()))
