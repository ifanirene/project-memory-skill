---
name: project-memory
description: Build and reuse personal judgment across projects. Review decisions, distill working principles and retrieve relevant cases for open choices. Maintain project notes, lessons, analysis provenance and scheduled reviews.
metadata:
  version: "0.3.0"
---

# Project Memory

Keep project evidence easy to find. When private memory is enabled, help the user carry the reasoning behind past choices into new decisions and learn from the outcome.

Help the next contributor answer four questions. What do we know, why do we trust it, what limits it, and what would change the next decision? Use the project's existing names and structure.

## Ordinary work

Read the request and the current project answer first. If an earlier correction, tradeoff or exception could change an open choice, use the configured [task lookup](references/personal_memory_workflows.md#task-use-and-feedback) before deciding. Skip that search for an exact export, settled rerun or cosmetic edit. Current instructions and evidence prevail. Past approvals never grant new permission.

- The project guide owns local rules. The analysis index routes to current work, variants and status. Update the index when ownership, status or locations change.
- Update the owning note in place. Lead with the current answer, its evidence, important limit and next choice. Preserve an earlier exception when it changes what someone should do. For a consequential decision, record who chose what, over which alternative, why, known cost, source, scope and any superseded choice. Mark unknowns. Skip routine execution narration.
- Keep reusable project checks in the existing lessons file. Use a trigger, action and reason with `Default:`, `Check:`, `Trap:` or `Preference:`. Keep shared mechanics in pipeline docs. Do not start a parallel memory file.
- For a substantive note change, maintain one current `## Cross-document review`. Record the decisions about index, lessons and external memory, including relevant no-change reasons. A local typo fix needs only local checks unless project rules say otherwise.
- When guidance changes a substantive choice, record the ID, reason, changed action and observed outcome or remaining uncertainty in the owning note. Mention it in one short handoff sentence. Retrieval and agent compliance alone provide no evidence of benefit or human endorsement.

## Writing style

Use short active sentences and consistent terms for notes and reports. Aim for 20 words per instruction and 25 per descriptive sentence. Preserve exact commands, attribution, scientific terms, thresholds, uncertainty and provenance. Avoid duplicate summaries. This adapts ASD-STE100 style without claiming formal compliance.

## Choose the operation

| Task | Read and do |
| --- | --- |
| New or established project | Follow [repo modes](references/repo_modes.md). For an established project, start with `scripts/bootstrap_repo_memory.py --repo ROOT --mode monitored --audit-only`. Inspect equivalent files first. Use `--yes` only for authorized scaffolding. |
| Analysis or variant | Follow [analysis manifests](references/analysis_manifest.md). Write native provenance for meaningful, parameter-sensitive runs. Preserve code including dirty changes, inputs, environment and output links. Validate the schema and run the scoped file check on changed records. Presentation alone can reference the source analysis. New output semantics require a new script path. |
| Consolidation | Read the index entry, note, related lessons and [memory quality](references/memory_quality.md). For substantial rewrites use the narrative brief and a list of repetitions to remove. Keep a verified preimage, pivotal evidence and irreducible run facts. Check an active choice, exception, limitation, links and diff. |
| Placement | Consult the [document contract](references/doc_contract.md) or [ownership guide](references/repo_structure.md) for unclear relationships. |
| Scheduled upkeep | Use [scheduled loops](references/scheduled_loops.md). Friday inventory reads maintained projects. Each worker reviews its own bounded packet and owns its claims, edits and closeout. |
| Private memory | Follow [personal workflows](references/personal_memory_workflows.md) for setup, collection, reflection and retrieval. Use the [ledger contract](references/decision_memory.md) for evidence, [principle template](templates/PRINCIPLE.md) for new guidance and [bridge](references/personal_memory_bridge.md) for cross-project use. |
| Workflow change or functional test | Run regression and fresh install checks. Follow [personal acceptance](references/live_personal_memory_test.md) or [maintenance acceptance](references/live_maintenance_test.md) as applicable. Separate mechanical checks from observed results. |

## Boundaries

Preserve unrelated edits. Obtain explicit permission for the exact change before removing, weakening or materially rewriting protected guidance in `AGENTS.md`. This covers environments, paths, versions, interpreters, security, mandatory execution and validation, infrastructure, deployment, prohibitions and approvals. Defer protected changes during unattended work.

Keep original decisions and provenance. Never invent historical facts or create a manifest for an execution that did not produce one. Never discard unique legacy facts to shorten a note. Keep raw conversations, credentials and generated outputs outside the collector.

A new bounded working principle can enter through validated review. **Show the current version and exact proposed change and obtain explicit approval before revising any existing principle or its ledger interpretation.** This includes edits, evidence interpretation, merges, status and retirement. Keep proposals outside the active library. Discuss possible lasting values with the user.

Report the result, what the evidence teaches, consequential gaps and the next decision if needed. Use a few lines when nothing changed. Link detailed receipts. A passing check only establishes what it tested.
