---
name: principle-sequence-verifiable-units
description: Sequence a series of changes with a check at each boundary.
disable-model-invocation: true
---

For a defect, run the failing behavior check before changing code and rerun it after the fix. For migrations, first establish which callers still need the old behavior. Remove only verified obsolete paths, then reshape what remains in small batches. Run the relevant check between batches, including scripted edits. A unit whose observed result differs from its frozen expectation stays open. Record the mismatch, stop the sequence and fix or revert it. Any change to the expected behavior requires its own decision and evidence.

For an approved behavior-preserving sweep of existing files, use the [refactor sequence workflow](../refactor/SKILL.md#run-a-sequence-with-a-check-between-writers) with the frozen public behavior and the owner’s check for each batch. The coordinator admits the next writer after those checks pass.
