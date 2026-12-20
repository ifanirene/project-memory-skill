# Project Memory

Resume a project with the current answer, the evidence behind it, and the next open question. Project Memory is a skill for coding agents. It keeps the work in your repository and can draw on past decisions from a separate private workspace.

![Project notes preserve the answer and evidence. Private review compares choices and exceptions. A relevant case informs the next decision, and the outcome returns to the project note.](docs/assets/decision-workflow.png)

## What should the next session remember?

Imagine a benchmark reports **95 passes out of 100**. A reviewer asks what happened to the other 20 eligible examples.

The **project note** links to the run, lists the exclusions, and explains why they occurred. **Private review** asks which part of that reasoning would transfer to another project. Before claiming coverage, compare the eligible population with the cases that reached the check. For a deliberately restricted test, name the subset.

Next time you ask *“Can we claim this covers the whole dataset?”*, the agent can recall that case. If it changes the conclusion, one sentence in the existing note captures the outcome.

> We limited the pass rate to tested examples because 20 eligible cases had no result.

An exact re-export of the chart skips the lookup.

## How the workflow stays useful

| When | What the agent does | Why it matters |
| --- | --- | --- |
| An open choice | Ask a specific question. Retrieve up to three principles and one reviewed case. Skip weak matches. | An exception can change the next step. Current evidence and instructions take priority. |
| Daily private review | Read completed turns and changed notes in small batches. Capture the choice, alternative, reason and cost. | Routine settings stay with the run. Unfinished reviews stay visible. |
| Weekly reflection | Compare decisions by question. Try a lesson on a different task and look for a case where the opposite choice makes sense. | A narrow example can stay a case. A principle needs a reason and a boundary. |
| Weekly project upkeep | Check whether the answer is easy to find and whether the note repeats itself. Preserve evidence and exceptions when trimming. | A clear, unchanged note needs no rewrite. |

**Check what happened in use.** Record when guidance changed an action, failed, or left a question unresolved. A correction brings the earlier decision back for review. An agent following a rule tells you little about whether it helped.

**Keep control of your principles.** You approve exact changes to existing guidance and its interpretation. The first successful weekly review each month can raise lasting priorities for discussion. Silence never counts as endorsement.

## Start with one project

Install the **0.3.0 workflow from `main`** with Git and Python 3.10+ on macOS or Linux.

```sh
git clone --depth 1 --branch main https://github.com/ifanirene/project-memory-skill.git
python3 project-memory-skill/scripts/install.py
```

The default destination is `$CODEX_HOME/skills/project-memory` or `~/.codex/skills/project-memory`. For Claude Code, add `--dest "$HOME/.claude/skills/project-memory"` to the install command. The installer preserves existing copies. See [setup and upgrades](docs/agent-setup.md#install-the-complete-skill).

On your next turn, ask your agent to start small.

> Use Project Memory to help me resume one workstream. Show me the current answer, its evidence, the decision that shaped it, and what I still need to decide.

## Where the evidence lives

The [project layout](references/repo_structure.md) adapts [Noble’s guide to organizing computational biology projects](https://doi.org/10.1371/journal.pcbi.1000424). The index leads to a workstream note, which links to results and [run manifests](references/analysis_manifest.md). A matching hash verifies file contents. The interpretation still needs review.

Project notes work on their own. Enable [private memory](references/personal_memory_workflows.md) and [scheduled upkeep](references/scheduled_loops.md) separately. Choose which sources the agent can read. Your configured model may process selected material even when you store it locally. Keep private examples out of shared notes.

[Agent setup](docs/agent-setup.md) · [Skill instructions](SKILL.md) · [Changelog](CHANGELOG.md) · [Versions and releases](docs/releases.md)
