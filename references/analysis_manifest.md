# Analysis Manifest Contract

Use `analysis_manifest.json` as the machine-readable execution record for a
provenance-sensitive analysis variant. Keep scientific interpretation and the
choice of the preferred variant in the parent `NOTES.md`.

## Decision rule

Require a manifest when any of these is true:

- the run is part of a parameter sweep, sensitivity analysis, model comparison,
  or repeated tailored rerun
- thresholds, controls, cell/sample subsets, statistical models, random seeds,
  normalization, smoothing, or other choices can change the result
- the workflow is multi-step, expensive, stochastic, or used downstream
- several inputs or external inputs make reconstruction non-obvious
- one result is selected from competing variants for a maintained conclusion

Do not require a new manifest when the task is only:

- color, font, label, legend, panel layout, or file-format adjustment
- deterministic copying, renaming, or conversion with no analytical change
- a transient diagnostic that creates no maintained result

A decorative output should point to the analytical variant that supplied its
data. If a nominally decorative rerun changes a subset, threshold,
transformation, fitted curve, or statistical result, treat it as analytical.

Generic examples:

- cluster parameter searches, mediation variants, shared-control matching,
  permutation analyses, and condition-specific inferential summaries require
  manifests
- a PDF export, palette change, label adjustment, or manuscript panel layout
  does not require a separate manifest when its source analytical variant is
  already identified
- trajectory smoothing, fate-axis changes, or cell-type exclusions require a
  manifest when they change the scientific curve or interpretation, even when
  the output is a figure

## Storage contract

Give every maintained analytical execution an immutable, meaningfully named
variant directory:

```text
results/<goal>/<analysis>/runs/<meaningful-variant>/
├── analysis_manifest.json
└── <generated artifacts>
```

Do not reuse a successful variant directory for an execution with different
code, inputs, environment, or resolved parameters. Add a semantic suffix or a
run-date suffix when the same parameter label is executed again.

Track `analysis_manifest.json` in Git even when generated outputs are ignored.
Use `.gitignore` rules equivalent to:

```gitignore
/results/**
!/results/**/
!/results/**/NOTES.md
!/results/**/analysis_manifest.json
```

## Schema template

This is a template, not a record of an executed run. Replace placeholder paths,
commands, hashes, and example results with actual execution facts before use.
`script_sha256` must contain the script's actual 64-character hexadecimal hash
for a native manifest. Never copy a demonstration hash into a real record.

All top-level fields below are required except `relationships`, which is
optional. Pipelines may add fields but must not rename required fields.

```json
{
  "schema_version": 1,
  "analysis_id": "T8-06",
  "variant_id": "shared_control_min200",
  "created_at": "2026-07-11T20:00:00Z",
  "provenance_mode": "native",
  "execution": {
    "command": ["python", "scripts/analysis.py", "--min-cells", "200"],
    "working_directory": "/absolute/repo/path",
    "script": "scripts/analysis.py",
    "script_sha256": "<64-character sha256>",
    "git_commit": "<commit sha>",
    "git_dirty": false,
    "interpreter": "/absolute/path/to/python"
  },
  "inputs": [
    {
      "path": "/path/to/input.h5ad",
      "role": "single-cell input",
      "size_bytes": 123,
      "mtime_utc": "2026-07-11T19:00:00Z",
      "sha256": null
    }
  ],
  "parameters": {
    "min_cells": 200,
    "control_mode": "shared"
  },
  "outputs": {
    "directory": "results/goal/analysis/runs/shared_control_min200",
    "artifacts": ["summary.csv", "figure.pdf"]
  },
  "validation": {
    "status": "passed",
    "checks": ["row counts", "focused tests"]
  },
  "relationships": {
    "derived_from": null,
    "supersedes": "shared_control_min100"
  }
}
```

Record all resolved parameters, including defaults. Use SHA-256 for scripts
and reasonably sized inputs. For very large inputs, record path, size,
modification time and a stable dataset identifier. Add a checksum when practical.
For output identity, set the optional `outputs.sha256` map. Use exact
`outputs.artifacts` paths as keys and the files' SHA-256 hex digests as values.

Write the manifest only after the run succeeds and validation is known. Write
atomically so a partial run cannot look complete. Validate it with
`scripts/validate_analysis_manifest.py`.

## Bounded checks

`--repo <root>` discovers manifests in `results/` and `output/`, including
ignored files. Add one `--output-root <relative-directory>` per additional
registered output root. The monitored bootstrap audit accepts the same roots.
Both skip links and nested repositories. A skipped directory limits coverage.

For scheduled inventory, `--known-issues <hub>/config/manifest-issues.json`
groups identical historical failures by repository, path and content hash.
It still validates each file and returns failure for any invalid record.
Review changed or new errors with the generating pipeline's owner. A previous
path absent from this scan remains unverified.

To check specific current variants, run from the owning repository.

```sh
python "$skill_dir/scripts/validate_analysis_manifest.py" --scope . --verify-files path/to/analysis_manifest.json
```

`--scope` limits both the named manifests and their dependencies without scanning
other variants. Use the worker's actual root even for a manifest that declares
another working directory. Without either root flag, an explicit path uses the
current Git root when invoked there, or the manifest's parent otherwise.
The verifier checks paths before accessing files.
It compares listed hashes up to `--hash-max-bytes` per file (default 50 MB).
It can also read older per-path maps and file records with `path` and `sha256`.
Ambiguous hashes, unlisted outputs, missing hashes, large files and out-of-scope
dependencies stay `not_checked`. Missing local files and drift fail verification.

`VALID` describes schema only. Keep file identity, historical reconstruction,
environment recovery, numerical reproduction and scientific validity separate.

## Relationship to `NOTES.md`

Do not duplicate the command, complete parameter map, input inventory, or
artifact inventory in `NOTES.md` when a valid manifest exists. Keep only:

- which analytical variant is currently preferred
- why it was selected over retained alternatives
- the scientific answer and supporting evidence
- trust limitations and the next decision
- links to the relevant variant directories or manifests

## Existing repositories

Do not demand manifests for every historical folder. Prioritize active and
scientifically important branches that meet the decision rule.

- If a real rerun is planned, let the pipeline write a native manifest.
- If exact legacy facts are recoverable, a backfill may use
  `"provenance_mode": "reconstructed"` and must state unknowns explicitly.
- Do not invent resolved defaults, hashes, timestamps, or validation.
- Until a missing manifest can be recovered, do not delete the only remaining
  reproducibility facts from a legacy note.
