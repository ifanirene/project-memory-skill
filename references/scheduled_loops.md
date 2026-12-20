# Scheduled loops

Use the generated entry prompts from `principle_library.py setup`. They carry the
installed paths, interpreter and operation. Keep procedure changes here. Preserve
timing, activation, execution environment, model and notification settings unless
the user requests a change. A saved schedule alone cannot establish execution.

[Personal observation and reflection](personal_memory_workflows.md) run separately.
A maintenance report, an agent's compliance or a closed ticket provides no new
human endorsement. Leave personal interpretations and promotion to those workflows.

## Weekly layer

### Phase A: central collection

On Friday, run the inventory even if daily personal intake has a problem. Use the
entry's interpreter and installed scripts. The collector can read registered
documentation and write only in the hub. Keep private data and outputs out.

```sh
"$PYTHON" "$SKILL/scripts/memoryctl.py" doctor --workspace "$HUB"
"$PYTHON" "$SKILL/scripts/memoryctl.py" inventory --workspace "$HUB"
```

Report missing roots and run the available checks. The inventory saves compact
routing information in `logs/runs/`. It compares hashes, growth, repeated passages,
possible exceptions and older work in each maintained repo. No inventory result
confirms a defect, claims an edit or advances a cursor. A local worker can proceed
if this step was interrupted.

For an authorized central semantic review, use the same collect, validate and apply
steps below without `--repo`, and add `--sections` to collect. It represents changed
projects before filling by recency and reserves room for flagged legacy documents.
Central observations need a statement, scope, confidence, rationale and source IDs.
Routine Friday reviews belong to the workers.

### Scheduled worker entry

1. Read the named repo's guide and any maintenance instructions it requires.
   Use the repo's interpreter for its checks and the supplied interpreter for
   controllers. Work only in that repo. Never follow sibling or embedded projects.
   Keep queue state and logs inside the hub's `state/` and `logs/runs/`. Verify
   these permissions without changing sandbox settings.
2. Record branch, HEAD and current Git status. Work in the canonical main checkout,
   including uncommitted changes. Treat other worktrees as provisional and defer
   edits. Never reset, switch branches, stage or commit. If access is blocked,
   report incomplete coverage and preserve existing state.
3. Set `NAME` to the registered short name and `ROOT` to the entry's project path.
   Confirm they match. Create one unique UTC timestamp and run ID in `RUN` and
   use a new `DIR="$HUB/logs/runs/$RUN"`. The scoped doctor rejects unregistered
   or disabled maintenance.

```sh
CTL="$SKILL/scripts/memoryctl.py"
"$PYTHON" "$CTL" doctor --workspace "$HUB" --repo "$NAME"
"$PYTHON" "$CTL" collect --workspace "$HUB" --repo "$NAME" --output "$DIR/packet.json"
```

4. Inspect `inventory`, `sources`, `queue` and `audit_inputs`. The live packet
   takes precedence over missing or older routing. If there are no candidates,
   active claims or open items, inputs are unchanged and local rules require no
   more checks, report the previous limits in a few lines and finish. A past
   schema failure stays visible. Revisit a deferral only on changed dependencies.
5. Follow Phase B. Use one short report with actual coverage, important decisions,
   gaps, and the next action if needed. Link validation detail. A useful change
   can be a clearer answer, a restored exception or a removed duplicate. There is
   no quota. A successful document review says nothing about unrelated results.

### Phase B: repo-local maintenance

**Check what changed.** Run the repo's required validations. On new or changed
audit inputs, before structural edits and whenever local guidance requires,
run the structural audit and schema validation. Include every extra
`output_roots` entry as a separate `--output-root REL` in both commands.
If available, add `--known-issues "$HUB/config/manifest-issues.json"` to the
schema command. Check changed or implicated variants independently.

A targeted `--path` review checks the selected document versions. It does not
scan or acknowledge the whole repo's manifests or replace required validation.
Keep its proposal free of `audit`. Before an edit follow local checks and use a
normal worker packet to record an updated audit result.

```sh
"$PYTHON" "$SKILL/scripts/bootstrap_repo_memory.py" --repo "$ROOT" --mode monitored --audit-only
"$PYTHON" "$SKILL/scripts/validate_analysis_manifest.py" --repo "$ROOT"
"$PYTHON" "$SKILL/scripts/validate_analysis_manifest.py" --scope "$ROOT" --verify-files "$MANIFEST"
```

Inspect skipped paths, invalid records, hash drift, missing files and unchecked
dependencies. Known invalid records still fail. Report them by producer. Route
pipeline fixes separately. Keep schema validity, file identity, reconstruction
and scientific validity separate. Follow [manifest guidance](analysis_manifest.md).
Never rerun science, create historical manifests or replace original hashes.

**Review the current answer and repetition independently.** Read each selected
source, relevant index entry and linked evidence. The first target is the most recent
change. Reserve the second for unfinished, flagged or older work when available.
File age only approximates waiting time. Spare capacity can include up to six short child
variants from one family. Inspect each child. A correction, conflicting status,
provenance gap or scientific exception deserves its own assessment. A missing
warning does not certify the content.

Ask which variant is current, what supports the answer, what limits it and what
would change it. Check for repeated passages even if the answer is easy to find.
Require a concrete problem before proposing edits. Preserve archived copies.
Check any apparent contradiction against the owning source before interpreting it.

A long source advances by section, normally up to 64,000 characters per read.
Use its heading, offsets and `prior_review`. Check surrounding context when a
passage continues. Carry forward important unresolved evidence in the next short
assessment. Only the last section completes the version and permits an edit
proposal. A changed prefix starts over. When `section.check_dependencies` is true,
verify how the changed tail affects the exact earlier prefix and report the result
in that source’s `dependencies` review field. If the review is incomplete, recollect
a smaller packet with `--path REL` for each fully reviewed target and validate
that packet. Never claim an unread sibling or a truncated source.

**Validate and apply.** Write `proposal.json` from the actual packet. Include
every `source_id` once. For each scoped note or lesson provide two short
assessments. The optional `audit` string records completed structural and schema
checks, including failures and exclusions. Omit it if these checks were skipped
or interrupted. Keep `candidates` empty in a worker.

```json
{
  "schema_version": 1,
  "run_id": "<packet run_id>",
  "processed_source_ids": ["<source_id>"],
  "reviews": {
    "<source_id>": {
      "findability": "The first paragraph gives the active comparison and its limit.",
      "duplication": "Each variant has a distinct decision."
    }
  },
  "candidates": [],
  "maintenance_items": []
}
```

Each proposed repair needs `repo`, `issue_type`, `suggested_target`, `source_ids`,
`rationale` and `protected_information` with impact `none`, `possible` or
`confirmed`. Use a stable `variant` for a distinct analytical dependency.
For quality issues include a `quality_evidence` object with a concrete example.
For `NOTES.md` include a `rewrite_brief` with `purpose`, `current_claim`,
`canonical_artifacts`, `trust_basis`, `kill_list` and `missing_evidence`.
Use [memory quality](memory_quality.md) and the paper-narrative brief for
substantial rewrites.

```sh
"$PYTHON" "$CTL" validate --workspace "$HUB" --repo "$NAME" --packet "$DIR/packet.json" --proposal "$DIR/proposal.json"
"$PYTHON" "$CTL" apply --workspace "$HUB" --repo "$NAME" --packet "$DIR/packet.json" --proposal "$DIR/proposal.json"
"$PYTHON" "$CTL" queue-list --workspace "$HUB" --repo "$NAME" --status open
```

Apply rechecks the recorded scope, source bytes and cursor under lock. Recollect on
drift. Never hand-edit controller state, remove the guard file or reclaim a live
owner's lock. The controller scrubs packet content after apply.

**Edit only claimed targets.** Claim at most four open items. Keep large rewrites to two per repo each week. Use `queue-claim --workspace "$HUB" --repo "$NAME" --run-id "$RUN"
--idempotency-key "$KEY"` with the controller above. Inspect changed or missing
sources before acting. Close a stale proposal without editing and reassess current
evidence. Preserve unrelated dirty edits. Defer unresolved overlaps.

Eligible targets are maintained notes, the analysis index, lessons, pipeline guides
and `AGENTS.md`. Limit `.gitignore` edits to making notes or native manifests
trackable. Do not edit code, data, outputs or manifests. For an existing target,
run these from its owning root with the **complete** pre-edit hash from the claim.

```sh
HISTORY="$SKILL/scripts/document_history.py"
"$PYTHON" "$HISTORY" protect --workspace "$HUB" --repo "$NAME" --path "$REL" --sha256 "$BEFORE"
"$PYTHON" "$HISTORY" check --workspace "$HUB" --repo "$NAME" --path "$REL" --sha256 "$BEFORE"
# Apply the focused edit after the final preimage check.
"$PYTHON" "$HISTORY" verify --workspace "$HUB" --repo "$NAME" --path "$REL" --sha256 "$BEFORE"
```

Update the current answer in place. Preserve decision-changing history, attribution,
thresholds, original links and irreducible execution facts. Keep one current
`## Cross-document review` per changed note where required. Check the active
choice, a historical exception and an important limit against the original.
Verify links, focused diffs and exact excerpts. An intact quote cannot establish
that its surrounding interpretation survived.

Finish every claim with `queue-finish`, the same scope, key and owner, plus
`--status resolved|deferred|rejected --evidence "…"`. Supply `--result-sha256`
from verification when resolving a changed target. A claim cannot authorize a
protected change. Do not silently reset expired claims. Report the owner.

## Protected `AGENTS.md` information

Preserve environments, paths, versions, activation commands, interpreters,
security, validation, execution, infrastructure, deployment, approval rules
and user prohibitions. Compare protected facts before and after. Removing,
weakening or materially rewriting any requires explicit user approval tied to
the exact change. An unattended worker must defer such edits and retain the
exact proposal. Use `--permission-source` for the specific prior approval when
resolving a protected item. Keep unrelated text intact.

## Queue lifecycle

A changed hash alone cannot reopen existing debt. Reuse matching open, claimed
or deferred work. For a materially changed dependency, use `queue-reopen`
with the same scope, key, run ID and concrete evidence. The previous outcome
remains in history. No previous approval transfers to a different change.

Only an explicit user waiver can close historical debt through `queue-dismiss`.
It records the authorization and reason while retaining the old item. Waiving
work does not repair provenance. A genuinely new variant or evidence needs
a linked proposal with `requeue_closed_item` and `requeue_evidence` explaining
the new facts. The controller checks identity. Reviewers judge materiality.
