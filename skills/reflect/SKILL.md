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

Short captures use one review call. Longer captures use successive calls over ordered event fragments, including the end of a long message. A final call receives the observations with their source roles, the selected skills and all captured human text in order. It can check a later correction even when a part reviewer missed it. If the human text and selected skills already exceed the 88,000-byte synthesis prompt limit, the review stops before making a model call. The proposal records the reviewed ranges, hashes and citations. The `--timeout` budget covers all calls together. If review fails, inspect the diagnostic before retrying.

Present the proposal in three groups. For an edit, show its problem, citation, destination, and exact replacement. In the rejected group, explain which case is temporary or already covered. Put behavior a test or script can catch in the backlog. Obtain approval for specific edit IDs.

```sh
python3 -m workbench.reflect apply --proposal "$PROPOSAL" --sha256 "$PROPOSAL_SHA" \
  --approve R1 --out "$RECEIPT"
```

Repeat `--approve` for additional selections. An approved body edit must refer to a skill used in the session. A trigger edit changes the single-line description. Apply rechecks source and destination hashes and retains accompanying files. A new local copy includes the source folder. An update changes just the reviewed `SKILL.md` content. The local receipt records planned and written hashes for each selected skill. Keep these files with the review. Reflection delivers local skill copies.
