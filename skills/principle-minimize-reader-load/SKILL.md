---
name: principle-minimize-reader-load
description: Simplify state and forwarding that obscure a reader's path.
disable-model-invocation: true
---

Trace both the origin and writers of a value. Inline one-purpose pass-through layers, prefer a local return or derived value to synchronized mutable copies, and express the invariant once at its boundary.
