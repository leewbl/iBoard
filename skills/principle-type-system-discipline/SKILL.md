---
name: principle-type-system-discipline
description: Parse external data into domain types and check all variants.
disable-model-invocation: true
---

Represent invalid states and mixed-up identifiers as compile-time errors. Validate semantic types once at construction, parse all external data into those types at entry, derive shapes from the owning schema and exhaust every variant.
