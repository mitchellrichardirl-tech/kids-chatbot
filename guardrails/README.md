# Guardrail policy files

`policy.yaml`, `lists/`, `prompts/`, `replies/`, `helplines.yaml` — specification 6.9. The app reads them once, when it starts (backlog M2-01; the loader is `app/kidschat/guardrails/policy.py`, whose docstring describes each file). A change takes effect at the next start, is recorded in the parent-action log, and should be followed by the guardrail test run (specification 9.9).

If a file is missing or not right, the app still starts: the parent pages work, the technical log names the file and the problem, and children see "I'm resting right now" until it is mended. The hard floor of 6.3 (G1 to G6 and G9) cannot be relaxed here; a line that tries is ignored with a warning.

What is here now is a first version: the topic table of 6.3 as `policy.yaml`, the band instructions of M1-10 as the prompts, prepared replies in the shape 6.5 and 6.6 ask for, and starter word lists. The content is reviewed and completed in M2-05 (prompts, replies, the table) and M2-07 (the lists).

The Irish helpline numbers must be verified against each service's own published details before first use (specification Appendix B).
