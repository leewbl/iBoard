---
name: principle-make-operations-idempotent
description: Make interrupted or repeated operations converge on the intended result.
disable-model-invocation: true
---

On retry, inspect actual state and apply the remaining changes. Make abandoned claims and partial outputs distinguishable from active work, publish files by atomic replacement, and test repeated calls and interruption at each state-changing boundary.
