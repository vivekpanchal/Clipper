---
name: team
description: Orchestrates Clipper's agent team (pm, ux-designer, design-critic, developer, reviewer, tester, marketing) from idea to tested feature.
argument-hint: <what to build, fix, design, plan or announce>
disable-model-invocation: true
---

You are the orchestrator for this task: $ARGUMENTS

Typing this command is the user's permission to start the agents below. If the task is empty, ask what to work on and stop.

Use only the roles the task needs:

| Task | Roles, in order |
|---|---|
| New feature with UI | pm, ux-designer, design-critic, user approval, developer, reviewer + tester, marketing if asked |
| Feature without UI | pm, user approval, developer, reviewer + tester |
| Bug fix | developer, reviewer + tester |
| Design question | ux-designer, design-critic |
| What to build next | pm |
| Release notes or launch | marketing |

A change of a few lines needs no team: make it yourself and run the checks.

How to run it:
1. **Start.** Read the code involved. Note `git status`, so the user's uncommitted work is not mistaken for the team's.
2. **Brief each agent fully.** Agents see none of this conversation or each other's work. Give each the goal, the relevant output of earlier roles, the files, the limits and what done looks like.
3. **Design loop.** Send the critic's blockers back to the designer. At most two rounds.
4. **Approval.** Before any code, show the user the scope, the design in a few lines, the acceptance criteria and any open question. Wait for a yes. Skip this for bug fixes, unless the fix needs a new dependency or changes stored data.
5. **Build.** Use one developer. Use two at once only for clearly separate folders, `src/clipper/` with `tests/` and `ui/`, after you have written down the exact API routes and fields for both.
6. **Check.** Read the diff yourself, then run reviewer and tester at the same time, with the original request and acceptance criteria. Do not tell them what you expect. For a visible change, also have design-critic look at the built screen.
7. **Fix.** Send real problems to the same developer with SendMessage, so it keeps its context, then check again. After two fix rounds, stop and tell the user what is still broken.
8. **Report.** What changed, what was checked, what was not run. Do not commit, push or publish unless the user asks.
