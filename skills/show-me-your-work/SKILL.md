---
name: show-me-your-work
description: Keep and audit an append-only trail of iBoard task decisions, using actual commits and evidence.
disable-model-invocation: true
---

# Show the decisions for an iBoard task

For work outside a managed iBoard task, run the bundled helper from any working directory. Give it a local log path followed by the five fields. The helper creates the directory and six-column header on first use, timestamps the decision in UTC, and appends one row under a file lock. It requires a Unix shell and Python 3. You can also start with the [TSV template](references/decision-log-template.tsv).

```sh
"$SKILL_DIR/scripts/log.sh" ./notes/decisions.tsv repair "Reverted option B" \
  "The empty screen contradicted the expected confirmation" ./notes/receipt.png "Reverted"
```

Set `SKILL_DIR` to this skill's directory. A portable log can contain ordinary paths or links. For a managed task, use the commands below to bind evidence to the run and check it during a review.

Use the task record explicitly selected by the user. iBoard records workflow
decisions in `decisions.tsv` alongside task evidence. To inspect them, run from
the plugin root:

```sh
python3 -m workbench.decisions audit --task /path/to/task.json
```

Use `--run ID` for one run. Follow the original evidence. The audit confirms
artifact bytes and local commit identities. PR links and mutable task records
are marked separately so they can be inspected directly. A file hash alone
cannot prove that a decision or assertion was correct.

Record an additional decision or correction under the actual run identifier:

```sh
python3 -m workbench.decisions record --task /path/to/task.json --run RUN_ID \
  --phase reproduce --decision 'Selected the user-facing entry point' \
  --why 'It exercises the reported behavior' --artifact baseline-report.json \
  --result 'Verified the baseline behavior'
```

`python3 -m workbench.decisions template` prints the upstream TSV header. An ordinary `record` creates the same header when needed. To cite a particular line of source, use `--source-line 'FULL_COMMIT:path/to/file:42'`. The audit reads the line from Git at that commit. The cross-model reviewer receives the original text, even after the checkout changes. Use an execution report to support claims about runtime behavior.

Use `--commit` with the full SHA, or `--pr` with an exact GitHub pull request
URL when appropriate. A different run receives a start marker that names the
time range of inherited rows. Append a correction when a row is wrong.

Before handing back a run, use a configured Codex model from OpenAI to review
the GLM stage receipts and the corresponding evidence:

```sh
python3 -m workbench.decision_review --task /path/to/task.json --run RUN_ID --model OPENAI_MODEL --markdown
```

This command sends the selected run's decisions, bounded transcript excerpts,
and evidence observations to the OpenAI reviewer. Use a run that the user
has authorized for that review. For an earlier run, explicitly select its
transcript inside the task directory with `--transcript FILE --work-provider VENDOR`.
The report distinguishes an observed GLM provider from a declared provider.

For a visual claim, point the decision row directly at its task-local PNG. To let the OpenAI reviewer see its pixels, append `--inspect-image-row 4` to the review command, replacing 4 with the TSV row number reported by `decisions audit`. Repeat for up to four distinct rows. The command normalizes each selected image, strips descriptive metadata, retains supported numeric color information, rejects embedded ICC and HDR profiles, and records the original and submitted hashes, dimensions and attachment order. Unselected screenshot bytes stay local. Check the row's transcript citation and the reviewer's visible observation before relying on a conclusion about what the screen displayed. A screenshot alone cannot establish that data was persisted.

`--markdown` prints a handoff with the reviewing model, specific rows, gaps and any transcript truncation. The JSON report on disk retains the evidence mapping. A retained trace that fits the model input budget is included in full. When some of the trace or output was omitted during capture or review, the handoff flags the affected transcript IDs.

Report the reviewer's model and its specific flags under **Attention**.
An exit status of 1 indicates that the saved report contains flags. If no
review could be performed, report the missing review. Append corrections with
links to the review evidence and keep the prior rows.
