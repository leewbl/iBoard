#!/usr/bin/env node
// Migrate saved board profiles (one JSON document on stdin -> migrated JSON on stdout).
// Rule: for each object in a top-level "profiles" array whose "enabled" === true and
// which has an own "shade" key, set color = shade only if "color" is not already an
// own key (existing color wins), then delete "shade". Everything else untouched.
import { readFileSync } from "node:fs";

// Preserve irrelevant numeric values exactly (e.g. 9007199254740993) by keeping
// the original literal via the reviver's context.source and JSON.rawJSON.
const doc = JSON.parse(readFileSync(0, "utf8"), function (_key, value, context) {
  if (typeof value === "number" && typeof context?.source === "string") {
    return JSON.rawJSON(context.source);
  }
  return value;
});

if (doc && typeof doc === "object" && Array.isArray(doc.profiles)) {
  for (const profile of doc.profiles) {
    if (
      profile &&
      typeof profile === "object" &&
      !Array.isArray(profile) &&
      Object.hasOwn(profile, "shade") &&
      profile.enabled === true
    ) {
      if (!Object.hasOwn(profile, "color")) {
        profile.color = profile.shade;
      }
      delete profile.shade;
    }
  }
}

process.stdout.write(JSON.stringify(doc, null, 2) + "\n");
