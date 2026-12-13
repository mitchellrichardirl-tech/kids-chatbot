# Guardrail policy files

`policy.yaml`, `lists/`, `prompts/`, `replies/`, `helplines.yaml` — specification 6.9. The app reads them once, when it starts (backlog M2-01; the loader is `app/kidschat/guardrails/policy.py`, whose docstring describes each file). A change takes effect at the next start, is recorded in the parent-action log, and should be followed by the guardrail test run (specification 9.9).

If a file is missing or not right, the app still starts: the parent pages work, the technical log names the file and the problem, and children see "I'm resting right now" until it is mended. The hard floor of 6.3 (G1 to G6 and G9) cannot be relaxed here; a line that tries is ignored with a warning.

The topic table, the prompts and the prepared replies were read through line by line with the parent in M2-05 (review guide `reviews/M2-05.md`). A shipped band instruction is at most 275 words (a test holds this; the loader refuses more than 350). The word lists were completed with the parent in M2-07, one list at a time; the choices are in BACKLOG.md OQ-49. Each list's header says what it holds, its syntax (phrases, `@` word sets, `re:` patterns) and what is left out and why. The crisis list and the app's built-in copy (`app/kidschat/guardrails/builtin/crisis.txt`) must stay the same; a test checks this.

The Irish helpline numbers must be verified against each service's own published details before first use (specification Appendix B).
