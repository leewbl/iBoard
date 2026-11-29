---
name: principle-make-operations-idempotent
description: Make interrupted or repeated operations converge on the intended result.
disable-model-invocation: true
---

Before reclaiming a claim or altering partial output, check whether a live writer still owns it. Leave active work alone; reconcile abandoned state against the goal. Publish complete files by atomic replacement. Exercise repeat invocation on the completed state and restart immediately before and after each state-changing step.
