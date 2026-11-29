---
name: automate-me
description: Turn recurring project working conventions into a reviewed personal mode skill.
disable-model-invocation: true
---

# Automate me

Use this workflow to capture how a person wants agents to work. For a single procedure, such as writing commit messages, use the [skill authoring workflow](../author-skill/SKILL.md) directly.

Find a matching mode in the selected host's project and personal skills directories. The location command searches category folders, reports conflicting matches, and suggests a destination when creating a mode. Use `--update` for a requested update with one match, or `--select` with the user's chosen path. An explicit fresh start leaves existing skills in place.

```sh
python3 -m workbench.automate_me locate --repo "$TARGET_REPO" --handle "$HANDLE" --host claude
python3 -m workbench.automate_me sources --repo "$TARGET_REPO" --host claude
```

Both commands work with `--host cursor`. The history listing shows candidate files from the project's host directory without opening messages. Its optional `--since` filters by file modification time. Select the relevant files. Use `collect --since` to filter the actual message dates. For an update, pass `--existing "$MODE_SKILL"` so the cutoff includes the latest commit to that file, including in a separate personal Git repository. Supply a cutoff when including history for an untracked skill.

```sh
python3 -m workbench.automate_me collect --repo "$TARGET_REPO" \
  --session "$SESSION_A" --session "$SESSION_B" --out "$EVIDENCE"
python3 -m workbench.automate_me mine --evidence "$EVIDENCE" \
  --sha256 "$EVIDENCE_SHA" --model "$OPENAI_MODEL" --out "$PROPOSALS"
```

Repeat `--session` for Claude Code exports or `--cursor-session` for canonical Cursor project transcripts. Read the local snapshot before sending it to the configured reviewer. The collector retains user text, source line and session, strips host reminders and excludes tool results. It rejects oversized selections as a whole. Recollect legacy snapshots to recover turns the old collector omitted.

By default, the miner looks for evidence across both weeks and sessions. Use `mine --slice-by session` to compare separate conversations within one week or when Cursor has no timestamps. This mode makes a cross-session claim. For undated history the reviewer has only file order within each conversation; a date cutoff requires dated messages. One conversation or an empty selection can still support a directly stated preference.

An independent review sees every retained user turn, including turns that earlier reviewers did not cite. Read its original quotes, reasons and any withheld proposals before choosing rules. Keep the evidence and approvals local. Use the host's question tool when available, or ordinary chat in print mode. Ask one or two questions about the areas that matter and the concrete rules. Offer multiple choices where several answers apply. End with a free-text opportunity for exceptions or corrections. For an update, focus on what has changed.

```json
{
  "mode": "example-mode",
  "selected": ["P1"],
  "direct": [{"area": "response", "rule": "Lead with the result."}],
  "remove": []
}
```

The areas are `response`, `autonomy`, `scoping`, `delegation`, `quality`, `verification`, `delivery` and `skills`. New modes default to explicit invocation. Set the optional boolean `allow_model_invocation` only when the user specifies their invocation preference. Existing invocation settings otherwise carry forward. Put direct corrections here instead of editing the proposal evidence. During an update, `remove` matches the exact text of one existing bullet without its leading dash.

```sh
python3 -m workbench.automate_me draft --proposal "$PROPOSALS" \
  --sha256 "$PROPOSAL_SHA" --approval "$APPROVAL" --out "$DRAFT_DIR"
```

Review the resulting `SKILL.md` with the [unslop](../unslop/SKILL.md) writing guidance and show it to the user. Keep only specific, durable conventions. Use existing local skill references and incorporate the user's feedback by changing the approval and rendering into a fresh draft directory. For updates, the tool checks that the original skill still matches the collected version. The draft preserves its existing sections and applies confirmed additions and exact removals.

When asked to land the result, work in a separate Git worktree. For a new Claude Code mode, put the mode folder directly below the project or personal skills root. Claude Code 2.1.285 listed that layout in a fresh host session. Category-nested modes may require relocation to load. Preserve the path of an existing mode unless the user wants to move it. For Cursor, `locate` preserves an established project category for the handle. Check the diff and skill metadata, then use the project's authorized PR workflow.
