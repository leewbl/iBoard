---
name: principle-outcome-oriented-execution
description: Plan and verify a migration against its intended final state.
disable-model-invocation: true
---

For a planned migration, name the intended final contract. At each phase boundary specify the allowed mismatch, a focused check of the changed path and how to roll back that phase. Skip throwaway compatibility layers. Finish by verifying the integrated path with static and runtime checks.
