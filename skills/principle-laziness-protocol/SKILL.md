---
name: principle-laziness-protocol
description: Remove duplicate decisions while keeping the change small.
disable-model-invocation: true
---

Make the smallest change that meets the requirement. Prefer removing duplicate logic to adding a layer. Compute a shared decision once at its owner and pass the simple result to consumers.
