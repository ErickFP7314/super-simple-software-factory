# Owner Review Task

## Variables

### prompt

{{prompt}}

### previous_envelope

{{previous_envelope}}

### context_handoff_dir

{{context_handoff_dir}}

## Task

Review how this factory has been performing and propose improvements to its agents' prompts.

1. Read `<context_handoff_dir>/digest.md`.
2. For every pattern you find, open the prompt file involved under `adws/adw_data/prompt_engineering/`.
3. Write `<context_handoff_dir>/proposal.md` and `<context_handoff_dir>/proposal.patch` as described in your instructions.
4. Emit your `Report` JSON.

If `prompt` carries a focus (for example "the builder keeps missing tests"), weigh the evidence toward it.

## Report

Respond with ONLY valid JSON matching `OwnerOutput`, with no prose before or after:

```json
{
  "status": "success",
  "summary": "<one sentence: N change(s) proposed, or why none>",
  "proposal_path": "<context_handoff_dir>/proposal.md",
  "patch_path": "<context_handoff_dir>/proposal.patch",
  "target_files": ["adws/adw_data/prompt_engineering/builder/system.md"],
  "artifacts": ["<context_handoff_dir>/proposal.md", "<context_handoff_dir>/proposal.patch"],
  "notes_for_next_agent": ""
}
```
