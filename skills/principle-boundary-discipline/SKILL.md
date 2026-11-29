---
name: principle-boundary-discipline
description: Define the contract between a transport adapter and application logic.
disable-model-invocation: true
---

Translate external values and errors in thin adapters. When several entry points accept the same domain value, share its validation and construction. Give the core typed inputs and outputs; it should work without a transport or a second round of validation.
