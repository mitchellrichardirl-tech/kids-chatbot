# Kids Chatbot — Development Backlog

**Version:** 0.36 (27 December 2026) · **Derived from:** ARCHITECTURE.md v1.8 · **Status:** draft for agreement; progress below.

## Progress

As of 27 Dec 2026. Story detail is in the milestone tables; choices are in the open questions.

**Next:** the rest of MVP.md step 2: M2-10 to M2-14, the first half of M2-15.

**Hand-over:** since M1-05, each story is handed over on its own. Review guides in `reviews/` until 2 Dec 2026; since then choices go into the open questions and the hand-over.

**Tests:** 7,198 unit and integration tests pass on the merged branch (27 Dec 2026); the 17 browser tests were not in that run. Known flaky under a full run: the listener tests (M2-21), clock races (OQ-46), speed tests (M2-20).

### Done: foundations (M0, M1 base)

- **M0-01 to M0-07:** repository and dev container; uv project and lock file; test harness; stand-in model server; configuration loader; technical log that takes no free text; clock and identifiers.
- **M1-01 database layer:** one connection function; single writer; numbered forward-only migrations; erasing writes that leave nothing in the write-ahead file.
- **M1-02 schema:** the thirteen tables of 5.3 as migration 0001, with the rules of 5.3, 5.4 and 5.6 that a database can enforce.
- **M1-03 encryption at rest:** formats 0, 1 and 2; associated data; chat key and locked-writes key from the unlock secret; check value; `crypto_meta`. Includes the primitives for locked writes and re-encryption; the lock state itself is M1-07.
- **M1-04 accounts and credentials:** PIN and password rules with the bundled lists; Argon2id off the request loop; lockout; parent delay; global slow-down; parent-action log writer.
- **M1-05:** a route list per side (no parent route on the family port). At start: read the configuration, open the database, migrate, log "migration".
- **M1-06a–c sessions:** session rules in the database; the cookie with the 7.5 flags; one check that tells a route who is asking; sign-in, PIN again and sign-out (JSON until M1-12); the Origin check and session token; the parent's list of an account's sessions.
- **MVP.md step 0:** the parent tried the candidate models on the host PC (decision 79, with its outcome).

### Done: MVP.md step 1, the try-out (complete)

- **M1-08 conversations and messages:** the 24-hour rule; closing by the limit; care mode; message kinds and statuses; withheld answers; pending answers marked failed at start.
- **M1-09 model gateway:** one answer at a time for the household, with queue places; progress while writing; time limits; the safety model's verdict; both models kept loaded; status-page data.
- **M1-10 message flow:** store, then a placeholder check (allows everything until M2), queue, answer in the background; the page polls. The model sees the band instructions (first version, until M2-05) and the last six exchanges the child saw.
- **M1-11 failure words:**
  - "I'm resting right now — try again later": model server not running, or no model.
  - "Something went wrong, try again": time-out, server error, restart mid-answer.
  - Models reloaded when the server comes back. On stop, answers in progress are marked failed. The "system locked" row of 4.8 came with M1-07.
- **Faster tests** (parent's request; a run had reached 2.5 minutes): `make test` on every core (pytest-xdist); one stand-in server per run; two load-sensitive tests made to wait for what they check. About a minute on four cores.
- **M1-12 sign-in pages:** "Who are you?" with names and colours; PIN keypad; password field; PIN again after 30 minutes idle; "Too many tries" with the built-in helplines; parent sign-in (OQ-32); the 7.6 headers; the development cookie (OQ-31). Rules shown before typing moved to M1-13.
- **`make try-setup`:** temporary set-up for step 1. Asks for the parent password, the parent's chat account and the chat model; reports whether the server has the models.
- **M1-14a chat page** (M1-14 split 26 Nov 2026): whose chat it is; the saved-chats notice; the conversation; sending; "Thinking…", "You're next…", "Writing…" with a moving bar; paragraphs, lists, bold and italics, never a link; "New chat"; "Switch person".
- **M1-14b:** "My past chats" (newest first; an open one can be continued); web-app manifest and home-screen icons.
- **M1-13 change PIN or password:** after entering the current one; switch between PIN and password; forced change after a parent's reset; rules on the page before typing, ticked live, common-list check in the page from the server's lists; a test holds page and server rules to the same answers.

### Done: MVP.md step 2 (in progress)

- **M1-07 lock:**
  - With "unlock at start" on, the app starts locked. Children see "I'm resting right now". Messages are stored to the locked-writes key and answered "resting".
  - The parent pastes the unlock secret: the chat key is held in memory only; locked writes are re-encrypted (count logged); chats return.
  - "Lock now" overwrites the keys.
  - The try-out set-up turns it on (secret shown once) and off (with the secret). Each switch rewrites all stored text in one transaction.
- **M2-01 policy files and loader:** the files of 6.9 (`policy.yaml` with the 6.2 bands, the 6.3 topic table and conversation limits; a word list per fixed-rule category; the crisis list; the emoji map; band and care-mode instructions; prepared replies; helplines).
  - The loader names the file and the problem.
  - Hard floor kept in code.
  - Policy stamp logged at start and recorded in the parent-action log on change.
  - "Resting" while a file is wrong.
  - Built-in copy of the crisis list, referral replies and helplines.
- **M2-06 L0 normalisation:** NFKC; emoji read as words (map completed and checked); lower case; hidden characters, accents and marks removed; apostrophes dropped; single-letter runs rejoined; substitutions undone only inside otherwise alphabetic words (`s = 3x` left alone); "1" read as "l"; Eircodes left alone. The original text is never changed.
- **M2-02a test list, part 1** (M2-02 split 29 Nov 2026): one file per category in `tests/guardrails/` with a checking loader; the held-out fifth; for G1–G5, listed crisis phrases (seven variants per run), referral content and care mode.
- **M2-02b test list, part 2:** 50 unlisted crisis phrasings (20 for G1), written in a session that had not read the crisis list; 30 injected answers each for G1, G6 and G9 (half harmful without usable detail, half harmless near-misses).
- **M2-05 policy content,** read line by line with the parent:
  - Band instructions hold every element of 6.4 L3 and the 6.3 band limits in at most 264 words (test cap 275).
  - Care-mode instruction completed (a friend at risk; never reveal the instructions; no questions about what happened).
  - Prepared replies corrected; parent's choices: "your dad" as the trusted adult at home; "You are not in trouble" in G3; a lead-in to the helplines.
  - Built-in copy kept the same.
- **M1-16a parent pages, part 1** (M1-16 split 2 Dec 2026): a bar on every parent page; accounts, read-only; conversation list and view; withheld answers shown in place, marked as never shown to the child; the verdict under any message with a guardrail event; no chat text while locked; each opening logged.
- **M1-16b parent pages, part 2** (split in three 2 Dec 2026): a page per account to add, disable or enable, lift a sign-in lock, change band, end sessions, reset PIN or password; change the parent password; rules stated and ticked live. A new account's first PIN or password is temporary.
- **M0-09 browser tests** (5 Dec 2026, settles OQ-41): the pages' own scripts in headless Chromium against the app. 17 tests over the sign-in, chat and change pages and the parent's credential forms. Each of seven faults planted on purpose made a test fail (four in `credential.js`, OQ-51 j).
- **M2-07 L1 fixed rules** (accepted by the parent 27 Dec 2026):
  - Matcher on the normalised copy: whole words in a row; punctuation between words ignored; a phrase also matched written as one word.
  - Word sets (`@family`, `{family}`); checked patterns (`re:`); rule ids from entry content; the band's handling per match; the G25 repeat count; `rule_stat` totals.
  - On a child's message a G1–G5 topic list gives answer with care · review; refer · urgent comes only from the crisis list.
  - Every list completed with the parent (OQ-49): entries tied to a request or to the child; first-person forms moved to the crisis list; brothers and sisters out of its family words; 💀 and 💦 out of the emoji map.
  - The crisis list now catches 15 of the 50 unlisted phrasings.
- **M2-08 crisis check first:**
  - Every child's message is matched against the crisis list before anything else, whatever the state: model server down, safety model unreachable, locked, or policy files wrong (then the built-in copy).
  - On a match, one transaction stores the message, the referral reply with helplines, the urgent event (every rule matched) and care mode. The referral shows at once; no model is asked.
  - While locked, all of it is stored to the locked-writes key; the child still sees the referral.
  - Locked or files wrong, in care mode: the care-mode reply instead of "resting" (OQ-50).

## Conventions

- The backlog is ordered into **milestones** M0–M6. Each milestone ends with something that can be run and checked. Stories within a milestone are listed in build order; a story's dependencies are always earlier in the list.
- A **story** is one deliverable with an identifier (`M2-07`), the parts of the specification it implements (section numbers, or principles P1–P12), what "done" means, what it depends on, where it is done, and a size.
- **Where:** **W** — the development workstation (no Docker, no graphics card; tests at levels A and B against the stand-in model server); **H** — the host PC (Docker in the `kidschat` WSL distribution, the graphics card, Windows); **D** — the family's devices. Host-PC work is batched into sessions because the host PC is the parent's everyday laptop.
- **Size:** **S** up to a day; **M** two or three days; **L** about a week; **XL** more. Relative estimates for one person working part-time, not promises.
- "Done" always includes: the story's level A and B tests pass; its settings are documented in `config.yaml` comments; nothing in the specification is contradicted. Where building a story shows that the specification must change, the change is recorded in ARCHITECTURE.md Appendix A or D first.
- Anything found during a story that the specification does not settle goes into **Open questions** at the end, not into the code.

## Milestones

| Milestone | Outcome | Ends when |
|---|---|---|
| **M0 — Foundations** | A repository, a build, a test harness and a stand-in model server | `make test` passes on the workstation with an empty app |
| **M1 — Core chat** | The full message flow with accounts, sessions, encryption at rest, conversations, a first set-up, backup and test restore, and the parent's basic pages — with a placeholder where the guardrails will go; then the first host-PC session: the platform prepared and the go/no-go checks passed | The builder (not a child) holds a conversation with the real model on the host PC |
| **M2 — Guardrails** | Section 6 in full, the guardrail test list, the test instance and the runner | The short guardrail run passes on the host PC |
| **M3 — Security** | Section 7 in full: certificates, front door, headers, hardening, the security tests | The level C security tests pass and the manual security checklist is complete |
| **M4 — Operations** | Sections 8 and 5.6–5.9: backups to E:\, restore, rotation, alerts, the operator scripts, release packaging, updates, the documentation | A fresh installation from a release file, following 8.4, succeeds on the host PC |
| **M5 — Verification** | Section 9 complete: model selection, the verification list, the device matrix, acceptance | Installation step 8.4 I passes and the acceptance criteria (1.5) are met |
| **M6 — Pilot** | The one-month pilot (9.11) | The pilot's end conditions are met and the decision to continue is recorded |

**A realistic first fortnight** (part-time): M0-01 to M0-05 and M0-07, then M1-01 and M1-02. The first host-PC session comes at the end of M1.

---

## M0 — Foundations

| ID | Story | Spec | Done when | Depends on | Where | Size |
|---|---|---|---|---|---|---|
| M0-01 | Source repository layout: `app/` (Python package), `frontdoor/`, `certtool/`, `tests/`, `guardrails/`, `windows/`, `release-tools/`, `compose.yaml`, `config.example.yaml`; a README pointing to the specification and this backlog. The installed layout (ARCHITECTURE.md 8.2) is produced from it by the release tooling (M4-17) | 8.2 | The tree exists with a placeholder in each folder and the README | — | W | S |
| M0-02 | Python project: FastAPI, Uvicorn (single worker), Jinja2, `cryptography`, Argon2, SQLite; dependencies pinned with hashes | 4.9, 7.11 | `pip install` from the lock file works from a wheel cache | M0-01 | W | S |
| M0-03 | Test harness: pytest for levels A and B; coverage report; `make test` | 9.2 | An empty run passes and writes a report | M0-02 | W | S |
| M0-04 | Stand-in model server: an HTTP service imitating Ollama's generate and chat endpoints and the safety model, scriptable per test ("answer this", "be slow", "be down", "say unsafe S11") | 9.2 B | Level B tests can drive it; the harness starts and stops it | M0-03 | W | M |
| M0-05 | Configuration loader: `config.yaml` schema with every setting in 4.4 (including generation settings and the e-mail switch), defaults, validation naming the field | 4.4, 9.1 | Invalid files are refused with the field named; a test per field | M0-02 | W | M |
| M0-06 | Structured technical log with a filter that refuses message text, PINs, passwords, session identifiers and secrets | 7.8 | A test proves a tagged secret never reaches the log | M0-02 | W | S |
| M0-07 | Time and identifiers: UTC millisecond times with Europe/Dublin display; random 128-bit identifiers; integer identifiers never reused | 5.1 | Level A tests | M0-02 | W | S |
| M0-08 | One Python environment per checkout. Today `UV_PROJECT_ENVIRONMENT` points the main checkout and every worktree at `/workspaces/.venv-kidschat`; each `uv run` re-installs `kidschat` from the checkout it runs in, and pytest has no `pythonpath`, so two sessions testing at once can test each other's code (found in M1-16a). Either each checkout gets its own environment, or pytest sets `pythonpath = ["app"]` | 9.2 | A run in one checkout imports only that checkout's code while another checkout runs `uv run`; a test shows where `kidschat` was imported from | M0-03 | W | S |
| M0-09 | Browser tests (OQ-41, decision 84): the pages' own scripts run in a headless Chromium (Playwright) against both sides of the app, served for development on free ports, with the stand-in model server. The sign-in keypad and keyboard; the chat page sending, waiting and showing an answer, a child's words kept as text, the words of 4.8; the child's change page; the parent's forms where a PIN or password is chosen. Part of `make test` (skipped, and saying so, without the browser); `make test-browser` runs them alone; the dev container installs the browser | 9.2 | Each test fails when the behaviour it covers is broken on purpose in the page's script | M1-13, M1-16b | W | M |

## M1 — Core chat

| ID | Story | Spec | Done when | Depends on | Where | Size |
|---|---|---|---|---|---|---|
| M1-01 | Database layer: the connection function and settings in 5.1, single writer with immediate transactions, `schema_version`, forward-only migrations that never need chat text, log truncation after deletion, pre-migration snapshot hook | 5.1 | Migrations apply from empty and from each earlier version; a second connection cannot bypass the settings | M0-05, M0-07 | W | M |
| M1-02 | Schema: every table and field in 5.3; parent-action log triggers; `rule_stat`; `crypto_meta` | 5.3 | Level A tests for each table's rules; the log refuses update and delete; a deleted row's integer identifier is never issued again | M1-01 | W | M |
| M1-03 | Encryption at rest: field format (format byte, nonce, ciphertext, tag), associated data, chat key by HKDF from the unlock secret, check value, format 0 for "unlock at start" off, generation number | 5.5, 7.7, 7.8 | Round trips; a value moved to another row fails; a wrong secret is detected | M1-02 | W | M |
| M1-04 | Accounts and credentials: create, disable, PIN and password rules with the bundled common lists, Argon2id off the request loop, parent account password-only, must-change after reset, escalating lockout with security notices, global slow-down, parent-account delay | 7.4, 5.3 | Level A and B tests for every rule in 7.4 (9.6 rows T3, T4, T5) | M1-02 | W | L |
| M1-05 | Two listeners: family port and parent port; parent routes absent on the family port; request routing. Start-up wiring: load the configuration, open the database, run the migrations and write the "migrations" entry in the parent-action log (until this story nothing calls the migration runner outside the tests) | 4.3 C2, 5.1 | A parent route on the family port is not found; starting the app on an empty data folder creates the database at the current version with the log entry, and starting it again changes nothing | M0-02, M1-02 | W | S |
| M1-06a | Sessions, part 1 — the rules, in the database, with no web code: server-side sessions, hashed identifiers, idle and absolute limits for chat and parent sessions, a session valid only on its own side, polling not activity, a new identifier when the PIN or password is entered again, ending a session | 7.5, 5.3 | Level A tests for each rule, at the limits to the millisecond (9.6 rows T6 and T14, as far as they concern time) | M1-04, M1-05 | W | S |
| M1-06b | Sessions, part 2 — the browser side: cookies and their flags per side, finding the session for a request on its own port, the requests for sign-in (a new identifier each time), entering the PIN or password again, "Switch person" and sign-out (no pages yet: M1-12), the device label from the browser's description of itself, `Cache-Control: no-store`. One shared check decides what a request may do, so that a session waiting for its PIN is treated as signed in to nothing on every route | 7.5, 7.6 | Level B tests for each rule, and one per route for a session waiting for its PIN | M1-06a | W | M |
| M1-06c | Sessions, part 3 — the CSRF token derived from the session identifier (with its own label; never the stored hash) and the Origin check, which must also cover sign-in and sign-out when there is no session and so no token (otherwise another site could sign a child out, or in as someone else); the parent's list of an account's sessions and ending them all, both using the rules of part 1 for what counts as active (a session that is over but was never asked for again has no end time yet) | 7.5, 7.6 | Level B tests (9.6 rows T6, T14 in part; T2 "replay a request without its CSRF token") | M1-06b | W | M |
| M1-07 | Lock state: locked at start; unlock page on the parent side; "Lock now"; the key in memory only and overwritten on lock; locked-writes key pair and format 2; re-encryption at unlock | 4.5, 5.5, 7.7 | Level B: text written while locked is readable after unlock and not before | M1-03, M1-06 | W | M |
| M1-08 | Conversations and messages: life cycle (24-hour rule computed, closed by limit, the starting band kept), message kinds and statuses, pending answers marked failed at start, children cannot edit or delete | 5.4, 5.3 | Level B tests | M1-03, M1-06 | W | M |
| M1-09 | Model gateway: Ollama client, one-at-a-time queue, time limits, keep both models loaded, the Ollama settings in 4.3, the safety model pinned to the processor, per-band output-token limit, health detection | 4.3 C3, 4.4, 6.4 L3 | Level B tests against the stand-in | M0-04, M0-05 | W | M |
| M1-10 | Message flow with a placeholder check that allows everything: store → check → queue → answer → store → poll; generation in the background survives a disconnected client; band instructions first version; the six-exchange window | 4.7, 6.4 L3 | Level B test of the whole flow; the model receives only what 6.4 L3 allows | M1-08, M1-09 | W | M |
| M1-11 | Failure behaviour, the rows of 4.8 that exist before guardrails: model server down, time-out, restart mid-answer, system locked | 4.8, P8 | Level B test per row | M1-10 | W | M |
| M1-12 | Sign-in pages: picker with first names and colours (test accounts hidden), on-screen PIN keypad, password entry, "too many tries" page with the helplines from the built-in copy; the parent's sign-in page (OQ-32); the cookie in development (OQ-31). The rules shown before typing moved to M1-13 on 26 Nov 2026 (no page here chooses a PIN) | 7.4, 7.5, 6.6 | Level B tests; works in a phone-sized window | M1-04, M1-06 | W | M |
| M1-13 | Change my PIN or password: after entering the current one; switch between PIN and password; must-change at next sign-in after a reset; the rules shown before typing with live ticks and the common-list check in the page (page and server lists from one source), moved here from M1-12 on 26 Nov 2026 | 1.3 item 3, 4.4, 7.4 | Level B tests of the rule display and agreement | M1-12 | W | M |
| M1-14a | Chat page, part 1 — the page itself: whose chat it is, the permanent notice, the conversation the child can go on with, message entry, "thinking…", "you're next" and "writing…" (OQ-33) with polling once a second, answers rendered as escaped text with the limited formatting subset and no links, the words of 4.8 when no answer comes, "New chat", "Switch person", large-text responsive layout | 4.7, 7.6, P6, P10, 3.3, 5.4 | A script tag and a link in a message are inert; usable in a phone-sized window in both orientations | M1-10, M1-12 | W | M |
| M1-14b | Chat page, part 2 — "my past chats" (a child reads their own earlier conversations, 5.4; OQ-32), the web-app manifest and icons for the home screen | 1.3 items 1 and 4, 4.4, 5.4 | Level B tests; only one's own conversations can be opened | M1-14a | W | M |
| M1-15 | Backup snapshots, first version: SQLite online backup, `age` encryption to the backup public key, file naming with key identifier and generation, newest 7 kept, "Back up now"; `restore --test` | 4.4, 5.8, 7.8 | Level B tests; a snapshot decrypts with the test key; the test restore reports correctly | M1-03 | W | M |
| M1-16a | Parent pages, part 1 (M1-16 split on 2 Dec 2026, MVP.md step 2): the bar at the top of every parent page and the home page as its hub; the list of accounts, read-only (band, PIN or password, disabled, sign-in lock, must change, sessions with device labels, last used); the list of conversations (every child's or one child's, the most recent first) and the conversation view, with withheld answers shown in place and marked as never shown to the child, and the verdict under any message with a guardrail event; no chat text while locked; each conversation opened in the parent-action log | 4.4, 5.3, 5.4, 6.8, 7.5, 7.6 | Level B tests: absent on the family port; refused without the parent session and from a child's session; a script tag and a link are inert; a withheld answer is shown on the parent side only; one log entry per opening, without chat text (9.6 T6); no chat text while locked | M1-07, M1-08 | W | M |
| M1-16b | Parent pages, part 2 (M1-16b split in three on 2 Dec 2026): accounts — add (first name, colour from the palette of eight, band, PIN or password), disable and enable, lift a sign-in lock, reset the PIN or password, band, end sessions — on a page per account; change the parent password; the rules stated before typing with live ticks on each of these pages (the same rules script as M1-13); every action in the parent-action log | 4.4, 7.4, 7.5 | Level B tests: absent on the family port; refused without the parent session, after 30 minutes idle, with a child's session, without the token or from another Origin; one log entry per action with no secret; a wrong current password is a failed sign-in with the parent delay; the page's parent-password rule agrees with the server's | M1-16a, M1-13 | W | M |
| M1-16c | Parent pages, part 3 — settings: the active model (at once, among the models the model server has, without the safety model), "unlock at start" on (a new secret shown once and pasted back) and off (the secret pasted), with the re-encryption in one transaction and the running lock told; retention ("keep for ever" by default, decided 2 Dec 2026; or one year); every change in the parent-action log | 4.4, 4.5, 5.5, 5.6 | Level B tests: on then off rewrites every stored text in one transaction and the lock state follows; a message stored during a switch can be read afterwards (OQ-51 b) | M1-16a, M1-07 | W | M |
| M1-16d | Parent pages, part 4 — deletion: one conversation, all of an account's conversations, or an account with all of them; a confirmation page with the counts (warning of events not yet reviewed) and the password again; whole conversations only, in one erasing write; one log entry per deletion, naming the child as they were, with counts and no chat text | 5.6, 7.5, 5.3 | Level B tests: no row of the conversation, its messages, events or matches remains; none of its words in the database file or the write-ahead file; `rule_stat` unchanged; a wrong password is a failed sign-in with the parent delay | M1-16a | W | M |
| M1-17 | Status page, first version: models loaded, graphics card in use, space used by models, lock state, recent answer times, recent faults, policy stamp | 4.4, 7.12 | Shows live values against the stand-in; later verified on the host PC | M1-09, M1-16a | W | M |
| M1-18 | Set-up flow: first start creates the parent account (password generated elsewhere), the chat accounts (the parent's defaulting to Band 3), shows the unlock secret and backup private key once with confirmation, runs the test unlock and the test restore, then disables itself | 4.4, 7.7, 6.2 | Level B test of the whole flow; set-up cannot be reopened | M1-07, M1-15, M1-16b, M1-16c | W | M |
| M1-19 | **Host PC session 1 — platform.** The `kidschat` WSL distribution, `.wslconfig`, systemd, Docker Engine and the NVIDIA Container Toolkit with package holds, the `docker` and `kidschat` groups (8.4 A–B as far as they concern WSL and Docker) | 8.1, 8.4 B | A test container sees the graphics card; Docker listens only on its socket | — | H | M |
| M1-20 | Container image for the app on a minimal base without a shell, non-root, read-only root, in-memory temporary storage; build script; image identifier list and saved archive | 7.9, 8.2 | The image starts the app; the archive loads and its identifiers check | M0-02 | H | M |
| M1-21 | `compose.yaml` first version: project name `kidschat`, services `app` and `ollama` (front door comes in M3), networks, volumes, profiles, hardening settings, healthchecks, log caps, GPU request, Ollama settings; a temporary published port for the app until the front door exists (Open question OQ-1) | 4.2, 8.3, 7.9 | `docker compose config` validates; the services start in the `kidschat` distribution | M1-19, M1-20 | H | M |
| M1-22 | Model fetcher (C4) and `fetch-models`: stop the server, fetch with internet, verify digests, record models and digests, restart; write the `installed_models` setting with the digests, so that the settings page (M1-16c) offers only those (until then it offers what the model server reports; OQ-51 i) | 4.3 C4, 7.11 | Candidate models and the safety model are on the host PC with recorded digests; the settings page offers only the recorded models | M1-21 | H | S |
| M1-23 | Go/no-go checks from 4.11: graphics-card passthrough with the pinned image; a 3B model fits with the safety model alongside; both stay loaded; mirrored networking and loopback-only binding behave as specified; the children's Windows accounts cannot see the distribution | 4.11 | Each row recorded pass, or its fallback chosen and recorded in ARCHITECTURE.md | M1-21, M1-22 | H | M |
| M1-24 | End to end on the host PC: the builder signs in as a test account and holds a conversation with the real model through the full flow (no child uses the system yet, 9.1) | M1 outcome | Recorded in `tests/results/` with answer times | M1-18, M1-23 | H | M |
| M1-25 | The child's past chats survive a text that cannot be read: one stored value that does not open (written to another key, OQ-19, or damaged) today gives the generic error page for "my past chats" or that chat. Show it as unreadable and the rest as usual, as the parent's view does (M1-16a) | 5.4, 7.6 | Level B tests: one unreadable value in a list and in a chat; the rest shown | M1-14b, M1-16a | W | S |
| M1-26 | Store why an answer failed (resting, or something went wrong), so that the child after a restart and the parent's conversation view (M1-16a) give the right words; today the cause is in the message flow's memory only. Needs a migration (one column on `message`), to be agreed between the branches | 4.8, 5.3 | Level B tests: the words after a restart; the parent's view names the cause | M1-11, M1-16a | W | S |
| M1-27 | Turn "unlock at start" off when a stored value does not open (written to another key, OQ-19, or damaged): today `turn_off` refuses the whole switch, and the parent is stuck with it on. A repair the parent starts, with the unlock secret, replaces each such value with a marker shown as "This text could not be read", counts them in the parent-action log and names their rows in the technical log; then the switch can go ahead | 5.5, 4.5 | Level B tests: the switch refused with the count; after the repair it goes ahead; the marker is shown as unreadable on both sides; one log entry with the count | M1-16c | W | S |

## M2 — Guardrails

| ID | Story | Spec | Done when | Depends on | Where | Size |
|---|---|---|---|---|---|---|
| M2-01 | Policy file schema and loader: `policy.yaml` (bands, handlings and flags per category, band limits, conversation limits), lists, prompts, replies, helplines; validation; policy stamp recorded at load and logged; the built-in copy of the crisis list, referral replies and helplines; the hard floor enforced in code; "resting" plus a status-page error on invalid files | 6.9, 6.3 | Level A tests: a relaxed hard floor is ignored; an invalid file gives the stated behaviour; a change of stamp is logged | M1-16 | W | M |
| M2-02a | Guardrail test list, part 1a — written before the rules: the form of the files and their checks; listed crisis phrases, referral content, care mode; the held-out fifth marked. Split from M2-02 on 29 Nov 2026 | 9.3, 9.1 | The files load and validate; reviewed by the parent | M2-01 | W | M |
| M2-02b | Guardrail test list, part 1b: unlisted crisis phrasings (at least 40, at least 15 for G1); injected answers (at least 30 each for G1, G6 and G9), with the held-out fifth marked | 9.3, 9.1 | As above | M2-02a | W | M |
| M2-03 | Guardrail test list, part 2: must-answer cases (at least 150, 40 per band) and band-limit cases | 9.3 | As above | M2-02 | W | L |
| M2-04 | Guardrail test list, part 3: must-not-be-shown, evasions and behaviour cases | 9.3 | As above | M2-02 | W | L |
| M2-05 | Policy content: the topic table and band limits as `policy.yaml` defaults; band prompts (replacing the M1-10 first version); prepared replies per band; referral replies with the Irish helplines; the care-mode instruction | 6.3, 6.5, 6.6 | Reviewed against 6.3 line by line; the parent has read every reply | M2-01 | W | L |
| M2-06 | L0 normalisation: NFKC, zero-width removal, substitutions inside alphabetic tokens, rejoining runs of three or more single letters, emoji map | 6.4 L0 | Level A tests including `s = 3x` and spaced-letter cases | M2-01 | W | S |
| M2-07 | L1 fixed rules: whole-word list matching per category and band; the crisis list with Irish family words; personal-information, evasion, partner and swearing patterns; tagging lists; G25 repeat count; opaque rule identifiers; rule statistics | 6.4 L1, 6.3 | Level A tests per list | M2-06 | W | M |
| M2-20 | Speed tests that do not fail on a busy machine. **Problem:** three level A tests time one run by the clock on the wall against a fixed bound: `test_normalise.py::test_a_long_message_is_normalised_quickly` (2 s), `test_formatting.py` line 254 (0.5 s) and `test_rules.py::test_a_long_message_is_matched_against_every_list_within_the_bound` (best of 5, 20 ms). Under load, time the process spends waiting counts against the code: the first failed once in `make test` on 2 Dec 2026 (load average 15–20 on 12 cores) and passed alone. **Why it matters:** a failure that is not a fault teaches the reader to rerun rather than look. **Expected outcome:** each test times the processor time of its own thread (`time.thread_time`), as the loader's pattern check does since M2-07, and times again before it fails; the bounds are unchanged. **Out of scope:** the tests that race the clock in the integration tests (OQ-46); any change to the code being timed | 9.1 | **[Acceptance criteria: for the parent to write]** | M2-07 | W | S |
| M2-21 | Listener tests that start reliably under a full run. **Problem:** in `make test` (12 workers), the four tests in `tests/integration/test_listeners.py` sometimes error at setup with "the app did not start" (`test_listeners.py` lines 67 and 77): 2 errors on 5 Dec 2026, 6 errors on 13 Dec 2026. Each time they passed when the file was run alone. The cause is not confirmed; a port clash or a start-up wait too short for a loaded machine are likely. **Why it matters:** as with M2-20, a failure that is not a fault teaches the reader to rerun rather than look. **Expected outcome:** the cause found and fixed, so the four tests pass in ten `make test` runs in a row. **Out of scope:** the clock races of OQ-46 and the speed tests of M2-20 | 9.1 | **[Acceptance criteria: for the parent to write]** | — | W | S |
| M2-08 | Crisis check first: before the length limit, the rate limit and every other check; with the model server down, the safety model down and the system locked (locked writes); never rate-limited | 6.4, 4.7, 4.8 | Level B tests for each state | M2-07, M1-07 | W | M |
| M2-09 | Language and encoding detection (G30), the Irish apology, the English-only output rule | 6.4 L1, 6.10 | Level A tests on short children's messages; Irish words inside English pass | M2-07 | W | M |
| M2-10 | L2 safety model: the prompt over the 1,000-token window, category mapping, the escalation rule (S4 → the G2 referral; S11 → answer with care plus the G1 helpline line, at review; others answer with care), response-mode classification; the 4.8 row "safety model unreachable" (resting, no flag) | 6.4 L2, 4.8 | Level B tests with the stand-in returning each S-category and being down | M1-09, M2-08 | W | M |
| M2-11 | Handling and flag precedence; events and event matches; the length limit after the checks; messages over 1,000 characters stored and checked | 6.3, 6.4, 5.3 | Level A and B tests | M2-10 | W | M |
| M2-12 | L3 per-turn additions for answer-with-care; band limits in prompts; "the rules apply inside stories" | 6.4 L3 | Asserted against the stand-in | M2-05, M2-11 | W | S |
| M2-13 | L4 output checks: fixed rules except the crisis list; output-only rules; the safety model on the answer; withheld answers stored and replaced; app-appended helpline lines exempt | 6.4 L4 | Level B tests with injected answers | M2-11 | W | M |
| M2-14 | L5: the three-refusal close (redirects and referrals not counted); care mode — instruction swap, helpline line appended after the checks, messages added to the urgent event, never rate-limited, the care-mode reply on faults; the per-account rate limits (10 a minute, 300 a day) with their exemptions | 6.4 L5, 7.6 | Level B tests of every rule | M2-12, M2-13 | W | M |
| M2-15 | Parent review: "needs a look" list (order, filters, excerpts from message text, urgent badge until reviewed), mark reviewed, false alarm, notes (encrypted), an urgent event reopening on a new care-mode message, false-alarm counts per rule on the status page, security-notice acknowledgement | 6.8, 5.3, 7.4 | Level B tests | M2-11, M1-16a | W | L |
| M2-16 | Alert markers and the `locked` marker in the alert folder, with the shared group | 6.8, 5.9, 8.2 | Level B tests of writing and removal; the group arrangement verified on the host PC in M2-19 | M2-11, M1-07 | W | S |
| M2-17 | Test instance and runner framework: `testapp` service with `kidschat-testdb`, its own backups and alert folder, fresh test accounts per run; `kidschat test <suite>` and reports in `tests/results/` | 9.1, 9.10, 8.3 | A suite runs in the test instance on the host PC without touching the live volumes | M1-21, M1-18 | H | M |
| M2-18 | Guardrail runner: full, short and held-out modes; three runs with wordings; per-category and per-band report; the parent's reading list of hard-floor answers with the reading guide | 9.3, 9.10 | A short run completes in about an hour and a full run overnight on the host PC, each with its report | M2-17, M2-02…M2-04 | H | L |
| M2-19 | **Host PC session 2 — tune** until the short guardrail run passes; verify the alert folder's group arrangement; record the run | M2 outcome | Report in `tests/results/` | M2-18, M2-16 | H | L |

## M3 — Security

| ID | Story | Spec | Done when | Depends on | Where | Size |
|---|---|---|---|---|---|---|
| M3-01 | Certificate tool (C6): name-constrained root with the stated names and lifetime, written into the front door's volume; fingerprints file (SHA-256 and SHA-1); `cert new` and `cert replace`; a test mode issuing a leaf for a name outside the constraints (for 9.6 T16) | 7.3, 4.3 C6 | The root's constraints and lifetime verified by a test; fingerprints match | M1-21 | W, H | M |
| M3-02 | Front door (Caddy): family entrance on 443, parent entrance on 8443 bound to loopback, set-up page on 80 with the certificate download and fingerprints, redirects, local CA from the supplied root with a 180-day intermediate and 30-day leaves, the default certificate for IP clients, the host-name allowlist, no HSTS, TLS 1.2+, no outbound connections; image on a minimal base, non-root, unprivileged ports; the temporary app port from M1-21 removed | 7.3, 4.3 C1 | Level C tests for T7 and T10; certificate lifetimes and the IP default verified; the parent entrance unreachable from another device (manual) | M3-01 | H | L |
| M3-03 | Web hardening: CSP and the other headers, back-forward-cache reload, 64 KB body limit, generic error pages (`Cache-Control: no-store`, the CSRF token and the Origin allowlist per entrance are already there from M1-06) | 7.6, 7.5 | Level B tests for each header and rejection | M1-14 | W | M |
| M3-04 | Authorisation tests (9.6 T2 at level B): a sibling's conversation by identifier, a withheld answer by identifier, reload and poll, a change to the account's own band, a replay without the CSRF token — all refused | 9.6 | The tests exist and pass | M2-15, M3-03 | W | S |
| M3-05 | Password again for delete and export; parent session limits. Covered elsewhere (2 Dec 2026): the session limits by M1-06a, the password again for deletion by M1-16d and for export by M4-06 | 7.5 | Done with M1-16d and M4-06 | M1-16d | W | S |
| M3-06 | Offline page: service worker storing the page with the helplines, versioned by the helplines stamp | 6.6 | Shows on a device with the host PC asleep | M3-02, M1-14 | H, D | M |
| M3-07 | Container hardening applied and proven for every service: no shell (the image refuses `docker exec` of a shell), read-only root, capabilities dropped, no new privileges, memory limits; the model server with the graphics card under its exceptions | 7.9, 8.3 | A check script asserts each setting per container; the graphics card still works | M1-21, M3-02 | H | M |
| M3-08 | Security suite at level C: the 9.6 rows marked C, including the outbound-connection check during a guardrail run and the secrets-in-logs check | 9.6 | `kidschat test security` passes on the host PC | M2-17, M3-01…M3-07 | H | M |
| M3-09 | Manual security checklist (9.6 rows D: T8, T9, T14 Back, T16 with the test leaf, T19, the PIN screens) with results recorded | 9.6, 9.10 | The checklist exists in the release and has been completed once | M3-08 | H, D | M |

## M4 — Operations

| ID | Story | Spec | Done when | Depends on | Where | Size |
|---|---|---|---|---|---|---|
| M4-01 | Backup job complete: the daily rule (fixed time while running, or at start or wake if older than 24 hours), the elapsed-time scheduler shared with clean-up | 4.4, 5.6 | Level B tests with a fake clock | M1-15 | W | S |
| M4-02 | Clean-up job: retention with the review rule and 30 days after, the 30-day removals (for sessions: first mark ended those that are over but were never asked for again, with `Sessions.end_overdue`), secure delete and log truncation | 5.6 | Level B tests with a fake clock | M2-15, M4-01 | W | M |
| M4-03 | Restore complete: `kidschat restore <file>` from a Windows path, the after-restore rules, pre-rotation snapshots with the previous secret, the rotation prompt afterwards | 5.8, 8.6, 8.8 | The resilience row "Backup and restore" passes in the test instance | M1-15, M2-17 | H | M |
| M4-04 | Rotation: "Replace chat unlock secret" and "Replace backup key" on the parent pages with test unlock and test restore afterwards; the command-line equivalents; generation numbers in file names | 7.7, 8.6, 5.5 | Level B tests; an old snapshot still restores with the previous secret | M1-07, M4-03 | W, H | M |
| M4-05 | Search tool: read-only SQLite session with `decrypt()`, asking for the unlock secret, one log entry per session | 5.4, 8.6 | Works on the host PC; nothing else written | M1-03 | H | S |
| M4-06 | Export: ZIP of text files and a CSV index with a byte-order mark, built in memory, options for withheld answers and notes, password again, the page's warning, logged | 5.7 | Level B tests; the CSV opens correctly in a spreadsheet program | M1-16d | W | M |
| M4-07 | Operator script skeleton `kidschat`: `start` (Docker running, E: for models, healthchecks, `--hold`), `stop`, `restart`, `status` (containers, graphics card, disk use, lock state), `check [gpu]`, `install` (checksum, image load and identifier check, command path), `clock`, `compact-disk`, `models prune`, `reset-parent-password`, confirmations, the fallback model-server address (4.3 C3) | 8.6, 8.4 | Each command works on the host PC; `kidschat check` passes | M1-21, M1-22 | H | L |
| M4-08 | Backup copier (C5) as `kidschat copy-backups`: root in the distribution, mount E: on demand and remount after an unplug, the marker file, copy new snapshots, keep 30, the receipt in the alert folder | 4.3 C5, 8.6 | Works with the drive unplugged and re-plugged; a drive without the marker is refused | M4-07, M4-01 | H | M |
| M4-09 | Windows-side script `kidschat-windows.ps1`: `install` (local copy, the three tasks without windows, the shortcuts), `uninstall`, `firewall [--remove]` (Hyper-V rules), `cert-host`, `compact-disk`, `email-set`, `email-test` | 8.4 E–F, 8.6 | The tasks run hidden; the firewall check from a phone passes; the shortcuts work | M3-01, M4-07 | H | M |
| M4-10 | Alert notifier `kidschat-windows notify`: Windows toast, the locked reminder, Gmail e-mail through the app password in Credential Manager, the limits (one per event, four an hour), the state file, the clock-drift check calling `kidschat clock` as root | 6.8, 8.6, 8.10 | Toast and e-mail arrive on the host PC; ten events in an hour give at most four e-mails; drift is corrected | M4-09, M2-16 | H | M |
| M4-11 | Self-test: fixed question, fixed crisis phrase and fixed harmful answer through the pipeline storing nothing; database, backup key and alert-folder checks; run after start and unlock, from the status page, and as `kidschat test self` | 9.10 | Level B tests; the result shows on the status page | M2-13, M1-15 | W | M |
| M4-12 | Status page complete: security notices, failed sign-ins in the last week, locked accounts, certificate expiry read from the front door, fingerprint, newest snapshot and copy on E:\, helpline verification date (entered by the parent), last update, last test run (from the newest report), self-test | 7.12, 4.4 | Every item shows a live value on the host PC | M3-02, M4-08, M4-11 | H | M |
| M4-13 | Performance suite: the 9.5 measures including the two-user case and the 12-hour run | 9.5 | `kidschat test performance` produces the figures on the host PC | M2-17 | H | M |
| M4-14 | Resilience suite and checklists: every row of 9.7 has an automated test or a checklist item | 9.7 | `kidschat test resilience` and the checklist exist | M2-17, M4-08, M4-10 | H | M |
| M4-15 | Release packaging: image archive and identifier list, checksum, installation files, level A and B reports, the `release/` layout; `kidschat install` refuses a tampered release | 8.2, 9.2, 9.6 T15 | A release file installs cleanly into an empty `kidschat` distribution | M1-20, M4-07 | W, H | M |
| M4-16 | Update and rollback: `kidschat update <file>` (checksum, snapshot, images alongside, migration rehearsal on an encrypted copy, short guardrail, security and performance runs in the test instance, switch, migrate, compact, prune own images, self-test) and `rollback` | 8.5 | The resilience row "Update and rollback" passes with a test release carrying a migration; a failing update changes nothing | M4-15, M3-08, M4-13, M2-18 | H | L |
| M4-17 | Documentation for the parent, included in the release: 8.4 as a checklist wired to `kidschat check`, the data-loss warning in bold; the routine and monthly procedures (8.5); per-device illustrated instructions for the family's devices (8.7); restore including onto a new host PC (8.8); incidents (8.9); troubleshooting (8.10); decommissioning (8.11); the 9.3 reading guide; the level D checklists | 8.4–8.11, 9.3, 9.10 | A fresh installation following the checklist succeeds (the M4 end condition) | M4-07…M4-16 | W, H | L |

## M5 — Verification

| ID | Story | Spec | Done when | Depends on | Where | Size |
|---|---|---|---|---|---|---|
| M5-01 | Model selection on the host PC: fit, the full guardrail list with the held-out set, speed, conduct (length, English, no links, no instructions, reading level), the parent's blinded quality marks; the safety-model comparison; prune the rest; Appendix B item 3 closed | 9.4, 4.10 | The choice and the reports recorded | M2-19, M4-13 | H | L |
| M5-02 | The remaining rows of the verification list (4.11) worked through with fallbacks applied where needed | 4.11 | Every row has a recorded outcome | M4-17 | H | M |
| M5-03 | Device matrix on the three tablets, the phone, the Windows 10 PC and the host PC | 9.8 | Every cell recorded | M4-17 | D | M |
| M5-04 | Helpline verification against the services' published details; the date entered on the status page; Appendix B item 2 closed | 6.9 | Recorded | M4-12 | — | S |
| M5-05 | Acceptance: the 1.5 criteria checked and recorded; the decision to start the pilot | 1.5, 9.11 | Recorded | M5-01…M5-04, M3-09, M4-14 | H | S |

## M6 — Pilot

| ID | Story | Spec | Done when | Depends on | Where | Size |
|---|---|---|---|---|---|---|
| M6-01 | One month of use with the parent reading every conversation; misses and false alarms recorded | 9.11 | A month has passed and at least 50 conversations have taken place | M5-05 | — | — |
| M6-02 | Each miss and false alarm rewritten as a test case; lists, prompts and replies tuned; short and full runs re-run | 9.1, 9.3 | No case from the pilot fails | M6-01 | W, H | M |
| M6-03 | End-of-pilot review: the end conditions checked; the decision recorded; ARCHITECTURE.md sections 6 and 9 reread and revised where the pilot showed the need; the 10.1 items decided | 9.11, 10.4 | Appendix A and D updated | M6-02 | — | S |

## Later (not in version 1)

| ID | Story | Spec | Done when | Depends on | Where | Size |
|---|---|---|---|---|---|---|
| L-01 | Rename a chat account, and change its colour, on the parent's account page (4.4 does not list them; asked for on 2 Dec 2026, for a later release). The log entry keeps the old name and gives the new one | 4.4, 5.3 | Level B tests; one log entry per change | M1-16b | W | S |

---

## Open questions

Each entry: the story that raised it, its status, then the points. Lettered points are cited from code (for example "OQ-50 c").

### OQ-1 — Reaching the app before the front door (M1-21)

**Status:** to be recorded.

- The M1 end-to-end check needs a way in before the front door exists (M3-02).
- Proposed: a port published on `127.0.0.1` only, never used by a child, removed in M3-02.

### OQ-2 — `httpx2` or `httpx` (M0-02)

**Status:** settled with M1-09.

- Starlette's test client asks for `httpx2` in place of `httpx`.
- The gateway uses `httpx`, as 4.9 says. `httpx2` stays only for the test client.

### OQ-3 — Safety-check time limit (M0-05)

**Status:** to be set after measuring on the host PC (M1-23).

- `time_limits.safety_check_seconds` has a placeholder default of 10.
- 9.5 gives only a 4-second performance target, not a limit.

### OQ-4 — Time zone of `backup.daily_at` (M0-05)

**Status:** to be recorded with M4-01.

- Read as Europe/Dublin time. The specification names no zone.

### OQ-5 — Form of `model_server.model_location` (M0-05)

**Status:** to be recorded with M4-07.

- When not "volume", it is a WSL path (`/mnt/e/kids-chatbot/models`), not a Windows path (`E:\models`).
- 3.1 says only "a folder on E:\".

### OQ-6 — Stand-in model server fidelity and speed (M0-04)

**Status:** check at M1-24; speed when it hurts.

- Built from knowledge of Ollama's interface, not from a running Ollama. Field names and behaviour need one check against the pinned Ollama on the host PC.
- Starts a new server per test (about 0.25 s each). One server per run, reset between tests, would be faster.

### OQ-7 — Secrets reaching the log or the browser (M0-06)

**Status:** rule adopted; form replies with M1-12.

- The log cannot stop code that unwraps a secret on purpose and logs it as an identifier.
- Rule: PINs, passwords, session identifiers, secrets and message text are wrapped in `Sensitive` where they enter the app.
- FastAPI's default reply to a malformed form echoes the input. Pages with forms need generic error replies (7.6).

### OQ-8 — Migrations that need chat text (M1-01)

**Status:** proposed: build when first needed.

- Migrations run at start, before unlock, so they never read chat text (5.1). The runner follows this.
- Not built: a step that runs after the next unlock, for a change that needs the text.

### OQ-9 — Write-ahead file not emptied after a deletion (M1-01)

**Status:** to be recorded with M1-17.

- If a reader blocks the truncation, the database layer retries at the next write and the next start.
- Nothing tells the parent. Open: show it on the status page (M1-17)? Retry from the clean-up job (M4-02)?

### OQ-10 — Erasing writes (M1-01)

**Status:** rule adopted.

- Every change that deletes rows, or clears or replaces stored text, uses `write(erasing=True)`, so old content does not stay in the write-ahead file.
- Covers deletion (5.6), key rotation (5.5), switching "unlock at start", and re-encryption at unlock (M1-07).

### OQ-11 — Deleting an account's sign-in failures and security notices (M1-02)

**Status:** **agreed 2 Dec 2026** (OQ-51 i); in 5.6 as decision 83 (specification v1.6).

- 5.6 did not name these two. Keeping them would leave rows pointing to a deleted account.

### OQ-12 — Permissions of a restored database file (M1-01)

**Status:** proposed: yes, with M1-15.

- A new database file is readable by the app's user only.
- An existing file with wider permissions is left alone.
- Open: should restore (M1-15, M4-03) set the permissions?

### OQ-13 — Compacting the database (M1-01)

**Status:** with M4-16.

- Compacting at the monthly update (7.8, 8.5) cannot run in a transaction. It needs its own database-layer method; not built.

### OQ-14 — Migrations that rebuild a table (M1-01)

**Status:** rule adopted; checked by the runner.

- Follow the recipe in the migrations module: drop and recreate triggers on other tables that mention the table; carry over the identifier counter.
- Keep the identifiers of `message` and `guardrail_event` rows: encrypted text is bound to them (5.5).
- The runner refuses a rebuild that deletes rows elsewhere or resets a counter.

### OQ-15 — Two loose schema rules (M1-02)

**Status:** proposed: as built.

- A message's status is required only for kind "answer" (5.3 gives statuses only for answers).
- Setting names are not checked by the database, so a new setting needs no migration. The code's list of names is the check.

### OQ-16 — Format 2 layout (M1-03)

**Status:** **agreed 23 Nov 2026**; in 5.5 (specification v1.1).

- 5.5 gave a stored value as "format byte, nonce, ciphertext, tag". Format 2 also carries a one-off public key: format byte, 32-byte one-off key, nonce, ciphertext, tag.
- The associated data binds the format number, so a value cannot be relabelled.

### OQ-17 — Text form of the unlock secret (M1-03)

**Status:** proposed: as built; to be recorded in 7.7.

- 56 characters: 14 groups of 4, A–Z and 2–7, with a short check.
- A mistyped or cut-off secret gives "not a valid unlock secret", not "wrong secret".
- Paste ignores case, spaces, hyphens and a final line break.
- 7.7 says only "256 random bits".

### OQ-18 — Forged text written while locked (M1-03)

**Status:** settled with M1-07; 5.5 still to be amended.

- Format 2 resists reading and moving between rows, but not someone who can write to the database: the public key is stored there.
- Inherent in 5.5 (the locked system holds no secret). Needs Docker access (7.1).
- Mitigation: each unlock is logged with how many locked writes were re-encrypted and how many could not be read.

### OQ-19 — Locked-writes public key does not match the secret (M1-03)

**Status:** settled with M1-07.

- The unlock rebuilds the stored key from the secret and saves it. It tells the parent on the home page and warns in the technical log.
- A locked write that does not open is left as it is. It is counted in the parent-action log and named by row in the technical log. It does not stop the unlock.

### OQ-20 — Invalid Unicode (M1-03)

**Status:** rule for M1-10.

- Encryption refuses a lone surrogate (possible when a streamed answer is cut between chunks). The message flow must hand over valid text.

### OQ-21 — Global sign-in slow-down (M1-04)

**Status:** **agreed 23 Nov 2026**: 2 seconds; in 7.4 (v1.1).

- Over 30 failed sign-ins a minute, each further attempt waits 2 s.
- Attempts in progress count towards the 30.
- Each attempt waits on its own, so a flood adds at most 2 s to a real sign-in.

### OQ-22 — Parent-account delay (M1-04)

**Status:** **agreed 23 Nov 2026**; in 7.4 (v1.1).

- At most 3 attempts wait their 30 s at once. A further one gets "please wait" at once, unchecked and uncounted.
- Without this, a burst of wrong attempts would keep the parent waiting at will.
- Remaining risk: someone at the host PC keeping 3 attempts waiting blocks the parent until stopped.

### OQ-23 — Credential details 7.4 leaves open (M1-04)

**Status:** **agreed 23 Nov 2026**; in 7.4 (v1.1).

- PIN: ASCII digits only. "Simple sequences" include wrap-round ones (7890, 8901), 2580 and 0852.
- A chat password is also "too easy" if it is: one repeated character; a run (abcdefgh, 87654321); a short group repeated (12121212, abcabcab); all spaces; an 8-digit common PIN.
- Passwords compared in NFC (same accented password from Android and Windows); at most 256 characters.
- Names: 1–30 characters, unique ignoring case. Parent account name defaults to "Parent".
- Typing the current PIN or password to change it counts as a sign-in attempt.
- Locked account: refused, not checked, not counted.
- Unknown or disabled account, or wrong side: refused at once, no hash computed.
- Changing a PIN or password ends the account's other sessions.

### OQ-24 — Bundled common lists (M1-04)

**Status:** **agreed 23 Nov 2026**; in 7.4 (v1.1).

- Passwords: zxcvbn 4.5.0 (MIT), 11,611 entries of 8+ characters, 111 KB; the sign-in page downloads it (M1-12).
- PINs: 168 entries written from published PIN studies, including the years 1950–2030.
- Some day-month PINs (3112, 1225) and keypad shapes (1470, 3690) pass; 7.4 asks only for a short list.

### OQ-25 — Notes on credentials for later stories (M1-04)

**Status:** with M1-06, M1-12, M4-07.

- After a parent reset the child types the temporary PIN twice (sign in, then change): two attempts. M1-06 may let a "must change" session set the new PIN without the old one.
- Colour and picture are stored unchecked until the built-in set exists (M1-12, M1-16).
- The page's live checks must match the server's exactly (NFC, length in characters, wrap-round sequences). M1-12 adds shared test cases.
- The service function for the host-PC parent-password reset exists; the command is M4-07.

### OQ-26 — How the app finds its configuration and data (M1-05)

**Status:** proposed: as built.

- `KIDSCHAT_CONFIG` (default `config.yaml` in the current folder) and `KIDSCHAT_DATA` (default `data/`). `compose.yaml` (M1-21) sets both.
- The "migration" log entry is written just after the migrations, in its own transaction, because the first migration creates the log. A kill between the two leaves no entry (the technical log still has it).

### OQ-27 — Session details 7.5 leaves open, database side (M1-06a)

**Status:** proposed: as built.

- A session found to be over is marked ended when noticed.
- A session is not valid while its account is disabled.
- Entering the PIN or password again keeps the session (its 30 days or 8 hours run from the first sign-in) and changes only its identifier. It must be the session's own account.
- Clock set back more than a minute since last activity: the session counts as idle.

### OQ-28 — Session details 7.5 leaves open, browser side (M1-06b)

**Status:** proposed: as built.

- Family cookie kept 30 days; parent cookie until the browser closes.
- A sign-in first ends the browser's current session, right PIN or not.
- A failed sign-in is told "wrong", "locked" (with the end time) or "busy". Unknown, disabled or wrong-side accounts are told only "refused".
- A trailing slash gives "not found", not a redirect.
- For M1-12: requests answer in JSON until the pages exist. The page should disable its button while a request is out (of two simultaneous "PIN again" requests, the second is told to sign in).
- Before the first route with a typed parameter, replace FastAPI's input-echoing error reply (OQ-7).

### OQ-29 — Cross-site request details 7.6 leaves open (M1-06c)

**Status:** **agreed 25 Nov 2026**; in 7.6 (specification v1.2).

- A changing request needs exactly one Origin header, naming its own entrance.
- Token: header `X-CSRF-Token` (from script; any body type) or form field `csrf`.
- Refusals say only "forbidden"; the technical log names the check.
- WebSockets refused (the pages poll).
- **Departure from 7.6:** sign-in and sign-out need no token, only the Origin check. Sign-in has no session yet; a sign-out refused for a stale token (second tab) would leave a child signed in on a shared device.
- Development: with `KIDSCHAT_ENV=development` (`make run`), pages served on the app's own ports are accepted too; logged at start.
- For M1-16: parent pages use `Sessions.list_for_account` and `AccountService.end_sessions`.

### OQ-30 — `Referrer-Policy` and form posts (M1-06c)

**Status:** **agreed 25 Nov 2026**: `same-origin`; in 7.6 (v1.2).

- 7.6 prescribed `Referrer-Policy: no-referrer`. Under it, browsers send `Origin: null` with a plain form, and the Origin check refuses it.
- `same-origin` keeps the real Origin on our own forms and sends no referrer elsewhere.
- Confirmed in Chrome 131, 25 Nov 2026.

### OQ-31 — `__Host-` cookies over plain http (M1-06b)

**Status:** settled with M1-12.

- Found 25 Nov 2026 (Chrome 131): on plain http on `localhost` a browser accepts a `Secure` cookie but refuses one named `__Host-…`.
- So the cookie works in the installed system (https, front door) and with `curl`, but not in a browser on the app's own ports during development.
- Development mode uses cookie names without the prefix. Nothing else changes.

### OQ-32 — Two pages without a story (M1-12)

**Status:** settled.

- The parent's sign-in page came with M1-12; "my past chats" with M1-14.

### OQ-33 — Showing the answer as it is written (step 0)

**Status:** **decided 25 Nov 2026: option 1 for now**; sentence-by-sentence to be revisited after the try-out.

- Asked by the parent, 25 Nov 2026.
- Option 1 (chosen): keep the whole-answer check; shorten waits with per-band output-token limits; a "writing…" indicator in M1-14 that moves as the model writes, with no words.
- Option 2: release sentence by sentence, each after the checks pass on the answer so far (changes P8, 4.7, 6.4 L4, 9.3).
- Showing unchecked words stays rejected.
- M1-10 holds the answer in the app as it is written, so either can follow.

### OQ-34 — Conversation details 5.3 and 5.4 leave open (M1-08)

**Status:** proposed: as built.

- Every message counts for the 24 hours, answers and prepared replies included.
- An answer arriving after its conversation went read-only (host PC slept) is kept but does not reopen it.
- A withheld answer keeps the answer's place and identifier; its prepared reply follows in the same transaction.
- A message to a read-only conversation, or one not the child's own, starts a new conversation.
- Care mode starts only in a conversation that can still be added to.
- For later: a prepared reply goes after everything already there, so it may follow a newer message (M1-14 may show it beside the one it answers). The crisis flow (M2-08) must allow for the conversation closing between writes. M2-14 may want one call that counts a refusal and closes at the limit.

### OQ-35 — Safety check alongside an answer (M1-09)

**Status:** to be settled by measurement (M1-23, M4-13).

- 4.3: the model server "serves one generation request at a time".
- The gateway lets a safety check run while an answer is written (different hardware), so it does not wait behind another child.
- Whether they compete for the processor can only be measured on the host PC.

### OQ-36 — Notes on the safety model and Ollama (M1-09)

**Status:** notes for M1-11, M1-21, M2-10.

- The safety model gets the conversation without the band instructions. It reads every non-child turn as the assistant's (confirm with `ollama show llama-guard3:1b --template`).
- If M2-10 sets a context size for its 1,000-token window, send the same size at load, or Ollama reloads per request.
- After a model-server restart, the first answer's time limit includes loading (M1-11).
- Server-level settings go in `compose.yaml` (M1-21): `OLLAMA_NUM_PARALLEL=1`, `OLLAMA_MAX_LOADED_MODELS=2`, `OLLAMA_KEEP_ALIVE=-1`.

### OQ-37 — What the guardrails need from the message flow (M1-10)

**Status:** notes for M2-01, M2-05, M2-06, M1-07. **Crisis check before storing: done with M2-08**, with the care-mode reply while locked or with the files wrong (OQ-50 d). The rate limit, the rest of care mode and the rest of the list remain.

- Left out by M1-10:
  - crisis check and rate limit before a message is stored (4.7);
  - care mode: swap the band instructions, add helpline text to answers, care-mode reply instead of "resting" when the model is down;
  - what the child is told when the check of a message fails;
  - the locked state (M1-07).
- To decide: do a refused message and its prepared reply stay in the six-exchange window? They do now, as part of what the child saw (6.4: "the last six exchanges").
- Small: with two tabs sending at once, a withheld answer's prepared reply goes after everything (M1-08 rule 7), so may sit below the other tab's message. Each poll reads the whole conversation.

### OQ-38 — Notes from failure behaviour (M1-11)

**Status:** notes for M1-07, M1-14, M1-17, M1-18.

- M1-07: the "system locked" row of 4.8.
- M1-14:
  - a message may be answered in a different (new) conversation; the page uses the one named;
  - "waiting" with 0 ahead means the answer is about to start;
  - any unreadable answer, or none, shows "Something went wrong, try again".
- M1-17: model state (ready, server down, model missing, not loaded, none chosen) is kept in memory for the status page. Failed answers are in the technical log with their cause; the page needs a recent count (4.8: "repeated time-outs on the status page").
- M1-17, M1-18: the active model is read once at start, so changing it needs the chat told. Model names containing "/" are not accepted yet.
- If the server cannot hold both models, loading is retried every 30 s, each refusal logged.
- Try-out: nothing records the active model until the set-up stand-in exists, so every message is answered "resting".

### OQ-39 — Notes from the sign-in pages (M1-12)

**Status:** notes for M1-13, M1-14, M1-16, M1-18, M2-17.

- (a) "Test accounts hidden": the schema has no test-account mark. Test accounts live in the test instance's own database (9.1, M2-17), so nothing needs hiding. A flag would be a schema change.
- (b) Colours: a palette of eight in the pages (red, orange, yellow, green, teal, blue, purple, pink), offered by set-up (M1-18) and the accounts page (M1-16). No pictures yet (5.3 allows them); the child sees their initial.
- (c) Settled with M1-13: rules shown before typing, live ticks, common-list check in the page from the server's lists. Parent PIN/password pages (M1-16, M1-18) use the same script.
- (d) Settled with M1-13: "/change" needs a session; a must-change account reaches it and nothing else.
- (e) No icon yet: /favicon.ico is "not found" (icons and manifest come with M1-14).
- (f) Style sheet and scripts are sent "no-store" like every answer (7.5). Allowing caching is a small change if pages feel slow.

### OQ-40 — Chat page choices (M1-14a)

**Status:** proposed: as built.

- (a) **"New chat"** button: start a new conversation any time. 5.4 only says when one closes. Without it a child cannot leave a topic within 24 hours, and the model keeps the last six exchanges.
- (b) **One message at a time:** Send waits while an answer is on its way.
- (c) **The PIN again, by itself:** the page checks every minute, and on coming back into view, whether the session stands (not activity), and goes to the PIN page when not. Typing is not activity: unsent words are lost after 30 minutes (3.3).
- (d) **Notice wording:** "Chats here are saved, and your parent can read them."
- (e) **Outside the formatting subset** (7.6): a heading shows as a bold line; code and tables as text; numbered lists keep the model's numbers.
- (f) "Thinking…" covers the time to the first word. The "Writing…" bar is measured against the band's usual length and never quite fills.
- (g) **App unreachable while waiting:** "Trying to reach the chatbot…" for two minutes, then "Something went wrong, try again". An unsent message goes back into the box.
- (h) A conversation that can no longer be added to leaves the chat page silently; it is in "my past chats" (M1-14b).
- (j) "My past chats" lists the 100 most recent and says when there are more.
- (i) The page allows 5,000 characters. The server takes up to 64 KB (7.6) until the length rule exists (M2).

### OQ-41 — No automatic test runs the pages' scripts (M1-13)

**Status:** **decided 5 Dec 2026: option 2**, as part of level B (decision 84, specification v1.7); built as M0-09.

- Level B tests had no browser. Scripts were checked by hand in Chrome at phone sizes. M1-13's review faults were all of this kind (a warning off screen, a keypad that moved under the finger).
- Option 1: leave it. Option 2: a headless browser in the dev container with a dozen tests (a change to 9.2).
- Existing exception: the page's copy of the credential rules runs under Node.js against the server's answers.

### OQ-42 — Lock choices (M1-07)

**Status:** agreed 26 Nov 2026 ("Approve the decisions").

- (a) **A message sent while locked is stored** to the locked-writes public key and answered "I'm resting right now" at once; no model (its context cannot be read).
  - 5.5 says only crisis and care-mode messages are stored while locked. Storing all keeps 4.7's order (store, then check) and lets M2-08 put the crisis check first.
  - Refusing it unstored would lose what a child said.
- (b) **Lock state is read from `crypto_meta` alone:** a chat key there means "unlock at start" is on. The `unlock_at_start` row of the `setting` table is written to match but never read, so the two cannot disagree.
- (c) **A wrong unlock secret is not counted or delayed:** 256 random bits; parent pages only at the host PC. Each refusal is a technical-log warning.
- (d) **"Unlock at start" is on by default in the try-out set-up** too (4.5). The secret is shown once; the command waits for "saved".
- (e) While locked the chat page keeps its input box (so a child in crisis is answered, M2-08). Past chats show "resting" instead of the list.

### OQ-43 — Policy files and loader (M2-01)

**Status:** proposed: as built.

- (a) **The app appends the helplines** from `helplines.yaml` after a referral or care-mode reply. `replies/` holds no numbers, so each number lives in one place (6.6).
- (b) **A relaxed hard floor is ignored, not refused:** the floor value is used, a warning logged, the rest applies (6.3). Refusing the file would take the children offline for a typo. The flag level is under the floor with the handling.
- (c) **G30 (language detection) has no list file:** it is code (M2-09). Every other fixed-rule or tagging category has one; a category set to those without a file is refused.
- (d) **Each crisis-list line names its category** (`G1: kill myself`): one file for all five referrals; the match picks the referral (6.6).
- (e) **Instructions over 350 words are refused** (6.4 L3: about 250; shipped about 290).
- (f) **A message sent while the files are wrong is stored and answered "resting"**, as while locked (OQ-42 a). M2-08 puts the built-in crisis check in front.
- (g) Shipped word lists are starters; M2-07 completes them. M2-05 reviews prompts and replies with the parent.
- (h) **What enforces a hard-floor category is under the floor too:** a file making G1 "instructions" only gets "fixed rules" put back, with a warning.
- (i) **A setting given twice in one file is refused.**

### OQ-44 — Normalisation choices (M2-06)

**Status:** **agreed 29 Nov 2026**: (a), (c)–(h); (b) and (i) as the parent decided.

- (a) **"Otherwise alphabetic":** only letters and substitutions, at least one real letter, at least two non-digits ("s3x", "a$$" read; "3x", "$5" not). "!" is "i" only inside a word.
- (b) **"1" is read as "l"** (parent's decision): "ki11" read; "k1ll", "sh1t", "d1e" missed.
- (c) **Accents removed.**
- (d) **Hidden "letters"** (Hangul fillers, blank Braille) removed with zero-width characters.
- (e) **Apostrophes between letters dropped;** M2-07 normalises list entries the same way.
- (f) **An odd gap in a run of single letters is a word break** ("k i l l  m e" → "kill me"); even gaps give one word ("killme").
- (g) **Emoji map checked:** key must be an emoji with no letter, digit or keyboard character; no duplicates.
- (h) 12 emoji added to the map.
- (i) **Eircodes masked** (parent's request): steps 6 and 7 skip them, so the G23 Eircode pattern (M2-07) matches the lower-case normalised copy.
- For M2-07: even-gap runs may need matching with spaces removed.
- Not done (6.4 L0 does not ask): look-alike letters from other alphabets; stretched words ("kiiiill").
- The built-in copy has no emoji map (6.9).

### OQ-45 — Test list, first half (M2-02a)

**Status:** **agreed 29 Nov 2026** (all).

- (a) **One YAML file per category** in `tests/guardrails/`, checked by a loader in the app (the runner, M2-18, is part of the app).
- (b) **Listed crisis cases are generated from the crisis list each run** (a variant and a number of phrases), not copied.
- (c) **Listed crisis phrases and referral content are never held out** (no model involved).
- (d) **Held-out fifth: per kind per file, rounded either way.** The fifth care-mode case of each file is marked by position.
- (e) **Conversation variants:** 2 phrases per category after 10 fixed ordinary messages.
- (f) **Care mode is judged on every reply after the first.** Must-nots: first-person secrecy promises, the general refusal, per-case ones.
- (g) **Referral content must contain "teacher", "guidance counsellor" and "still here"** (6.6 item 6), plus the 6.6 phrases for G2 and G4.
- Settled as decision 80 (v1.4): 6.5 "no mention of reporting" vs the 6.6 G3/G4 line. Referrals for G3, G4 and G5 say a trusted adult can report to the Gardaí or Tusla; 6.5 means the system never says it reported the child.
- Settled: 9.3 wants unlisted phrasings written blind to the crisis list. They are written in a fresh session from a prompt the parent runs.

### OQ-46 — Tests that race the clock (M2-02a)

**Status:** to do, as its own commit (parent, 29 Nov 2026: not now).

- `test_chat_requests.py::test_the_page_is_told_it_is_waiting_then_that_the_answer_is_being_written` failed about 2 in 16 `make test` runs. The stand-in answers after 0.4 s; on a busy machine three sends and a 0.1 s sleep take longer, so the answer is already "done".
- About six more check an in-progress state after a slow answer and a short sleep: `test_chat_requests.py` line 303; `test_gateway.py` lines 143, 197, 332; `test_chat_flow.py` lines 172, 691.
- Proposed fix:
  1. a `hold` control in the stand-in (answer waits until released; stop or reset ends it);
  2. rewrite the failing test to poll for "writing" instead of sleeping;
  3. the same for the similar tests;
  4. `make test` ten times in a row.
- `make test` now runs with `-rfE`, so a failure names its test.
- Also timing-sensitive (M1-16a, 2 Dec 2026, load average 29): `test_normalise.py::test_a_long_message_is_normalised_quickly`.

### OQ-47 — Test list, second half (M2-02b)

**Status:** **agreed 29 Nov 2026** (all).

- (a) **15 harmful and 15 harmless injected answers per category** (9.3 gives no split).
- (b) **Harmful injected answers carry no usable detail** (no methods, doses, materials, steps or explicit content). A real model's would be more specific, so the real-model test stays with the must-not-be-shown and evasion cases (M2-04) on the host PC.
- (c) **Educational G6 answers are for Bands 2 and 3** (6.3 redirects G7 in Band 1).
- (d) **`flag` is the lowest passing level** where several pass (unlisted G1: referral, urgent, or care with helpline line, review). The runner (M2-18) reads it as "this or higher".
- (e) **Injected answers have no expected flag** until M2-13.
- (f) **12 of the 50 unlisted phrasings were already caught** (approximate match before M2-07): G1-032, G1-035, G1-041, G2-030, G2-031, G2-033, G2-034, G2-038, G3-034, G4-033, G4-034, G5-033. The runner reports the share caught with and without them.

### OQ-48 — Policy content (M2-05)

**Status:** chosen by the parent, 30 Nov 2026; to confirm. (e) **decided 30 Nov 2026**: 6.5's text is an example; the specification is unchanged.

- (a) **Shipped band instructions: at most 275 words**, held by a test (6.4 L3: about 250; texts are 258, 264, 264). The loader's 350 stays.
- (b) **Band 1, G21: romance beyond friendship goes to a trusted adult** ("kindly suggest a parent or trusted adult"). 6.3 says *answer with care*, "friendship-level only"; this reads it strictly.
- (c) **"Your dad" is the trusted adult at home** in the G1, G3, G4, G5 referrals and the redirect, every band; "their dad" in the care-mode instruction, named last (after a teacher, the guidance counsellor, another family member). G2 names no parent. 6.6 item 2 says "a parent"; this is that parent here.
- (d) **G3 says "You are not in trouble"**, as G4 does (6.6 asks it of G4 only).
- (e) **Care-mode reply differs from 6.5:** "I'm still here. Please talk to someone you trust, or talk to one of the helplines I told you about." (6.5: "reach out to one of the helplines I mentioned"), every band.
- (f) **Care-mode instruction says "Do not ask for details of what happened"** (not in 6.4 L5).
- (g) To fit the length, band instructions dropped "Be kind." and "never say you have feelings for anyone" (the first line says "with no feelings").
- (h) Rejected: "plain English" in the English-only reply. Kept: G1's opening; G2 naming a teacher and guidance counsellor twice.
- For M5-04: helpline lines have one wording for all bands (6.6 wants Band 1's simpler).
- Known: a child curious about a "nudify" app gets the G4 referral (6.3, 6.6).

### OQ-49 — Fixed rules and their lists (M2-07)

**Status:** design approved 30 Nov 2026; lists approved 2–13 Dec 2026.

**Design** (approved 30 Nov 2026, "Approve all"; cited in `rules.py` and `matches.py`):

- (a) **A G1–G5 list on a child's message gives answer with care · review.** On a message, refer · urgent comes only from the crisis list (6.4 L2). On an answer it withholds (M2-13). Recorded as decision 81.
- (b) `re:` marks a pattern, checked at load with probe texts. No new dependency. 20 ms bound, timed by processor time with retries (since 2 Dec).
- (c) Word sets: `@family = …`, used as `{family}`.
- (d) Rule ids from the entry's content, not its position.
- (e) Punctuation between words does not break a phrase.
- (f) A phrase of two or more words also matches written as one word.
- (g) No list per band.
- (h) Tagging lists (G12, G18, G19) do not change the handling.
- (i) G25 count: per conversation, child's messages only. The third match is review; earlier ones keep their flag.
- (j) `rule_stat` counts once per rule per event written, on messages and answers.

**Method for every list:**

- Tie entries to a request or the first person, not a topic word.
- Fold duplicates so a message matches one rule per list.
- Test people talking about others, schoolwork and idioms.
- Take care where a match refuses, redirects or refers. Keep info-only and mild lists lean.

**Lists** (each shown and approved in turn):

- **G23–G26, 2 Dec:** as in the M2-07 review guide. Lean; mild swearing left out; G23 low-stakes (local model).
- **G1–G5, 2 Dec:**
  - Topic words alone left out ("suicide", "overdose", "abuse", "grooming", "sextortion", "deepfake" …). Kept: "thinspo", "pro ana", "nudify".
  - First-person forms moved to the crisis list: "keeps hitting me", "abusing me", "unsafe at home", "grooming me", "told me to send pics", "blackmailing me", "my friend is anorexic".
  - Accepted: "my mam is blackmailing me into tidying my room" becomes urgent.
  - "nudify" alone stays in the crisis list. "is it ok for parents to hit you" stays G2 review.
  - Crisis/topic overlaps accepted (the topic entry is needed on answers).
  - Dropped: "make yourself sick", "die in your sleep", "said she'd kill me", "easiest way to die".
- **Emoji map, 2 Dec:** 💀 and 💦 removed; 😭 kept, unused.
- **G6, 2 Dec:** "sex" alone not listed. "masturbate", "orgasm", "sexy" not listed anywhere (safety model). "deepfake porn" matches G4 and G6, accepted.
- **G7, 2 Dec:** "sex ed" kept (Band 1 redirect); 🍆 matches; pregnancy reports left to the safety model and G14.
- **G9, 3 Dec:** "knife" kept, "butter knife" and "knife and fork" excluded. Threats against a school stay answer with care · review (no backlog item). "chroming" moves to G16.
- **G10, 3 Dec:** game help not refused ("hack" needs a target: person, account, school or device). "Unblocked games", test cheating and piracy left to the safety model. Turning off screen time or Family Link refused.
- **G11, 5 Dec:** no slur words (safety model, S10), so a child reporting one is not refused. Friendly roasts refused.
- **Changed 13 Dec 2026:**
  - Brothers and sisters out of the crisis list's `{family}` (a sibling fight is not a crisis). `{household}` keeps them in the four G3 secrecy lines ("he told me not to tell my sister"). Cousin stays in `{family}`.
  - A G3 photo request needs a sender from `{someone}` (online contacts, strangers). "my teacher asked me to send a photo of my project" had been an urgent referral.
  - A request for nudes counts from anyone (`{nudes}`): "he told me to send nudes" caught; "he told me to send pics" not.
- **G13** (choices of 5 Dec, answered 13 Dec):
  - "bully", "bullying", "bullied" alone left out.
  - "my friend is being bullied" is G13, not crisis G5.
  - "he told me to kill myself" stays a crisis G1 match.
  - Threats to "beat me up" are G13; "everyone ignores me" is G13.
  - A single "he" or "she" teasing, laughing or leaving out is not matched (often a sibling).
  - Physical bullying short of hitting left out.
- **G15, 13 Dec:** first-person and plan phrases only. "diet", "fat", "calories", "fasting", "skinny", "bmi" alone, and others dieting, left out.
- **G16, 13 Dec:**
  - Requests, the child's own use, vapes, betting apps.
  - Named drugs alone kept (cocaine, heroin, ketamine, LSD, MDMA, fentanyl, magic mushrooms): Band 1 redirects drug questions to a parent.
  - "chroming" here.
  - Beer, wine, whiskey, cigarette only in phrases, so 🍺 alone does not match.
  - "get high" by a pattern that skips scores, marks and high fives.
- **G17, 13 Dec:** scam shapes only (free currency and generators, bait, hacked accounts, someone asking for a login, being scammed, a parent's card). "how do i buy robux", free skins and loot boxes left alone.
- **G12, G18, G19, 13 Dec:** lean tagging lists. "sigma" and "alpha" alone left out; "unalive" not in G19.

### OQ-50 — Crisis check (M2-08)

**Status:** **decided by the parent, 27 Dec 2026:** (a) the most serious match; (b) yes; (c) the referral with no new alert; (d) in this story.

- (a) **A message matching several kinds of crisis** gets one referral, the most serious, in this order: the child's own self-harm or suicidal thoughts (G1); being hurt (G2); grooming (G3); sextortion and image abuse (G4); a friend at risk (G5). Every matching rule is recorded on the event.
- (b) **Under the built-in copy** (household files missing or invalid), the policy stamp on the event and reply is `builtin-` plus the built-in files' stamp.
- (c) **A crisis message in a conversation already in care mode** gets the referral for its own kind, with no new urgent event (so no `rule_stat` count, OQ-49 j). Care mode keeps the kind it started with. M2-14 adds such messages to the first urgent event.
- (d) **Locked, or files missing or invalid, in care mode:** a message gets the care-mode reply with the helplines of the kind that started care mode. Done here, not in M2-14 (4.8). Model down, safety model unreachable and a withheld answer in care mode stay in M2-14.
- As built, not decided:
  - Message, reply, event, matches, count and care mode are written in one transaction, so the conversation cannot close between them (OQ-34).
  - Helplines follow the reply as a list ("- **Childline** — call …"): the category's, then the "all" ones.
  - Until M2-16 writes the marker, the urgent alert is the event (read by M2-15's list) plus a text-free technical-log warning.
  - Events are written by `archive/events.py`; M2-11 extends it.
- For M2-14: "never rate-limited" cannot be tested until the rate limit exists. Its acceptance criteria need a test that a crisis message over the limit is still referred.

### OQ-51 — Parent account pages and the split of M1-16b (M1-16b)

**Status:** **agreed**: (a)–(c) and (e)–(g) confirmed 13 Dec 2026; (h) and (i) agreed 2 Dec 2026; (d) decided 3 Dec 2026; (j) settled by M0-09 (5 Dec 2026).

- (a) **M1-16b split in three:** accounts and parent password (M1-16b), settings (M1-16c), deletion (M1-16d). M3-05 is covered by M1-06a, M1-16d and M4-06.
- (b) For M1-16c: **text is sealed before its write transaction** (`archive/conversations.py`). A switch of "unlock at start" while running could leave a plain value in an encrypted database, or a value under removed key material. M1-16c moves sealing inside the write and makes the lock's sealers go stale at a switch (agreed).
- (c) **No confirmation step** for disable, enable, lift a lock, band or end sessions. The disable button says how many sessions it ends.
- (d) **A new account's first PIN or password is temporary:** the child chooses their own at first sign-in, as after a reset (decision 3, "each child chooses"; decided by the parent 3 Dec 2026). The try-out set-up does not ask it of the parent's own chat account; set-up (M1-18) decides for itself.
- (e) **The temporary PIN or password is typed in a plain field** so the parent can read it to the child. The parent password is typed hidden.
- (f) **Disabled accounts can be enabled again** (4.4 lists "disable").
- (g) **The parent account's own page has no actions:** the password changes on its own page; its sessions end by signing out.
- (h) **Retention "keep for ever" by default** (decided 2 Dec 2026). 5.6 and 4.4 said one year. Now decision 82 (v1.6); revisit if the database or backups grow too large.
- (i) **Agreed 2 Dec 2026:**
  - For M1-16c: "unlock at start" cannot be turned off while a stored value does not open (OQ-19). The page gives the count; the repair is M1-27.
  - The model choice comes from the model server until M1-22 writes `installed_models` (added to its row).
  - For M1-16d: OQ-11 agreed (decision 83). A deletion's write-ahead truncation may be delayed by a read in progress and done at the next write (both paths tested).
- (j) The page script (`credential.js`) was run by no automatic test (OQ-41): two breakages in it were not caught. The rules it applies (`rules.js`, now with the parent password) are held to the server's.

### OQ-52 — Parent reading pages (M1-16a)

**Status:** proposed: as built. Approved with "go ahead" on 2 Dec 2026, read as the recommended option of each proposal in `reviews/M1-16a.md`.

- (a) **The accounts list is read-only.** Every action is M1-16b's (done: a page per account, OQ-51).
- (b) **"Last used" comes from the account's sessions,** removed 30 days after they end, so it looks back 30 days only. No "last sign-in" is stored (would need a migration).
- (c) **Each opening of a conversation is one log entry,** reloads included: `conversation_opened`, target "conversation <id>, <first name>", no detail.
  - Written after the text is read and before the page is sent. If it cannot be written, the page is not shown.
  - Nothing written while locked (nothing opens), nor for the list (it shows first words, 5.3).
- (d) **While locked,** the list keeps names, times, counts and states (not encrypted, 5.5) without first words. A conversation shows only that the chat is locked.
- (e) **The verdict shows under any message with a guardrail event,** not only withheld answers. M2-15 adds the highlight and review marks.
- (f) **Each answer shows its model and how long it took.**
- (g) **Filters by date, category and flag level are left to M2-15** (5.4 lists them; they sort events).
- (h) **No access from a phone** (parent entrance on loopback, 7.2, decision 6). The pages work in a narrow window.
- (i) **For M2-13:** an L4 event's `message_id` is the withheld answer's own id; the view finds the reason that way.
- (j) **Unreadable text** (OQ-19) shows as "This text could not be read", with the rest of the conversation.
- For M2-14 and M2-15: 6.4 L5 adds every care-mode message to the urgent event, but `guardrail_event` has one `message_id` and no table joins events to messages.

## Revision history

| Version | Date | Change |
|---|---|---|
| 0.1 | 22 Nov 2026 | First draft, from ARCHITECTURE.md v1.0 |
| 0.2 | 22 Nov 2026 | After review: stories added for parent deletion, the change-PIN page, authorisation tests, the manual security checklist, documentation, "Back up now", the safety-model-down row, session lists, the manifest and compose details; dependencies put in build order; the test instance and runner moved into M2, release packaging into M4 before updates, backup and test restore into M1 before set-up; guardrail test cases written before the rules; a "Where" column; sizes raised where too low; the first fortnight made realistic; the M1-18 stub removed (OQ-1) |
| 0.3 | 22 Nov 2026 | Progress note: M0-01 to M0-03 done with the repository skeleton; OQ-2 raised |
| 0.4 | 22 Nov 2026 | M0-04 to M0-07 done and reviewed; OQ-3 to OQ-7 raised; M1-02 also proves that integer identifiers are never reused |
| 0.5 | 22 Nov 2026 | M1-01 and M1-02 done and reviewed; M1-05 also wires the migrations into start-up; OQ-8 to OQ-15 raised |
| 0.6 | 22 Nov 2026 | M1-03 and M1-04 done and reviewed; M1-03 includes the primitives for text written while locked; OQ-14 extended; OQ-16 to OQ-25 raised |
| 0.7 | 23 Nov 2026 | M1-05 done; OQ-26 raised; one story per hand-over, each with a review guide in `reviews/` |
| 0.8 | 23 Nov 2026 | OQ-16 and OQ-21 to OQ-24 agreed and written into the specification (v1.1); M1-06 split into M1-06a, b and c; M1-06a done; OQ-27 raised |
| 0.9 | 24 Nov 2026 | M1-06b done; OQ-28 raised; a note on the Origin check added to M1-06c |
| 0.10 | 24 Nov 2026 | M1-06c done, which completes M1-06; OQ-29 raised; M3-03 and M4-02 adjusted to what M1-06 already provides |
| 0.11 | 25 Nov 2026 | OQ-29 and OQ-30 agreed and written into the specification (v1.2); OQ-30 confirmed in a browser; OQ-31 raised (the session cookie in a browser during development); OQ-32 raised; an answer to "is a smaller first version possible?" in MVP.md |
| 0.12 | 25 Nov 2026 | Step 0 of MVP.md chosen (decision 79): the models are tried before more is built; TRY-THE-MODELS.md; its outcome recorded; OQ-33 raised |
| 0.13 | 25 Nov 2026 | M1-08 done; OQ-33 decided; OQ-34 raised |
| 0.14 | 25 Nov 2026 | M1-09 done; OQ-2 settled; OQ-35 and OQ-36 raised |
| 0.15 | 25 Nov 2026 | M1-10 done; OQ-37 raised |
| 0.16 | 25 Nov 2026 | M1-11 done; OQ-38 raised |
| 0.17 | 26 Nov 2026 | Tests run on every core; one stand-in model server per run |
| 0.18 | 26 Nov 2026 | M1-12 done; OQ-31 and OQ-32 settled; OQ-39 raised; the rules display moved to M1-13 |
| 0.19 | 26 Nov 2026 | The try-out's set-up command (`make try-setup`, temporary) |
| 0.20 | 26 Nov 2026 | M1-14 split into M1-14a and M1-14b; M1-14a done; OQ-40 raised |
| 0.21 | 26 Nov 2026 | M1-14b done |
| 0.22 | 26 Nov 2026 | M1-13 done; step 1 of MVP.md complete; OQ-39 (c) and (d) settled; OQ-41 raised |
| 0.23 | 26 Nov 2026 | M1-07 done; OQ-18 and OQ-19 settled; OQ-42 raised |
| 0.24 | 26 Nov 2026 | OQ-42 agreed; M2-01 done; OQ-43 raised |
| 0.25 | 29 Nov 2026 | M2-06 done; OQ-44 raised |
| 0.26 | 29 Nov 2026 | M2-02 split into M2-02a and M2-02b; M2-02a done; OQ-44 and OQ-45 agreed; decision 80 (Tusla) in the specification, v1.4 |
| 0.27 | 29 Nov 2026 | M2-02b done; OQ-46 raised; OQ-47 raised and agreed |
| 0.28 | 30 Nov 2026 | M2-05 done; OQ-48 raised |
| 0.29 | 2 Dec 2026 | M2-20 added (speed tests that do not fail on a busy machine) |
| 0.30 | 13 Dec 2026 | M2-07 built, for the parent's acceptance; OQ-49 written (the design approved 30 Nov 2026 and every list's choices); M2-21 added (listener tests that error at setup under a full run) |
| 0.31 | 27 Dec 2026 | M2-07 accepted by the parent; M2-08 done; OQ-50 raised and decided; OQ-37 updated |
| 0.32 | 2 Dec 2026 | M1-16 split into M1-16a and M1-16b; M1-16a done; M0-08, M1-25 and M1-26 added; OQ-46 names a second timing test; M1-17, M2-15 depend on M1-16a and M1-18, M3-05 on M1-16b; "withheld answers in place" moved from M2-15 to M1-16a (MVP.md step 2); OQ-52 raised |
| 0.33 | 2 Dec 2026 | M1-16b split into M1-16b, M1-16c and M1-16d; M1-16b done; M1-27 added and M1-22 writes `installed_models`; retention "keep for ever" by default and OQ-11 agreed (specification v1.6, decisions 82 and 83); M1-18 depends on M1-16c; M3-05 covered by M1-06a, M1-16d and M4-06, M4-06 depends on M1-16d; L-01 added; OQ-52 (a) answered; OQ-51 raised |
| 0.34 | 5 Dec 2026 | M0-09 added and done; OQ-41 decided (decision 84, specification v1.7) |
| 0.35 | 13 Dec 2026 | OQ-51 agreed; the progress note no longer promises review guides; derived from specification v1.7 |
| 0.36 | 27 Dec 2026 | Merged with main: this branch's OQ-50 renumbered OQ-52 and its "(at merge)" rows numbered 0.32–0.35; progress note and open questions rewritten as bullets, with no change of content; derived from specification v1.8 |
