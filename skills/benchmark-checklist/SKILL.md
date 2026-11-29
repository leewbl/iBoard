---
name: benchmark-checklist
description: Estimate a checked invocation once or compare pinned workloads with alternating offline measurements and separate profiling.
disable-model-invocation: true
---

# Check a performance number

Choose the question first. If the user asks roughly how long one checked invocation takes, use the single-run procedure below. A choice between options, a speedup claim or a regression needs the comparison procedure.

## Compare versions

Write the claim before measuring. Read the helper and confirm what its timed region awaits, what it counts as one operation, and how it verifies the output. Record the build, flags, cache state, workload, concurrency, limits and any production tuning shared by both sides. Confirm the rate ceiling is meaningful for the operations being measured. Inspect host load before and after, and record competing workloads that may affect results.

Use a tracked baseline and descendant candidate. iBoard verifies the local baseline image against Git and overlays the candidate source on that same runtime. This workflow measures source changes using the baseline dependencies. If dependencies or compiled outputs change, build and verify the appropriate measurement environment before making a release claim.

Use the [OpenClaw contract](../verify-openclaw/skills-list-benchmark.json) as a starting point. The helper emits one JSON line with `kind: "iboard-benchmark"`, `unit: "ms"`, `elapsed_ms`, `completed`, `errors` and `digest`. Count completed work and check the expected output. Compute the expected digest independently and include it in the contract. Keep fixture setup, output comparison and teardown outside the timed region unless the user actually waits on them.

```sh
python3 -m workbench.benchmark --repo "$TARGET_REPO" --base "$BASELINE" --revision "$CANDIDATE" \
  --image "$BASELINE_IMAGE" --manifest "$BENCHMARK_CONTRACT" \
  --helpers "$BENCHMARK_HELPERS" --out "$EVIDENCE_DIR"
```

Use at least five alternating runs per side. iBoard records the median and range. On different revisions a directional result requires disjoint ranges, a material change and a median difference at least as large as the wider sample range. Compare the same commit against itself to check noise. When it shows an apparent directional difference, report the comparison as inconclusive.

### Decide whether a measured difference warrants action

Use `--explain-number` on the benchmark command above and include a `decision` in its manifest. The following values illustrate a hypothetical decision. Replace them with your decision and an estimate from comparable runs on your machine.

```json
{
  "decision": {
    "action": "Keep the change if the user request is faster by at least the predeclared material threshold.",
    "noise_floor_pct": 3,
    "noise_basis": "Prior same-commit repeats on this host varied by up to 3% of baseline median latency."
  }
}
```

The runner freezes these values before launching the workload. It expresses the larger within-side range as a percentage of the baseline median, the same denominator used for the median effect. A changed-version comparison stops as inconclusive when this spread exceeds the effect, even if the two ranges are disjoint. An effect at or below the declared noise floor cannot support a directional claim. On a same-commit control, either spread or median drift above the declared floor makes the control inconclusive. The evidence directory retains the samples and the reason. These are repeatability checks for the selected workload. A model evaluation needs separate evidence that trials on different tasks and models completed the requested work.

Record measured limiter evidence from a separate `profile` helper. Its `iboard-benchmark-profile` record includes the same workload counts and digest plus a `limiter`, a `hotspot` with tracked `path` and `contains`, and numeric `observations` with `metric`, `value` and `unit`. These runs are excluded from latency samples. Read their evidence and check whether the measured limit binds the app, runtime or load generator. Document production tuning in the contract. For a component result, add an `end_to_end` workload and explain how the component relates to the path users wait on. A directional observation that lacks this evidence remains inconclusive.

Report the verdict, unit, counts, range, limiter, configuration and evidence location. Scope conclusions to the measured workload. The supplied OpenClaw workload includes source CLI startup and an isolated synthetic workspace.

## Estimate a single invocation

Use `--ballpark` for an explicitly requested rough estimate. Supply the target commit and its locally available, verified image. The contract has four fields: `claim`, `scope`, `configuration` and `workload`. Inspect the helper first: it must execute the named operation, wait for completion and verify the returned content. A helper that prints precomputed expected values cannot establish that the application did the work.

For the bundled OpenClaw skills-list fixture, create the single-run contract outside the target checkout:

```sh
jq '{claim: "Estimate the time for one complete checked skills-list fixture invocation.",
     scope, configuration, workload}' \
  skills/verify-openclaw/skills-list-benchmark.json > "$BENCHMARK_CONTRACT"

python3 -m workbench.benchmark --ballpark --repo "$TARGET_REPO" --revision "$REVISION" \
  --image "$REVISION_IMAGE" --manifest "$BENCHMARK_CONTRACT" \
  --helpers skills/verify-openclaw --out "$EVIDENCE_DIR"
```

Report the duration and unit with **one run**, name the fixture and state the timing boundary. Docker supplies the interval from container start through process exit. It includes interpreter startup, fixture setup, the awaited OpenClaw command, output checks and fixture teardown. Docker image inspection, container creation and removal are outside this interval. Preserve the helper output alongside the Docker clock. An invalid clock, error count, work count or output digest makes the estimate inconclusive. Keep this result scoped to one complete invocation. For an isolated component time, instrument that component and use the comparison procedure when drawing a performance conclusion.
