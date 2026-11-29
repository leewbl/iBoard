---
name: reflect
description: Review one project session and apply approved improvements to local copies of existing skills.
disable-model-invocation: true
---

# Reflect

When the user asks to reflect, select the active Claude Code session in this workspace and the existing skills relevant to the work. Include a missed skill if its trigger may need a more precise description.

Collect the session and selected skills locally. The command below uses the shell's `CLAUDE_CODE_SESSION_ID`. If the shell lacks that variable, pass `--session-id` with the exact ID supplied by the host. Inside this skill Claude Code supplies `${CLAUDE_SESSION_ID}`. To review a saved transcript, pass `--session /absolute/chat.jsonl`. Collection checks the project and session identity.

Inspect the evidence before passing its digest to the read-only reviewer. It includes line and block IDs, the source hash, scrubbed message and tool-result text, excluded-content counts, skill hashes and proposed destinations. Private thinking, binary attachments and unselected tool arguments are excluded. The raw JSONL limit is 16,000,000 bytes. If a previous capture shortened a message, collect the original transcript again.

```sh
python3 -m workbench.reflect collect --repo "$TARGET_REPO" \
  --skill "$FIRST_SKILL_MD" --skill "$SECOND_SKILL_MD" --out "$EVIDENCE"
python3 -m workbench.reflect propose --evidence "$EVIDENCE" \
  --sha256 "$EVIDENCE_SHA" --model "$OPENAI_MODEL" --out "$PROPOSAL"
```

Destinations default to the current project's `.claude/skills/<skill>/`. Pass `--user-scope` during collection when the user explicitly wants a personal copy. The current local copy supplies the editable text when one already exists. Installed plugin files can supply the initial template.

Short captures use one read-only review. For longer captures, the reviewer reads ordered fragments and cites exact quotes. When the observations, selected skills and complete captured user text fit the 88,000-byte prompt, one final call compares them directly.

When they exceed that limit, iBoard drafts the findings from cited observations. It then sends the same draft to a separate review call for each window of original user text, in order. Each objection must quote the text in that window. An objection permits one revised draft, and every window must then clear that revision. An unchanged draft, a remaining objection or an incomplete review stops the proposal. The shared `--timeout` covers the original readings, drafting, revision and checks. To save the cited objections when revision fails, pass `--blocked-report /path/to/rejection.json` to `propose`. Choose a fresh file outside the selected skill folders. This diagnostic cannot be applied.

Inspect `review.human_review.rounds` in a windowed proposal to see each draft, its digest, the text ranges checked and any objections. For this path, `human_review.completed_seconds` includes the last check. `final_call` gives the timing of the synthesis that produced the final draft. The reviewer can still misunderstand the text. Review the proposed wording and the original citations before choosing any edit IDs. If the draft, selected skill text or cited observations are too large for an individual call, the command reports the limit.

Present the proposal in three groups. For an edit, show its problem, citation, destination, and exact replacement. In the rejected group, explain which case is temporary or already covered. Put behavior a test or script can catch in the backlog. Obtain approval for specific edit IDs.

```sh
python3 -m workbench.reflect apply --proposal "$PROPOSAL" --sha256 "$PROPOSAL_SHA" \
  --approve R1 --out "$RECEIPT"
```

Repeat `--approve` for additional selections. An approved body edit must refer to a skill used in the session. A trigger edit changes the single-line description. Apply rechecks source and destination hashes and retains accompanying files. A new local copy includes the source folder. An update changes just the reviewed `SKILL.md` content. The local receipt records planned and written hashes for each selected skill. Keep these files with the review. Reflection delivers local skill copies.
