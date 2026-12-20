# Project Memory

**Pick up where you left off. Carry your judgment into the next project.**

Project Memory is a skill for coding agents that helps you keep two kinds of knowledge.

- **Project records** tell you what you found, which result is current, how you produced it, and what still needs checking.
- **Personal judgment** accumulates across projects. A private library turns the reasons behind your choices into working principles you can apply, question, and refine.

![Project records preserve findings, evidence and limits. Personal judgment turns decisions into working principles. Both inform the next task, and its outcome feeds back into memory.](docs/assets/decision-workflow.png)

## One decision, two kinds of memory

Imagine you stop tuning a model. Its fastest reliable run took 140 ms, the release budget was 100 ms, and the remaining change could save at most 10 ms.

**What should a teammate find six months later?** The project index points to the current benchmark. Its note explains why tuning stopped, links to the measured runs, and identifies the estimate behind that 10 ms limit. A new implementation or a different budget would reopen the question.

**What should your agent learn for another project?** Elsewhere, you asked for one more test because the plausible results fell on both sides of the release threshold. The two choices point to the same working principle.

> Before spending more effort, name a plausible result that would change your next action. If you cannot name one, consider stopping. Required checks still apply.

Now you are reviewing a paper. *Should we search for more studies?* The agent can use that principle to identify a missing comparison that could reverse your conclusion. If the assignment requires a systematic review, its coverage requirements still govern the search.

## Keep project records useful

The [project layout](references/repo_structure.md) adapts [Noble’s guide to organizing computational biology projects](https://doi.org/10.1371/journal.pcbi.1000424). Follow one path from a question to its evidence.

| Record | What it lets you recover |
| --- | --- |
| **Project index** | The active question, current result, and where to find related variants. |
| **Workstream note** | The answer, evidence, rejected alternatives, limits and next decision. Update it in place. |
| **[Run manifest](references/analysis_manifest.md)** | The code, inputs, parameters, environment and outputs behind a key run. File checks flag missing or changed evidence. |

[Weekly upkeep](references/scheduled_loops.md) checks two things separately. Can a reader find the current answer? Can repeated material be removed safely? Each project preserves the original, citations and exceptions when trimming. A clear, unchanged note needs no rewrite.

## Build and reuse personal judgment

1. **Capture decisions.** Daily review reads completed conversations and changed notes in small batches. Keep the choice, alternative, reason and accepted cost. Leave routine parameters with the run.
2. **Distill principles.** Weekly review groups choices by the decision they would change. Try the reasoning on a different task and look for a case where the opposite action makes sense. One clear judgment can support a tentative principle. A narrow exception can stay a case.
3. **Recall selectively.** When an earlier judgment could change an open choice, ask about that choice. The agent can retrieve up to three principles and one reviewed case. Weak matches can return nothing. Settled reruns and exports skip the lookup.
4. **Learn from outcomes.** If guidance changes the work or fails, record the result in the existing note. For example, *“The focused search found a counterexample, so we narrowed the claim.”* A correction brings the earlier decision back for review.

You approve exact changes to existing principles and their interpretation. The first successful weekly review each month can raise deeper priorities for discussion. Agent behavior and silence never count as your endorsement.

## Try it on one project

Install [Project Memory v0.3.0](https://github.com/ifanirene/project-memory-skill/releases/tag/v0.3.0) with Git and Python 3.10+ on macOS or Linux.

```sh
git clone --depth 1 --branch v0.3.0 https://github.com/ifanirene/project-memory-skill.git
python3 project-memory-skill/scripts/install.py
```

The installer preserves existing copies. It uses `$CODEX_HOME/skills/project-memory` or `~/.codex/skills/project-memory`. For Claude Code, add `--dest "$HOME/.claude/skills/project-memory"` to the install command. See [setup and upgrades](docs/agent-setup.md#install-the-complete-skill).

On your next turn, give your agent one real question.

> Use Project Memory to show me our current result and trace it to the run that produced it. What decision shaped it? Where would that reasoning help in another project, and where would it fail?

Project notes work on their own. Add [private memory](references/personal_memory_workflows.md) and schedules separately. You choose which sources the agent can read. Your configured model may process selected material even when you store it locally. Keep personal evidence outside public repositories.

[Agent setup](docs/agent-setup.md) · [Skill instructions](SKILL.md) · [Changelog](CHANGELOG.md) · [Versions and releases](docs/releases.md)
