---
name: bro
description: Rewrite the prior reply in plain language while retaining facts, numbers, commitments and uncertainty.
disable-model-invocation: true
---

# Restate the previous reply

Rewrite your immediately preceding **assistant reply** in the same language. Give the point once, as if explaining it to a colleague. Aim for the same length or shorter. Replace each piece of jargon with its everyday meaning and leave the original term out when that meaning is enough. Keep names, quantities, units, uncertainty and promised actions intact.

For a measurement, preserve what was actually measured. A percentile is a cutoff: give the fraction at or below it in one short clause. Keep any speculation or next step in a separate short sentence. Return only the rewrite. Use the conversation directly. If the previous reply is unavailable, ask the user to paste it.

For a caller that explicitly requests a saved rewrite and evidence, iBoard also provides `python3 -m workbench.intent_review`. Use `collect --mode bro --request <previous-reply.txt> --out <evidence.json>` in a private task directory, then `review --evidence <evidence.json> --sha256 <digest> --model <model> --out <report.json>`. This path sends the selected reply to the configured reviewer. Read the retained `answer.restatement` and compare it with the original.
