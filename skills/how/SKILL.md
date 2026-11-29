---
name: how
description: Explain how committed code works, which component owns a behavior, and where a change belongs. Use for runtime walkthroughs and layering questions.
disable-model-invocation: true
---

# How does this work?

Start with the user's question and the repository they are working in. If a subsystem name could mean several things, state the interpretation you will trace. Use the specified revision or `HEAD`. Search that revision with `git grep -n` and read the matching code. Follow one concrete input from its entry point to the component that owns the decision or state, then to its observable effect. For a placement question, look at where comparable behavior is owned.

Run iBoard's read-only `how` investigation with the question and the smallest set of committed excerpts that shows the path. Set `repo` to the absolute target repository path before changing directories. Set `revision`, `question`, and the repository-relative `entry_range` and `owner_range` from your inspection (for example, `src/router.ts:32-57`). Adjust the repeated `--file` arguments to match the trace. Choose a fresh report path outside the target repository.

```sh
report_dir=$(mktemp -d)
(cd "${CLAUDE_PLUGIN_ROOT}" && python3 -m workbench.investigate how \
  --repo "$repo" --revision "$revision" --question "$question" \
  --file "$entry_range" --file "$owner_range" --report "$report_dir/how.json")
```

Read `stages.how` in the report. Give the reader the short answer and the concrete path through the code. Resolve the finding citations through `evidence` to file and line at the inspected commit. Keep unknown edges explicit, including runtime behavior the selected code cannot establish. If the engine reports a blocker, give its reason. Leave the target repository untouched.
