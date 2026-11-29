---
name: poteto-help
description: Find an iBoard entry point for a task, explain what evidence it produces, and identify which pstack capabilities are still reference material.
disable-model-invocation: true
---

# iBoard help

Use `/agent-workbench:poteto-help` for setup, workflow selection or a question about an existing task. The help request authorizes lookup only. Return the relevant entry point, one example prompt when helpful, and the guide that explains its inputs and evidence. A separate request can authorize the work itself.

From the iBoard plugin checkout, use `python3 -m workbench.pstack_help list` to see the known situations. Use `python3 -m workbench.pstack_help scenario pr-status` for a matching situation or `python3 -m workbench.pstack_help show skills/poteto-mode/playbooks/babysit.md` for an exact pstack entry. Inspect the returned local guide before recommending a command. The returned commands are reference text.

Pick the scenario that matches the user's actual goal.

| Goal | Scenario |
| --- | --- |
| Word a task, review its acceptance checks, or clarify the scope of a follow-up | `word-a-task` |
| Load the local plugin | `setup` |
| Understand code, its design history, or both | `how`, `why` or `teach` |
| Reproduce and fix a bug, require a red/green regression, or verify the cause with paired controls | `fix-bug`, `test-first` or `prove-bug-cause` |
| Change code structure while keeping existing behavior | `refactor` |
| Build an agreed feature or choose between designs | `build-feature`, `plan-design`, `prototype` or `compare-patches` |
| Check why a PR is blocked, rerun its evidence, or plan a verified stack's delivery | `pr-status`, `verify-pr` or `ship-stack` |
| Find out where a saved task stopped or what changed since a timestamp | `inspect-task` or `catch-up` |
| Continue a previously authorized task | `resume-task` |
| Add or maintain a project’s executable verification | `generate-verify` or `maintain-verify` |
| Capture, read, or compare performance evidence | `capture-cpu`, `analyze-trace` or `check-performance` |

When the user asks about a named pstack skill, principle, or playbook, use `show` to check the exact entry. `native-entry` means the listed local files exist. When the result includes `plugin_command`, the user can invoke that exact slash command with their task in a loaded Claude Code session. The guide gives the current prerequisites and boundaries. `guidance-only` points to prompts used within other workflows. `catalog-only` means this lookup has no verified local runnable mapping. For pstack-specific tooling or a catalog-only workflow, cite the pinned source and explain that status. Do not infer availability from a title, a similar command, or successful CLI loading.

For blocked runs, ask for the saved task record or the first concrete failure. Use the pickup guide for persisted state, the PR status guide for a selected PR, and the performance guides for a suspected runtime issue. Describe what evidence would settle the question. For example, a failing acceptance check needs its saved run report and the target revision. A task request benefits from a clear goal, an observable outcome, available inputs and the permitted scope.

The upstream reference is [pstack poteto-help 0.15.48](https://github.com/cursor/plugins/blob/41e400932eca14f289e7db717a70455256b6d388/pstack/skills/poteto-help/SKILL.md). The lookup uses iBoard’s local catalog and CLI files and does not inspect credentials, invoke models, or contact a remote service.

## Word a task

Use `python3 -m workbench.prompt_brief --request request.txt` to read an explicitly selected user message. The brief prints the original wording with line numbers and asks for missing acceptance checks, evidence and constraints. A general request such as “make it better” leaves the check open.

When the request already contains the particulars, quote its words. For example, given this user message in `request.txt`:

```text
Reproduce the missing draft.
List saved drafts. Expected count is 0.
Show the CLI output.
Do not edit or submit a PR.
```

```sh
python3 -m workbench.prompt_brief --request request.txt \
  --goal 'Reproduce the missing draft.' --check 'saved drafts' equals '0' \
  --proof 'CLI output' --constraint 'Do not edit or submit a PR.'
```

Supply a complete original line for each `--constraint` so conditions and negations travel with the quoted action. Use `--context` for existing logs, symptoms or known information. Read both quoted operands of each proposed check in their original sentences. The person preparing the brief chooses their comparison. The command records the proposed check and leaves it unexecuted.

To continue the same request, add `--follow-up update.txt`. Add subsequent updates in order. For a new subject, supply its own `--request` without prior messages. The output is a read-only draft for review. Task execution and publication keep their existing authorization rules. Use `--format json` for citations and unanswered questions in machine-readable form.

For a noisy issue, use the [restatement workflow](../in-your-own-words/SKILL.md) to check the interpretation with the user. The [upstream prompting guide](https://github.com/cursor/plugins/blob/41e400932eca14f289e7db717a70455256b6d388/pstack/skills/poteto-help/references/prompting.md) also covers design comparisons, evidence during a long run, and preserving explicit stopping conditions.

## Copy a task prompt

List the recipes, then choose one by key. Read its coverage and local entry points before using the prompt with your coding agent.

```sh
python3 -m workbench.pstack_recipes list
python3 -m workbench.pstack_recipes show add-compatible-feature \
  --set 'behavior=add JSON output to the CLI' --set 'existing_output=the existing plain text output'
python3 -m workbench.pstack_recipes show follow-pr --status-only --prompt-only
```

The status-only variant asks for outstanding work on the PR. List and show generate text locally. Starting a run or changing anything on GitHub requires a separate workflow.
