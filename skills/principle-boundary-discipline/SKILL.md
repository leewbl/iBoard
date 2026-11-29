---
name: principle-boundary-discipline
description: Define the contract between a transport adapter and application logic.
disable-model-invocation: true
---

Parse external input into domain types and translate errors in a thin adapter. Keep business decisions in pure functions with domain inputs and outputs. Once input is validated, internal callers can rely on that contract.
