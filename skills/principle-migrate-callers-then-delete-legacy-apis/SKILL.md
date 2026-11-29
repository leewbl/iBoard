---
name: principle-migrate-callers-then-delete-legacy-apis
description: Coordinate replacement and removal of an internal API.
disable-model-invocation: true
---

For a coordinated internal API replacement with no external consumers, migrate every caller and remove the old API together. Before retiring tests that inspect its internals, carry the meaningful inputs, edge cases and observable effects into checks of the new contract.
