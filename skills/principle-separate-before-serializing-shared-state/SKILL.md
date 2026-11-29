---
name: principle-separate-before-serializing-shared-state
description: Separate independent writes and protect genuine shared invariants.
disable-model-invocation: true
---

Give independent concurrent updates separate storage and combine them on read, even when writers currently own different fields in one file. For a genuine shared invariant, use an enforced lock, atomic condition or single writer.
