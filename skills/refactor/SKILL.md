---
name: refactor
description: Change code structure while preserving public behavior, checked commit by commit against a frozen contract in offline Docker.
disable-model-invocation: true
---

# Behavior-preserving refactoring

Use this workflow for a focused structural change. Record the structure that should improve, the affected paths and the public behavior that must remain intact. Route a behavior change to the feature or bug workflow. Use the architect skill before a change that crosses module or function boundaries.

Trace affected callers before editing. Write a standalone helper that exercises an actual entry point with disposable inputs. Cover successful and failing inputs where they matter. Capture return values, output or observable side effects in the helper's output. Keep fixture timestamps and paths fixed where they are incidental. The helper should exercise the target installed at `/app`. It is copied separately to read-only `/workspace`, so the candidate cannot replace the helper with one that reports success.

Select an entry point that runs the changed source under `/app`. The source-image build overlays committed files and retains frozen dependencies. If the app runs generated assets, verify those assets with a separate build bound to each commit before using them as evidence.

Create a JSON manifest with the target structure, allowed source paths and case commands. The helper extension selects Node, Python or sh. The tool adds the declared arguments after the script name.

```json
{
  "schema": 1,
  "intent": "Consolidate the branches that format diagnostics",
  "target_shape": "Group optional diagnostic fields in one branch",
  "scope": ["src/config/issue-format.ts"],
  "cases": [
    {
      "id": "invalid-config",
      "helper": "config-output.mjs",
      "args": ["invalid"],
      "exit_code": 1,
      "behavior": "Return the same diagnostic and allowed values"
    }
  ]
}
```

Freeze before editing. Use an installed baseline image with tracked Git source and dependencies under `/app`. Keep the reported SHA-256 with the approved task.

```sh
python3 -m workbench.refactor freeze --repo "$TARGET_REPO" \
  --base "$BASE_COMMIT" --image "$BASELINE_IMAGE" \
  --manifest "$MANIFEST" --helpers "$DRIVERS" --out "$BASELINE_EVIDENCE"
```

Make small commits in an isolated worktree. Remove redundant branches and migrate affected callers together. Check each committed step against the original contract. The verifier walks the ordered commits, rejects edits outside the approved paths, builds each candidate offline and runs the unchanged helpers twice in fresh containers. Each case compares the exit code and exact stdout and stderr bytes. An unstable case or incomplete capture is inconclusive.

```sh
python3 -m workbench.refactor verify --repo "$TARGET_REPO" \
  --contract "$BASELINE_EVIDENCE/contract.json" --contract-sha256 "$CONTRACT_SHA256" \
  --candidate "$CANDIDATE_COMMIT" --out "$CANDIDATE_EVIDENCE"
```

For an automated iBoard task, give `workbench.start` the frozen record and its SHA-256. Use the same image and memory limit that were recorded in the contract.

```sh
python3 -m workbench.start --id "$TASK_ID" --kind refactor --surface non-ui \
  --repo "$TARGET_REPO" --issue-file "$REQUEST" --source 'approved refactor' \
  --iterations 2 --seconds 1800 --image "$BASELINE_IMAGE" --memory-mb "$MEMORY_MB" \
  --source-mode image --build-source-image \
  --refactor-contract "$BASELINE_EVIDENCE/contract.json" --refactor-contract-sha256 "$CONTRACT_SHA256"
```

The task uses the frozen baseline and adds a permanent behavior criterion. The independent reviewer must cite the comparison report. Report the simplified structure, any unexplored behavior, the exact revision and evidence paths. The task pauses after verification when no delivery repository was provided. For an authorized fork, the normal publish and merge path revalidates the contract, exact candidate, ordered receipts and the same independent review before each remote write. With `--publish-only`, it stops after PR publication.

The comparison checks the behaviors covered by the frozen cases. If an ordered commit changes one, the task retains its report and stops. A follow-on repair cannot make that earlier commit pass, so review the retained sequence before trying again.

## Run a sequence with a check between writers

For a sweep over existing tracked files, first freeze the public behavior as described above. Write a plan that specifies one to eight ordered units. Each unit has an instruction, the exact files the writer may edit, and a separate check supplied by the owner. The check runs in offline Docker against the committed source in `/app`. On the parent it must print exactly the `before` marker followed by a newline and exit 1. On the changed commit it must print the `after` marker followed by a newline and exit 0. Both runs require empty stderr. Give unrelated errors distinct output so an environment problem cannot count as the expected starting condition.

The following plan illustrates one unit in a two-module rename. Use absolute canonical paths and the SHA-256 values of the actual files. Extend the array with subsequent units before approving the plan.

```json
{
  "schema": 1,
  "contract": {"path": "/path/to/frozen/contract.json", "sha256": "CONTRACT_SHA256"},
  "units": [{
    "id": "format-label",
    "instruction": "Consolidate the duplicate label formatter in formatter.mjs while preserving its public output.",
    "paths": ["formatter.mjs"],
    "check": {
      "helper": "/path/to/checks/formatter-shape.mjs", "sha256": "HELPER_SHA256",
      "args": [], "before": "DUPLICATE_FORMATTERS", "after": "ONE_FORMATTER"
    }
  }]
}
```

```sh
python3 -m workbench.refactor_sequence run --repo "$TARGET_REPO" \
  --plan "$PLAN" --sha256 "$PLAN_SHA256" --out "$NEW_OUTPUT" --seconds 900
```

Each writer receives only its selected source files in a fresh Claude Code session. The coordinator commits one batch to its detached worktree, compares public outputs with the original frozen contract and checks the requested change with the separate probe. On later candidates it reruns the earlier batches’ structural checks, including when two batches share a file. A cross-file effect can invalidate an earlier result even if public output still matches. The JSON journal under the output directory identifies the candidate, check reports and first blocked unit. Reuse the original arguments to inspect or resume the run. An interrupted writer with an unknown outcome stops for investigation. A changed contract or plan needs its own approval and output directory.

A completed sequence leaves the local candidate in `worktree` under the output directory. Keep the journal and worktree for review. PR publication still uses the repository's independent delivery process. Existing-file edits are supported; creating, removing and renaming files require a different workflow.
