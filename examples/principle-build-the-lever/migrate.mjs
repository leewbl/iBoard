#!/usr/bin/env node
// Migrate saved board profiles (one JSON document on stdin -> migrated JSON on stdout).
// Rule: for each object in a top-level "profiles" array whose "enabled" === true and
// which has an own "shade" key, set color = shade only if "color" is not already an
// own key (existing color wins), then delete "shade". Everything else untouched.
import { readFileSync } from "node:fs";

const doc = JSON.parse(readFileSync(0, "utf8"));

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
