---
name: tdd
description: Reproduce a selected bug with a focused failing test before implementing the fix, then verify the identical test on the candidate.
disable-model-invocation: true
---

# Focused regression

For a required test-first fix, pass `--require-regression` to `python3 -m workbench.start --kind bug` along with the usual task arguments. This freezes the requirement at intake. If a supported test cannot demonstrate the reported behavior, record the reason and keep the task blocked. The bug-fix playbook exposes the same entry point as its `test-first` action.

Use for an explicitly selected bug when the user asks for a regression test or the affected entry point has a cheap deterministic check. Start the bug through [optimize](../optimize/SKILL.md) and include the intended behavior and relevant entry point in the task request. In source-verified image mode for OpenClaw, prefer the native Vitest adapter when a registered project can discover the new `src/**/*.regression.test.ts` file. Select `unit`, `unit-fast`, `agents-core` or `gateway`. Plan one top-level test with the exact test name and a distinctive expectation message. Keep the original Vitest configuration and dependencies.

For a standalone check, supply a new `*.regression.test.mjs` path, ESM source, the expected assertion message, and a success marker. On both revisions Node runs the frozen test at `/workbench-regression/check.mjs` with the project root as its working directory. An import such as `../packing.mjs` resolves relative to the harness file. To load a tracked application module, use its path from the project root. For example, adapt the module path and call its actual exported behavior:

```js
import { resolve } from 'node:path';
import { pathToFileURL } from 'node:url';
const subject = await import(pathToFileURL(resolve(process.cwd(), 'src/subject.mjs')).href);
```

The same source can run directly as `node scripts/example.regression.test.mjs` from the project root. Assert the expected behavior and print success only after the assertion passes. A module-loading error leaves the required baseline failure unproven.

The coordinator runs the same test bytes in two read-only, offline Docker containers on the clean parent revision. The native adapter mounts only the new file at its eventual source path, so existing test discovery and imports apply. Both runs must fail at the expected assertion. The independent baseline review checks that the assertion demonstrates the reported issue. Only then does the coordinator add the test to the worktree and ask the implementer to fix the code. For native green runs, Vitest executes the committed test in two fresh candidate containers with no test overlay. Keep the ordinary reproduction, resolution, and neighboring tests.

For a new required regression, the plan's `tdd.criterion` names the exact acceptance criterion exercised by its assertion. For example, if the criteria are “discard partial minutes” and “reject negative inputs”, a 59-second rounding test belongs to the first. The baseline reviewer must confirm that ID before implementation. Each run records the criterion text and revision. During final review the selected criterion must cite both independent runs together. Neighboring criteria still need their own supporting observations. Earlier tasks retain the review contract recorded at their intake. Before a PR can be published or merged, the delivery gate checks those citations, all four report hashes, runtime identities, and the tracked test blob. For a required regression it also checks four distinct container IDs, the source mode, the memory limit and the image for each revision against the frozen settings. A candidate built from source carries its commit and base image into that check. The PR summarizes the failed-before and passed-after runs.

For a new required standalone regression, use constant red and green messages in the test source. Node can print the actual value separately. On an ordinary new workspace-mode bug task, if a planned test constructs its message dynamically or its two markers contain one another, the planner gets one read-only correction before the first run. The original criterion, test path and plan commands remain bound.

If the planner returns a complete strict bug plan followed by a “Plan summary” paragraph, the coordinator can ask it once, read-only, to confirm the digest of the original proposal. The recorded plan and its commands still have to pass the ordinary checks. An ambiguous second proposal, changed criterion or failed confirmation leaves the task paused.

If the impact assessment cites an ineligible report ID, the reviewer gets one opportunity to reassess the same evidence on the same candidate. A second invalid citation stops verification. Both responses are retained.

OpenClaw discovers native tests through its configured project selectors. The standalone script uses the dedicated iBoard gate. Register a standalone script with the project's own tooling if it should run in future routine checks.

For an ordinary bug task that left the focused test optional, an impractical regression can be documented alongside the closest meaningful executable scenario. State what was measured and why the focused test was impractical.
