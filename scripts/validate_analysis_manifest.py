#!/usr/bin/env python3
"""Validate Project Memory analysis manifests with only the standard library."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any

from repo_scope import owned_path, safe_files
from verify_manifest_files import verify_files


TOP_LEVEL_FIELDS = {
    "schema_version",
    "analysis_id",
    "variant_id",
    "created_at",
    "provenance_mode",
    "execution",
    "inputs",
    "parameters",
    "outputs",
    "validation",
}
EXECUTION_FIELDS = {
    "command",
    "working_directory",
    "script",
    "script_sha256",
    "git_commit",
    "git_dirty",
    "interpreter",
}
OUTPUT_FIELDS = {"directory", "artifacts"}


def _nonempty_string(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def validate_manifest(value: Any) -> list[str]:
    errors: list[str] = []
    if not isinstance(value, dict):
        return ["manifest must be a JSON object"]

    missing = TOP_LEVEL_FIELDS - set(value)
    if missing:
        errors.append(f"missing top-level fields: {sorted(missing)}")
    if type(value.get("schema_version")) is not int or value["schema_version"] != 1:
        errors.append("schema_version must be 1")
    for field in ("analysis_id", "variant_id", "created_at"):
        if not _nonempty_string(value.get(field)):
            errors.append(f"{field} must be a non-empty string")
    created_at = value.get("created_at")
    if _nonempty_string(created_at):
        try:
            datetime.fromisoformat(created_at.replace("Z", "+00:00"))
        except ValueError:
            errors.append("created_at must be an ISO-8601 timestamp")
    if value.get("provenance_mode") not in ("native", "reconstructed"):
        errors.append("provenance_mode must be native or reconstructed")

    execution = value.get("execution")
    if not isinstance(execution, dict):
        errors.append("execution must be an object")
    else:
        missing_execution = EXECUTION_FIELDS - set(execution)
        if missing_execution:
            errors.append(f"missing execution fields: {sorted(missing_execution)}")
        command = execution.get("command")
        if not (
            isinstance(command, list)
            and command
            and all(_nonempty_string(part) for part in command)
        ):
            errors.append("execution.command must be a non-empty string array")
        for field in (
            "working_directory",
            "script",
            "script_sha256",
            "git_commit",
            "interpreter",
        ):
            if not _nonempty_string(execution.get(field)):
                errors.append(f"execution.{field} must be a non-empty string")
        script_hash = execution.get("script_sha256")
        if (
            value.get("provenance_mode") == "native"
            and _nonempty_string(script_hash)
            and (
                len(script_hash) != 64
                or any(char not in "0123456789abcdefABCDEF" for char in script_hash)
            )
        ):
            errors.append("native execution.script_sha256 must be a SHA-256 hex digest")
        if not isinstance(execution.get("git_dirty"), bool):
            errors.append("execution.git_dirty must be boolean")

    if not isinstance(value.get("inputs"), list):
        errors.append("inputs must be an array")
    if not isinstance(value.get("parameters"), dict):
        errors.append("parameters must be an object of resolved parameters")

    outputs = value.get("outputs")
    if not isinstance(outputs, dict):
        errors.append("outputs must be an object")
    else:
        missing_outputs = OUTPUT_FIELDS - set(outputs)
        if missing_outputs:
            errors.append(f"missing outputs fields: {sorted(missing_outputs)}")
        if not _nonempty_string(outputs.get("directory")):
            errors.append("outputs.directory must be a non-empty string")
        artifacts = outputs.get("artifacts")
        if not (
            isinstance(artifacts, list)
            and all(_nonempty_string(item) for item in artifacts)
        ):
            errors.append("outputs.artifacts must be a string array")
        if "sha256" in outputs:
            hashes = outputs["sha256"]
            if not isinstance(hashes, dict) or any(
                not _nonempty_string(name) or not isinstance(digest, str)
                or not re.fullmatch("[a-fA-F0-9]{64}", digest)
                for name, digest in hashes.items()
            ):
                errors.append("outputs.sha256 must map artifact paths to SHA-256 hex digests")

    validation = value.get("validation")
    if not isinstance(validation, dict):
        errors.append("validation must be an object")
    elif validation.get("status") not in ("passed", "failed", "partial", "not_run"):
        errors.append("validation.status must be passed, failed, partial, or not_run")
    return errors


def output_patterns(extra=(), names=("analysis_manifest.json",)) -> list[str]:
    """Share literal roots between the structural audit and schema discovery."""
    patterns = []
    for name in ("results", "output", *extra):
        path = Path(name)
        if (not path.parts or path.is_absolute() or ".." in path.parts
                or any(p.casefold() == ".git" for p in path.parts)
                or any(c in str(path) for c in "*?[")):
            raise ValueError(f"Expected a repository-relative output directory: {name!r}")
        patterns.extend(f"{path}/**/{leaf}" for leaf in names)
    return patterns


def discover(repo: Path, output_roots=(), skipped=None) -> list[Path]:
    files = safe_files(repo, output_patterns(output_roots), skipped)
    if skipped is not None:
        for name in output_roots:
            try:
                path = owned_path(repo, Path(name))
                if path is not None and not path.is_dir():
                    skipped.append(path)
            except OSError:
                skipped.append(repo / name)
    return files


def known_issues(path: Path, root: Path) -> dict[str, str]:
    """A previous error at these exact bytes can be summarized, never waived."""
    data = json.loads(path.read_text())
    if data["version"] != 1:
        raise ValueError("Unsupported manifest issue inventory")
    return {name: digest for repo in data["repos"].values() if repo["root"] == str(root)
            for group in repo["groups"].values() for name, digest in group["sources"].items()}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("paths", nargs="*", type=Path)
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument("--repo", type=Path,
                       help="Check this repository's results/ and output/ plus explicit paths.")
    scope.add_argument("--scope", type=Path,
                       help="Constrain explicit manifests and dependencies without discovery.")
    parser.add_argument("--output-root", action="append", default=[],
                        help="Additional directory relative to --repo, including ignored outputs. Repeatable.")
    parser.add_argument("--known-issues", type=Path,
                        help="Summarize unchanged schema failures against a private inventory.")
    parser.add_argument("--verify-files", action="store_true",
                        help="Also check declared files and bounded hashes; does not rerun analyses.")
    parser.add_argument("--hash-max-bytes", type=int, default=50_000_000,
                        help="Maximum file size to hash in --verify-files mode (default 50 MB).")
    args = parser.parse_args()
    if args.hash_max_bytes < 0:
        parser.error("--hash-max-bytes must be nonnegative")

    if (args.output_root or args.known_issues) and not args.repo:
        parser.error("--output-root and --known-issues require --repo")
    if args.scope and not args.paths:
        parser.error("--scope requires explicit manifest paths")
    root = args.repo or args.scope
    if root:
        root = root.expanduser().resolve()
        if not root.is_dir():
            parser.error(f"Repository directory unavailable: {root}")

    # Do not resolve manifest paths before checking ownership. Links can point
    # outside the checkout. Positional paths retain their normal cwd semantics.
    paths = {path.expanduser().absolute() for path in args.paths}
    skipped = []
    known = {}
    if args.repo:
        try:
            if args.known_issues:
                known = known_issues(args.known_issues, root)
            paths.update(discover(root, args.output_root, skipped))
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            parser.error(str(exc))
        for path in skipped:
            print(f"SKIPPED {path} (link, nested project or inaccessible path)")
    if not paths and not args.known_issues:
        print("No analysis_manifest.json files found in the checked scope.")
        return 0

    failed = 0
    summary = dict(valid=0, known_invalid=0, changed_invalid=0, new_invalid=0,
                   now_valid=0, skipped=len(skipped))
    cwd = Path.cwd()
    for path in sorted(paths):
        boundary = root or (cwd if path.is_relative_to(cwd) and (cwd / ".git").exists()
                            else path.parent)
        expected = actual = None
        try:
            if owned_path(boundary, path) is None:
                print(f"SKIPPED {path} (outside scope, link or nested project)")
                summary["skipped"] += 1
                failed += 1
                continue
            if not path.is_file():
                raise OSError("Missing manifest or not a regular file")
            raw = path.read_bytes()
            if known:
                expected = known.pop(str(path.relative_to(root)), None)
                actual = hashlib.sha256(raw).hexdigest()
            value = json.loads(raw)
        except OSError as exc:
            print(f"SKIPPED {path} ({exc})")
            summary["skipped"] += 1
            failed += 1
            continue
        except ValueError as exc:
            errors = [f"could not read valid JSON: {exc}"]
        else:
            errors = validate_manifest(value)
        if errors:
            failed += 1
            if expected and expected == actual:
                summary["known_invalid"] += 1
                continue
            summary["changed_invalid" if expected else "new_invalid"] += 1
            print(f"INVALID {path}")
            for error in errors:
                print(f"- {error}")
        else:
            summary["valid"] += 1
            if expected:
                summary["now_valid"] += 1
            if not args.known_issues or expected:
                print(f"VALID {path}")
            if args.verify_files:
                report = verify_files(value, args.hash_max_bytes, scope=boundary)
                report["manifest"] = str(path)
                print("FILE_CHECK " + json.dumps(report, ensure_ascii=False))
                if report["failures"]:
                    failed += 1
    if args.known_issues:
        summary["prior_not_seen"] = sorted(known)
        print("SCHEMA_SUMMARY " + json.dumps(summary, ensure_ascii=False))
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
