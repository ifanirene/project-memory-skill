"""Bounded read-only checks of files declared by an analysis manifest.

Inputs: manifest object; outputs: drift/missing/not_checked/verified findings.
Parameters: byte limit for hashing (default supplied by CLI). No scientific rerun.
Dependencies: Python standard library. Usage: validate_analysis_manifest --verify-files.
"""
from __future__ import annotations

import hashlib
from pathlib import Path
import re

from repo_scope import owned_path


def _output_hashes(manifest: dict, checks: list) -> dict:
    """Match recorded identities to listed artifacts by full path, never basename."""
    outputs = manifest["outputs"]
    cwd = Path(manifest["execution"]["working_directory"])
    directory = cwd / outputs["directory"]
    hashes = {directory / item: set() for item in outputs["artifacts"]}
    # Native writers use outputs.sha256. Older writers store the same values
    # either as named maps or as records with path and sha256 fields.
    names = ("sha256", "hashes", "checksums", "file_hashes", "artifact_sha256",
             "sha256_by_artifact", "content_sha256", "output_hashes", "file_records",
             "files", "inventory", "file_inventory", "artifact_fingerprints")
    sources = [outputs[k] for k in names if k in outputs]
    sources.extend(manifest[k] for k in ("output_sha256", "output_hashes") if k in manifest)
    if "primary_report_sha256" in outputs:
        sources.append([{"path": outputs.get("primary_report"), "sha256": outputs["primary_report_sha256"]}])
    unmatched = 0
    for source in sources:
        if isinstance(source, dict):
            records = source.items()
        elif isinstance(source, list):
            records = ((r.get("path"), r["sha256"]) for r in source
                       if isinstance(r, dict) and "sha256" in r)
        else:
            unmatched += 1
            continue
        for name, value in records:
            if not isinstance(name, str) or not name:
                unmatched += 1
                continue
            matches = {path for path in (directory / name, cwd / name) if path in hashes}
            if len(matches) != 1:
                unmatched += 1
                continue
            hashes[matches.pop()].add(value.lower() if isinstance(value, str) else "")
    if unmatched:
        checks.append({"role": "output", "status": "not_checked", "count": unmatched,
                       "reason": "Output hash records lack an unambiguous listed artifact"})
    return hashes


def verify_files(manifest: dict, max_hash_bytes: int, *, scope: Path | None = None) -> dict:
    """Callers handling untrusted manifests must pass their own repository root."""
    execution = manifest["execution"]
    cwd = Path(execution["working_directory"])
    checks = []

    def inspect(path_value, role, expected_hash=None, expected_size=None):
        if not isinstance(path_value, (str, Path)) or not path_value or "\0" in str(path_value):
            checks.append({"role": role, "status": "not_checked", "reason": "Invalid file path"})
            return
        path = Path(path_value)
        if not path.is_absolute():
            if not cwd.is_absolute():
                checks.append({"path": str(path), "role": role, "status": "not_checked",
                               "reason": "Working directory is not absolute"})
                return
            path = cwd / path
        result = {"path": str(path), "role": role}
        try:
            if scope is not None and owned_path(scope, path) is None:
                checks.append({**result, "status": "not_checked",
                               "reason": "Outside repository scope, link or nested project"})
                return
            if path.is_dir():
                checks.append({**result, "status": "not_checked", "exists": True,
                               "reason": "Directory exists; contents and identity not verified"})
                return
            if not path.is_file():
                checks.append({**result, "status": "missing", "reason": "Declared file absent"})
                return
            size = path.stat().st_size
            result["size_bytes"] = size
            if expected_size is not None and size != expected_size:
                checks.append({**result, "status": "drift", "reason": "Size differs",
                               "expected_size_bytes": expected_size})
                return
            if expected_hash is None:
                checks.append({**result, "status": "not_checked", "exists": True,
                               "reason": "No declared content hash; existence verified only"})
                return
            if not isinstance(expected_hash, str) or not re.fullmatch("[a-fA-F0-9]{64}", expected_hash):
                checks.append({**result, "status": "not_checked", "exists": True,
                               "reason": "Invalid or conflicting SHA-256 declaration"})
                return
            expected_hash = expected_hash.lower()
            if size > max_hash_bytes:
                checks.append({**result, "status": "not_checked", "exists": True,
                               "reason": "Hash skipped: exceeds byte limit"})
                return
            digest = hashlib.sha256()
            with path.open("rb") as handle:
                remaining = size
                while remaining:
                    block = handle.read(min(1024 * 1024, remaining))
                    if not block:
                        break
                    digest.update(block)
                    remaining -= len(block)
                if remaining or path.stat().st_size != size:
                    checks.append({**result, "status": "not_checked", "reason": "File changed during read"})
                    return
            actual = digest.hexdigest()
            checks.append({**result, "status": "verified" if actual == expected_hash else "drift",
                           "sha256": actual, "expected_sha256": expected_hash,
                           "reason": "Content hash matches" if actual == expected_hash else "Content hash differs"})
        except OSError as exc:
            checks.append({**result, "status": "not_checked", "reason": str(exc)})

    inspect(execution["script"], "entrypoint", execution["script_sha256"])
    if execution.get("implementation_script"):
        inspect(execution["implementation_script"], "implementation",
                execution.get("implementation_script_sha256"))
    steps = execution.get("step_scripts", [])
    for item in steps if isinstance(steps, list) else [None]:
        if not isinstance(item, dict):
            checks.append({"role": "step_script", "status": "not_checked",
                           "reason": "Expected script record"})
            continue
        inspect(item.get("script"), "step_script", item.get("script_sha256"))
    for item in manifest["inputs"]:
        if not isinstance(item, dict) or not item.get("path"):
            checks.append({"role": "input", "status": "not_checked",
                           "reason": "Input record lacks a path"})
            continue
        inspect(item["path"], "input", item.get("sha256"), item.get("size_bytes"))
    for path, hashes in _output_hashes(manifest, checks).items():
        inspect(path, "output", next(iter(hashes), None) if len(hashes) <= 1 else "")
    return {
        "claim": "Declared-file verification only; not proof of reproducibility",
        "max_hash_bytes": max_hash_bytes, "checks": checks,
        "failures": sum(c["status"] in {"missing", "drift"} for c in checks),
        "not_checked": sum(c.get("count", 1) for c in checks if c["status"] == "not_checked"),
        "scope": str(scope) if scope is not None else None,
        "not_verified": [
            "Historical code recovery from Git, dirty diff, or code snapshots",
            "Dependency/environment identity and external service versions",
            "Parameter completeness and scientific correctness",
            "Output content identity without recorded output hashes",
            "Large input hashes above the configured byte limit",
            "Execution or numerical reproduction of results",
        ],
    }
