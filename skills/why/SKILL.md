---
name: why
description: Explain why a design, threshold, or behavior changed using commits and PR discussions. Use for the author's rationale, alternatives, and tradeoffs.
disable-model-invocation: true
---

# Why was this decision made?

Identify the decision from the user's question and current repository. State a reasonable interpretation if the scope is ambiguous. Use the requested revision or `HEAD`. Locate the relevant committed lines, then trace their introduction and later changes with read-only Git history. A targeted `git log -S` or `git blame -L` can locate an older decision that recent file history misses.

Use iBoard's read-only `why` investigation to read the decision record. Set `repo` to the absolute target repository path before changing directories. Set `revision`, `question`, and `selection` to the revision, question and relevant committed path or line range (for example, `src/queue.ts:40-55`). Add another `--file` only when it carries relevant history. For a GitHub project, infer `github_repo` from the relevant remote as `owner/repository`. If the user supplied a particular PR, replace discovery with `--pr "$pr_url"`. For local Git history alone, omit both flags. Choose a fresh report path outside the target repository.

```sh
report_dir=$(mktemp -d)
(cd "${CLAUDE_PLUGIN_ROOT}" && python3 -m workbench.investigate why \
  --repo "$repo" --revision "$revision" --question "$question" \
  --file "$selection" --discover-prs "$github_repo" --report "$report_dir/why.json")
```

Read `stages.why` and resolve its citations through `evidence` to commits or discussion URLs. Explain what the author recorded and how later changes affected the decision. Label your own inferences. If the bounded history misses the introducing change, inspect that commit and its linked discussion directly. Identify any unanswered question or unavailable record. If the engine reports a blocker, give its reason. Leave the target repository untouched.
