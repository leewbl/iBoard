---
name: blast-radius
description: Check what a proposed change could break downstream and prove its decisive impact facts in isolated runs.
disable-model-invocation: true
---

# Blast radius

Read the selected diff and follow downstream callers, response shapes, stored data, and the relevant pinned dependency or configuration. Select the source lines that explain the risk, including callers outside the diff.

```sh
python3 -m workbench.blast_radius analyze --repo "$REPO" \
  --baseline "$BASE" --candidate "$HEAD" --intent-file "$REQUEST" \
  --source src/client.ts:30-62 --model "$REVIEW_MODEL" --out "$ANALYSIS"
```

Choose the one or two downstream facts the change relies on. Map each to an approved [Interrogate probe](../interrogate/SKILL.md). In the checks file, include the fact IDs required for delivery, the usual `interrogate` configuration, and one control per fact you wish to prove.

For example, suppose `fact-1` cites this line in a client that reads a stored state: `export const isActive = value => value === 'active';`. The unchanged `client-reply` probe fetches the record from the changed provider (`S2`, line 1), passes it to the client and reports either `CLIENT_ACTIVE` or `CLIENT_INACTIVE` from the returned value. Its normal expected marker is `CLIENT_ACTIVE`. Add the following fields alongside the Interrogate configuration:

```json
{
  "checks": {"fact-1": "client-reply"},
  "required": ["fact-1"],
  "controls": {
    "fact-1": {
      "before": "export const isActive = value => value === 'active';",
      "after": "export const isActive = value => value === 'inactive';",
      "marker": "CLIENT_INACTIVE",
      "upstream": {
        "source": "S2",
        "line": 1,
        "before": "export const readState = () => 'active';",
        "after": "export const readState = () => 'waiting';",
        "marker": "CLIENT_INACTIVE"
      }
    }
  }
}
```

Match the complete source line, including indentation. Change one plain string, integer or boolean literal in the product code cited by the fact. Keep the observer and its assertions fixed. For a downstream caller, include a separate control on a line actually changed in the provider, and cite that line in the analysis inputs. Let the unchanged observer consume the real provider result. Choose a negative result the observer can report on each successful invocation. A single working control records a local effect. It leaves a required downstream claim blocked, including when the cited consumer line appears in the diff. The current control supports ordinary workspace probes and generic image probes. Checks that need several lines changed, generated example drivers or the dedicated OpenClaw routing manifest require other evidence and remain unproven here.

```sh
python3 -m workbench.blast_radius run --repo "$REPO" --analysis "$ANALYSIS" \
  --sha256 "$ANALYSIS_SHA" --probes "$CHECKS" --out "$EVIDENCE"
```

Two independent containers must observe the normal result. The review panel checks these observations, the source and the proposed control. Each control then runs in its own fresh offline container. Use the identical command and change just one line in each copy. For a downstream claim, one run alters the consumer and another alters the changed provider. Each must exit successfully, lose the normal marker and produce its predicted negative marker. Review how the observer passes the provider result to the consumer. A script can call both independently without exercising that data flow. A missing control, timeout, crash, unchanged output or missing receipt leaves the required fact unproven and blocks delivery. Earlier reports can still be inspected; rerun their checks with controls before using them to authorize delivery.

Report what changed, the decisive fact, the risks with likelihood and impact, and the observations that cleared each tested risk. Give the cited product line, probe command, ordinary and control outputs, and evidence locations. A repeated mismatch records what the probe observed. Attributing that failure to the candidate requires a baseline comparison. For unresolved risks, say what to run before merging. A broader change can use the Interrogate model profile to give the observations to an independent panel.

Use `blast_radius attach --task "$TASK" --report "$REPORT" --sha256 "$REPORT_SHA"` to hand a passing report to an approved iBoard task. The task request and exact candidate must match. Keep task logs local and put only public observations and evidence digests in the PR.
