# A smaller first version — what is possible

**Date:** 25 November 2026 · **Status:** for your decision. Nothing here has been built or reordered yet.

## The short answer

**Partly.** A version that the *children* can use cannot be made much smaller. What the specification requires before any child uses the system (8.4 step I, 9.1) is most of the system: the guardrails, the proof that they work on the real models, and HTTPS on the home network. Cutting into that is not a matter of order; it means dropping protections, and I would not do that quietly.

What *can* be done without redoing work is to change the order, so that you find out early whether the project is worth finishing, and to stop at points where **you**, not the children, can use it.

| Step | What you learn or get | Who uses it | Work | Your time |
|---|---|---|---|---|
| **0. Try the models** | Are the models fast enough and good enough on your graphics card? | You alone | No code | One evening at the host PC |
| **1. Try-out** | The real sign-in and chat pages, with the real model answering | You alone | 6 stories | About 10 reviews |
| **2. Guardrails at work** | Every check of section 6 running on what you type; the pages where you read conversations | You alone (see below) | 15 more entries | About 25 reviews, plus reading the prepared replies |
| **3. The rest** | The children on their own devices | The family | 50 stories, 33 of them on the host PC or the family's devices | Most of the host-PC work |

Today 15 of 86 stories are done. By the backlog's own sizes, step 1 is three to four weeks of part-time work and step 2 about twice that; how long it really takes depends mostly on how fast the hand-overs can be reviewed.

**I recommend step 0 now.** It costs one evening and no reviews, and it answers the question everything else rests on. If the models are too slow or too poor on your PC, none of the remaining 71 stories is worth building as specified.

## Step 0 — Try the models (no code)

Install Ollama on the host PC, fetch one candidate chat model and the safety model, and type to them for an evening: how long does an answer take, and is it any good?

- The specification keeps Ollama inside a container, because an Ollama installed on Windows answers any program and any Windows account on the PC, including the children's, with no guardrails at all (4.3 C3). So this is a trial for one evening: your account only, do not leave it running, and uninstall it afterwards (or quit it and switch off its start at sign-in). It needs your yes, as a departure from decision 10.
- The models are several gigabytes; C: is short of space, so they should go to E:.
- What it shows is a best case: one model answering without the two safety checks that the full system adds to each answer.
- The alternative is to do the backlog's first host-PC session now (M1-19 to M1-23: the separate WSL distribution, Docker, the graphics card inside a container, both models loaded together). That is needed anyway, wastes nothing and tests more, but it is several evenings, and I can only write its steps, not try them here.

## Step 1 — Try-out (you alone)

| Story | What | Size |
|---|---|---|
| M1-08 | Conversations and messages | M |
| M1-09 | Model gateway (talks to Ollama; one question at a time; time limits) | M |
| M1-10 | Message flow, with a placeholder where the guardrails will go | M |
| M1-11 | "Resting" and "something went wrong" instead of errors | M |
| M1-12 | Sign-in pages | M |
| M1-14 | Chat page | L |

**There are no guardrails at all in this step.** The model's answers reach the screen unchecked. It is for you, not for a child, not even with you beside them.

What is temporary in this step, and thrown away later:

1. **A stand-in for the set-up pages**: a short command that makes your two accounts and records which model to use. The real set-up flow (M1-18) replaces it.
2. **The database itself.** It is a development database: unencrypted, in your development folder, with your test conversations. It is deleted before the real installation, which starts from an empty one.
3. **How the model server runs**: as in step 0, or in a container if the host-PC session has been done by then. With your present WSL networking, the app in the dev container cannot reach an Ollama that listens only inside Windows; one of the two has to give, and I can only work that out with you, not test it here.

None of this changes the app's code. One thing does get touched twice: the lock (M1-07) is built after the message flow and the chat page in this order, so it will reopen them to add the locked state. The seam for it exists already, and step 1 builds to it; it is a modest addition, not a rewrite.

## Step 2 — Guardrails at work (you alone)

Adds: lock and unlock (M1-07); the first half of the parent pages — your sign-in page, the list of accounts, the conversation viewer with withheld answers shown in place (M1-16); the policy files and their content (M2-01, M2-05); the crisis test cases (M2-02); the layers of section 6 (M2-06, M2-07, M2-08, M2-10 to M2-14); the first half of the "needs a look" list (M2-15); change my PIN (M1-13).

Still missing at the end of step 2, all of it in step 3: the language check (M2-09); the alerts to you (M2-16); the large test lists (M2-03, M2-04) and the runs on the host PC that prove the guardrails against the real models (M2-17 to M2-19); the choice of model (M5-01); the check of the helpline numbers, which are still from memory (Appendix B); HTTPS, so nothing reaches the wifi; backups; the encrypted, separate place for the real database.

**Could a child use it at this point, with you beside them?** Only by an exception to the specification that you would make on purpose and that would be recorded in Appendix A. The list above is what the child would be relying on you for. At the least the helpline numbers would have to be checked first, and the conversations would lie unencrypted in your development folder. I do not recommend deciding this now; it is easier to judge after you have seen step 2 yourself.

## Why the order can change without rework

- The stories are the backlog's own, each built and tested to the specification.
- A part of some stories moves to where it belongs: M1-11's "system locked" case to M1-07; the status-page messages of M2-01 and M2-10 to the status page (M1-17); M1-16 and M2-15 are each split in two.
- The large test lists (M2-03, M2-04) would be written after the rules exist, where 9.1 wants them written before. To keep the point of that rule, they would be written by a sub-agent that has not seen the rules.
- The backlog's go/no-go checks on the host PC (M1-23) come before the guardrails for a reason: if the safety model does not fit beside the chat model, the design changes (4.11). Step 0 is what stands in for that check here.

## Found today: the session cookie in a browser during development

I tried the sign-in from M1-06 in a real browser (Chrome 131) for the first time. Over plain http on `localhost`, Chrome refuses the session cookie because its name starts with `__Host-`. It works over https, as in the installed system; my earlier checks used `curl`, which does not apply that rule. Development mode needs its own cookie names before a page can be tried in a browser. It is a small change confined to development mode, and I would make it with M1-12 (OQ-31 in the backlog).

## If you want the full system itself to be smaller

That is a different exercise: going through what version 1 includes and deciding what it can do without for now (for example the e-mail alert, export, the search tool, key rotation from the pages, the packaged update and rollback). Each would be a change to the specification, and some touch safety. I have not done that here. If you want it, say so, and I will prepare a one-page list with what each saves and what it costs.

## What I need from you

Which of these:

1. **Step 0 first** (my recommendation): you try the models for an evening; I write the steps.
2. **Straight to step 1**: I carry on with M1-08.
3. **The one-page list** of what version 1 could leave out.
4. Stay with the backlog's order as it is.
