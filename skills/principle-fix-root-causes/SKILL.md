---
name: principle-fix-root-causes
description: Trace a reproduced fault to the first incorrect decision.
disable-model-invocation: true
---

Reproduce the symptom and trace the first wrong decision, instrumenting runtime state if needed. Handle legitimate edge cases where they fail; trace impossible states to their producer. Find other paths with the same flaw, and suggest a cheap signal if diagnosis was costly.
