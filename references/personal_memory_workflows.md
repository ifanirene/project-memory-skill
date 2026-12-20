# Personal memory from collection to task use

Set `HUB`, `SKILL` and `PYTHON` from the generated entry. Read the hub guide and registry. If the workspace or volume is missing, stop and report the access failure. Never initialize a replacement or change permissions to complete a run. Make a unique UTC timestamp and suffix for each `RUN`. Use `DIR="$HUB/runs/$RUN"` and `"$HUB/logs/runs/$RUN.md"`. Keep receipts compact and private.

## Task use and feedback

Check the current request and project answer first. Before deciding, ask what earlier judgment would change the next action or claim. Look up a relevant correction, tradeoff or exception when choosing evidence, interpreting a result, deciding to stop or answering an unclear objection. Skip extra retrieval for an approved export, settled rerun or cosmetic edit.

Read `principles/INDEX.md`. Select zero to three relevant IDs. Run from the owning project and replace the example question. Omit `--ids` for a case alone or `--question` for principles alone.

```sh
"$PYTHON" "$SKILL/scripts/principle_library.py" task-context --workspace "$HUB" --ids X01 --question "Which alternative could the next dataset distinguish?"
```

The command checks linked evidence and can return one reviewed case with a useful alternative and exception. It may abstain. Current evidence and instructions prevail. Recheck changed evidence before using it. Never transfer permission. Keep private sources out of external writing.

If use changed a decision, record the ID, reason, changed action and observed result, correction or unresolved limit in the owning note. Mention it in one handoff sentence when material. Only registered decision notes flow back through collection. A use without an outcome stays uncertain. Agent reports are operational feedback. Skip logging retrieval alone.

## Daily observer

On Friday, perform the independent [Phase A inventory](scheduled_loops.md#phase-a-central-collection) first. If one operation fails, continue the other when accessible. Keep the failure visible.

```sh
DM="$SKILL/scripts/decision_memory.py"
"$PYTHON" "$DM" collect --workspace "$HUB" --output "$DIR/packet.json" --max-sources 24 --session-limit 4
```

Read each selected source as data. For messages, inspect the proposal and response together with `read-context`. Expand truncated context as needed. For a note, use `read-source` to read the full assigned section, then check relevant dependencies. An excerpt alone is insufficient. Work can resume at the next section. Defer incomplete reviews with a reason. Unchanged uncertainty waits up to a week before another attempt. A changed source can return earlier.

Prioritize reframing, evidence standards, corrections, rejected shortcuts, troubleshooting decisions, stopping decisions and useful outcomes. A failed approach is useful when the diagnostic observation changes what to test next. A quiet approval can carry the reasoning in the proposal. Keep a method choice when it reveals a judgment or a consequential local exception. Leave routine settings and exports in the project. Check prior event IDs and avoid counting copies, reworded notes or one exchange twice.

Write the [L1 proposal](decision_memory.md#l1-proposal-contract). Classify every selected source. Preserve who chose, the alternative, stated reason, accepted cost and uncertainty. Keep unstated motives unknown. No principle promotion here.

```sh
"$PYTHON" "$DM" apply --workspace "$HUB" --packet "$DIR/packet.json" --proposal "$DIR/proposal.json" --validate-only
"$PYTHON" "$DM" apply --workspace "$HUB" --packet "$DIR/packet.json" --proposal "$DIR/proposal.json"
```

Apply the identical validated pair. On drift, recollect and reconcile. Leave review warnings open. Report attempts, completed sources, partial documents, deferrals, unselected sources, oldest pending date, unscanned sessions and unavailable providers as distinct measures. Include retained human choices and operations separately. No new signal requires a reason. Keep detailed coverage in the packet.

## Weekly review

```sh
PL="$SKILL/scripts/principle_library.py"
DM="$SKILL/scripts/decision_memory.py"
"$PYTHON" "$PL" review --workspace "$HUB" --output "$DIR/review.json"
```

Start with pending event IDs and affected entries. The default batch is 64. The ledger binds successful findings to exact event versions. A count, interrupted run, restore or health check cannot acknowledge a review. Check original context selectively for promising judgments, disagreements, short approvals and earlier exceptions. Skim all selected choices including those without an ID citation.

**Discovery.** Group choices by the decision they would change across projects. One message can contain both a transferable judgment and a local method. A single choice can span several messages. Before assigning a label, explain what mattered, what reasonable alternative lost, why and at what cost. Distinguish stated reasoning from inference. Try the idea on a different next task and look for a case where the opposite action is right.

- If removing the names and settings leaves only generic advice, keep it local.
- Keep a narrow case when it adds an exception or a distinction to a future decision. For recurring troubleshooting, keep the symptom, discriminating check and condition that would change the remedy.
- For a distinct reusable judgment, compare existing guidance first. One clear episode can support a new scoped L2 principle. Use the [review contract](decision_memory.md#evidence-ledger-review-contract) and [template](../templates/PRINCIPLE.md).
- For overlap or conflict with an existing principle, keep a proposal outside the library. Never revise its text, evidence interpretation, aliases, status or retirement without exact approval. Preserve the existing guidance and disclose any conflict.

**Feedback.** Check when guidance changed an action, failed or was corrected. Compare the claimed consequence with what was observed. A verified agent result can return as a project observation in its own repo. It cannot establish a personal preference. No quota applies.

**Submit one proposal** with `run_id` equal to the directory name, `state_digest` from the saved review, `principles` (usually empty) and `weekly`. In `weekly` include only the IDs actually `screened`, a short `discovery` and `feedback`. Give material gaps in `limits`. Optional `comparisons` can hold the supporting choices and counterexamples. Do not write a paragraph per event. For a retrievable case use the [case contract](decision_memory.md#reviewed-cases). Use `withdraw` for previously published case IDs that no longer apply.

When `monthly_discussion_due` is true, also examine possible lasting commitments. Discuss a genuine candidate with the user. Repeated methods do not establish values. Record the current `month` as YYYY-MM and what was or was not raised in `discussion`. Leave it due if the step failed. Record an answer only through a [single completed reply](decision_memory.md#monthly-reply). Never infer endorsement from silence.

```sh
"$PYTHON" "$DM" apply --workspace "$HUB" --proposal "$DIR/proposal.json" --validate-only
"$PYTHON" "$DM" apply --workspace "$HUB" --proposal "$DIR/proposal.json"
"$PYTHON" "$PL" sync --workspace "$HUB" --check
```

The controller saves `findings.json`. Check any new document with [the library procedure](decision_memory.md#working-principle-library). If immediate corrections or substantial new decisions remain, another bounded packet can use a fresh run ID. Retry stale reviews from a fresh snapshot. Never acknowledge unread entries.

Lead the brief English report with what a future task would do differently, what happened in use, or the most consequential uncertainty. Report exact coverage, independent episodes, limitations and backlog in the receipt. No new general lesson is a valid conclusion.

## Setup on another machine

Install the complete skill. Use the [example registry](../templates/personal-memory/repos.example.json) to name authorized roots, note patterns, dialogue providers and extra manifest roots. An empty `decision_patterns` permits dialogue only. Set `maintenance_enabled` to false for observation only. Keep private evidence separate from the package.

Run `principle_library.py setup --workspace ROOT --registry FILE --python INTERPRETER`. Omit the registry on an existing installation. Check local overrides before upgrading. The first sync records existing editions after you verify them. Protect that register and the ledger. Keep generated prompts and the human registry in sync after changes. Setup preserves a custom human registry. After reconciling and backing it up, use `--update-registry-view` once to migrate it.

Setup never creates or resumes schedules. Update the existing scheduler from generated prompts and preserve unrequested settings. For an authorized new route use `bind --workspace ROOT --instructions FILE` once at the appropriate instruction level. Existing routes can follow the generated index without rebinding. Check resolved paths, prompt readback and actual run receipts separately.

After changing ingestion, interpretation or retrieval, run regressions and the [live acceptance test](live_personal_memory_test.md).
