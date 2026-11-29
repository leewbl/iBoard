---
name: principle-laziness-protocol
description: Remove duplicate decisions while keeping the change small.
disable-model-invocation: true
---

Find the owner of a repeated decision. Compute the answer there once for the same input and pass that value to the consumers. A helper called independently by every consumer still repeats the computation. Remove redundant logic before introducing another layer.
