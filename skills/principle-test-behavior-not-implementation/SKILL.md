---
name: principle-test-behavior-not-implementation
description: Test the public contract and verify the test can detect broken behavior.
disable-model-invocation: true
---

Drive a concrete public input and derive expected values, errors and effects from its contract. Check the test detects a broken result yet survives internal refactoring. Pair forbidden effects with a case requiring them; assert caller-visible error types.
