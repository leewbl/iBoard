---
name: correct
description: Turn a repeated repository mistake into a guard and prove it against actual historical commits.
disable-model-invocation: true
---

# Correct a recurring mistake

Follow the [pinned pstack correction skill](https://github.com/cursor/plugins/blob/41e400932eca14f289e7db717a70455256b6d388/pstack/skills/correct/SKILL.md). Start with recent commits, reverts, relevant PR discussions, project instructions, and comments that explain workarounds. Cite two distinct occurrences before treating a mistake as recurring. For each class, fix one owner or supported route through the architecture when possible. Consider types next, then a lint with an actionable message, then a behavior test. Use instructions for decisions the code cannot enforce.

Keep one change per class. Use the same command locally and in CI where configured. An exception to a lint belongs at the affected line with an explanation, expiry, and human approval. Keep the repository's rule table up to date. Drop a rule when the architecture makes its mistake impossible.

## Replay the guard

Provide a schema-1 JSON manifest with `rule`, `scope`, `cases`, `driver`, `image`, and `seconds`.

- `rule` holds `id`, `description`, `level`, `mechanism`, and `higher_levels`. For level `type`, `lint`, or `behavior-test`, explain why each earlier level cannot enforce the rule.
- `scope` lists explicit repository paths needed for the probe. `cases` lists at least two occurrences with distinct `id` values, exact `bad` and `fix` commits, changed `paths` inside the scope, and an `observation`. Each bad commit is the direct parent of its repair.
- `driver` holds a committed `path` plus `engine` set to `python3` or `node`. It receives the case ID and runs against the frozen source mounted at `/workspace`. Have it accept a healthy control before exercising the mistake.
- Pin an immutable locally available Docker image and a replay time limit. A confirmed bad observation prints `GUARD_MISSED ID` and exits 7. A checked rejection prints `GUARD_HOLDS ID` and exits 0. A crash, missing dependency, or generic failing assertion does not prove a historical miss.

```sh
python3 -m workbench.correct freeze --manifest "$MANIFEST" --repo "$REPO" \
  --current "$CURRENT_COMMIT" --driver-revision "$DRIVER_COMMIT" --out "$PLAN"
python3 -m workbench.correct run --plan "$PLAN" --sha256 "$PLAN_SHA" --out "$OUT"
python3 -m workbench.correct audit --plan "$PLAN" --sha256 "$PLAN_SHA" \
  --report "$OUT/result.json" --report-sha256 "$REPORT_SHA"
```

Run the same probe on each historical parent, its repair, and the selected current commit. The runner uses fresh Git archives and read-only offline Docker. Audit checks the selected source, probe bytes, runtime receipts and container identities. Present the evidence, the chosen enforcement level, and why a stronger level was inapplicable.

## Register and enforce the correction

After a successful audit, record the rule in the target project's root `AGENTS.md` and commit that file. Registration checks the proof against the current project HEAD. For a rule that travels with the branch, every cited repair and the probe revision must be reachable from that commit. A replay that relies on an unmerged sibling branch remains an exploratory result. Each row carries the frozen manifest, probe revision, probe digest and historical report digest. Keep the original run directory if the original observations will be audited later.

```sh
python3 -m workbench.correct record --repo "$REPO" --plan "$PLAN" --sha256 "$PLAN_SHA" \
  --report "$OUT/result.json" --report-sha256 "$REPORT_SHA"
python3 -m workbench.correct check-rules --repo "$REPO"
python3 -m workbench.correct check-guard --repo "$REPO" --rule-id "$RULE" \
  --rules-revision "$APPROVED_BASE_SHA" --out "$FRESH_OUTPUT"
```

`check-rules` checks table integrity and Git history. `check-guard` executes the registered probe on historical sources and the new candidate HEAD. Use a fresh output directory outside the repository and provide the pinned image locally. Use this same replay command locally and in CI where configured. For a proposed change, take the approved rules revision and the runner from a trusted base. This keeps an edit to the candidate's instructions from silently removing the rule.

For an updated rule, rerun the proof and pass the existing row digest from `check-rules` to `record --previous-sha256`. To retire a rule, record the reason why its failure is now impossible and the committed project path that demonstrates the change with `retire --repo ... --rule-id ... --previous-sha256 ... --reason ... --revision ... --evidence-path ...`. A reviewer must judge whether the cited change justifies retirement.

See [iBoard’s project rules](../../AGENTS.md) for the OpenClaw delivery gate. Re-run any journey whose old receipt lacks a container identity before delivery.
