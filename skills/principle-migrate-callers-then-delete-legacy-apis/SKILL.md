---
name: principle-migrate-callers-then-delete-legacy-apis
description: Coordinate replacement and removal of an internal API.
disable-model-invocation: true
---

For a coordinated internal API replacement with no external consumers, migrate every caller and remove the old API in the same change. Test the new public behavior and retire assertions that only pin the removed implementation.
