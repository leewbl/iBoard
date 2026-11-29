---
name: principle-foundational-thinking
description: Choose representations and sequence the work that depends on them.
disable-model-invocation: true
---

Before feature logic, map reads and writes, choose core types for the common paths and isolate state that concurrent writers could corrupt. Remove obsolete scaffolding in scope, then land shared types and checks in small verifiable units before their dependents.
