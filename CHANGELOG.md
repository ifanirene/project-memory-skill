# Changelog

## 0.4.0 — 2026-12-20

- Match English terms next to Chinese text in case lookup while keeping letters, digits and underscores within identifiers.
- Limit a parent project to its own launch directories with `exact_cwd`. Select specific pending decisions with repeatable `collect --source-id` while preserving coverage of unreviewed turns.
- Verify remote decisions against the original completed user turn. Keep remote scan progress separate by host and read long notes one section at a time. Upgrade the exporter and collector together.
- Exclude Codex `exec` sessions from personal evidence, including context reads and explicit replies. Report exclusions separately from unreadable sessions.
- Filter likely token assignments from messages and documents. Reject affected proposals and flag matches in the public package check without printing their values.

## 0.3.0 — 2026-12-20

- Review completed decisions from current, archived and compressed histories. Resume long notes by section. Keep incomplete sources visible.
- Compare choices across projects and screen corrections by event ID and version. Separate operational feedback from human support. Look up a relevant reviewed case before an open decision.
- Require explicit approval of the precise change to published principles. Keep approved text and acknowledged evidence distinct.
- Route documentation work to individual projects. Check current answers, repetition, preimages and cited passages. Track changed schema failures and declared output hashes.
- Regenerate local entry prompts during setup. Existing schedules and protected project instructions stay under the user's control.

## 0.2.1 — 2026-10-29

- Remove private audits, internal planning records, and an operational diagram
  from the current public package. A history scrub is prepared pending explicit
  approval to replace existing branches and release tags.
- Replace real project examples with generic examples. Use a GitHub noreply email
  for the cleanup commit.
- Ignore local review artifacts and add a publication check for tracked files
  and reachable history. The historical check still flags older refs until the
  prepared history scrub is approved and published.

## 0.2.0 — 2026-10-29

- Add portable setup, binding, evidence review, and task retrieval for explanatory
  working principles. Include templates for personal-memory and maintenance loops.
- Filter injected skill and app-navigation context from dialogue intake. Keep
  embedded Git checkouts outside their parent repository's documentation intake.
- Add the agent setup guide and clarify project continuity, personal judgment,
  and the limits of maintenance checks.
- Add `VERSION`, skill version metadata, and a standard-library installer that
  preserves existing installations by refusing to overwrite them.
- Retain the analysis-code reuse proposal as a proposal; its execution wrapper
  is not implemented in this release.

## 0.1.0 — 2026-10-29 (retrospective baseline)

The previously unversioned GitHub main is preserved by tag `v0.1.0` and branch
`codex/archive-v0.1.0`. It includes project documentation,
selective manifests, memory collection, and Codex/Claude dialogue support.
The date records the version assignment, not the original implementation date.
This historical snapshot has no `VERSION` file or bundled installer.
