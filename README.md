# Project Memory

**Carry your judgment from one project to the next.**

Project Memory is a skill for coding agents. It helps you build a private library of **working principles** from the choices you make, the reasons you give, and the times you change your mind. When a similar decision comes up in another project, your agent can bring back the reasoning and the exceptions.

The project record keeps each decision connected to its original evidence.

![Past decisions preserve what you chose and why. Private review turns transferable reasoning into working principles with limits. Applying a principle to a new decision produces an outcome to learn from.](docs/assets/decision-workflow.png)

## How two different choices can teach the same principle

Imagine you stop tuning a model because even the best plausible improvement would miss the latency budget. On another project, you ask for one more test because the uncertainty spans the release threshold.

What should your agent remember from those apparently opposite choices?

> **Before spending more effort, name a plausible result that would change your next action.** If you cannot name one, consider stopping. Required checks still apply.

Now you are reviewing a paper. *“Should we search for more studies?”* The agent can recall the principle, identify the missing comparison that could reverse your conclusion, and suggest a focused search. If the assignment requires a systematic review, its coverage requirements still govern the search.

**The outcome matters.** A useful project note might say, *“The focused search found a counterexample, so we narrowed the claim.”* If the search missed an important class of studies, that failure belongs in the next review too.

## How personal judgment accumulates

| Step | What the agent does | What keeps it useful |
| --- | --- | --- |
| **Capture decisions** · daily | Review completed conversations and changed notes in small batches. Keep the choice, alternative, reason and accepted cost. | A parameter stays with its run unless the choice reveals a tradeoff. Unstated motives stay unknown. |
| **Distill principles** · weekly | Group decisions by the question they answer. Try the reasoning on a different task and look for a case where the opposite action makes sense. | One clear judgment can support a tentative principle. A narrow exception can stay a case. Repetition alone proves little. |
| **Reuse judgment** · before deciding | Start with the current request and evidence. When prior judgment could change the next step, retrieve up to three principles and one reviewed case. | Weak matches can return nothing. Settled reruns and exports skip the lookup. |
| **Learn from use** · after acting | Write one sentence in the existing project note when guidance changed the choice, failed, or needed correction. | A correction brings the earlier decision back for review. Agent compliance never counts as your endorsement. |

You approve the exact changes to existing principles and their interpretation. The first successful weekly review each month can raise deeper priorities for discussion. Only your explicit response counts.

## Keep project records easy to resume

The [project index](references/repo_structure.md) leads to one current note per question. The note explains the answer, its limits and the next decision. [Run manifests](references/analysis_manifest.md) preserve how key results were produced.

[Weekly project upkeep](references/scheduled_loops.md) checks whether the answer is easy to find and whether the note repeats itself. When trimming, preserve the original, evidence and exceptions. An unchanged note can stay as it is. The layout adapts [Noble’s guide to organizing computational biology projects](https://doi.org/10.1371/journal.pcbi.1000424).

## Try it on a real decision

Install the **0.3.0 workflow from `main`** with Git and Python 3.10+ on macOS or Linux.

```sh
git clone --depth 1 --branch main https://github.com/ifanirene/project-memory-skill.git
python3 project-memory-skill/scripts/install.py
```

The installer preserves existing copies. It uses `$CODEX_HOME/skills/project-memory` or `~/.codex/skills/project-memory`. For Claude Code, add `--dest "$HOME/.claude/skills/project-memory"` to the install command. See [setup and upgrades](docs/agent-setup.md#install-the-complete-skill).

On your next turn, ask your agent to start with one choice.

> Use Project Memory to find a decision I made in this project. What did I choose, what did I give up, and why? Show me where that reasoning would help in a different project and where it would fail.

Project notes work on their own. Add [private memory](references/personal_memory_workflows.md) and schedules separately. You choose which sources the agent can read. Your configured model may process selected material even when you store it locally. Keep personal evidence outside public repositories.

[Agent setup](docs/agent-setup.md) · [Skill instructions](SKILL.md) · [Changelog](CHANGELOG.md) · [Versions and releases](docs/releases.md)
