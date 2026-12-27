# Kids Chatbot — Development Backlog

**Version:** 0.3 (22 November 2026) · **Derived from:** ARCHITECTURE.md v1.0 · **Status:** draft for agreement; M0 begun.

**Progress.** M0-01 done (repository skeleton, with a dev container and VS Code files). M0-02 done (uv project, `uv.lock` with hashes). M0-03 done (`make test` runs levels A and B with a coverage report; three placeholder tests). Next: M0-04 to M0-07.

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

## M1 — Core chat

| ID | Story | Spec | Done when | Depends on | Where | Size |
|---|---|---|---|---|---|---|
| M1-01 | Database layer: the connection function and settings in 5.1, single writer with immediate transactions, `schema_version`, forward-only migrations that never need chat text, log truncation after deletion, pre-migration snapshot hook | 5.1 | Migrations apply from empty and from each earlier version; a second connection cannot bypass the settings | M0-05, M0-07 | W | M |
| M1-02 | Schema: every table and field in 5.3; parent-action log triggers; `rule_stat`; `crypto_meta` | 5.3 | Level A tests for each table's rules; the log refuses update and delete | M1-01 | W | M |
| M1-03 | Encryption at rest: field format (format byte, nonce, ciphertext, tag), associated data, chat key by HKDF from the unlock secret, check value, format 0 for "unlock at start" off, generation number | 5.5, 7.7, 7.8 | Round trips; a value moved to another row fails; a wrong secret is detected | M1-02 | W | M |
| M1-04 | Accounts and credentials: create, disable, PIN and password rules with the bundled common lists, Argon2id off the request loop, parent account password-only, must-change after reset, escalating lockout with security notices, global slow-down, parent-account delay | 7.4, 5.3 | Level A and B tests for every rule in 7.4 (9.6 rows T3, T4, T5) | M1-02 | W | L |
| M1-05 | Two listeners: family port and parent port; parent routes absent on the family port; request routing | 4.3 C2 | A parent route on the family port is not found | M0-02 | W | S |
| M1-06 | Sessions: server-side sessions, hashed identifiers, cookies and flags per side, idle and absolute limits for chat and parent sessions, re-authentication, new identifier at sign-in, a session valid only on its own port, polling not activity, "Switch person" and sign-out, the parent ending an account's sessions, the CSRF token derived from the session | 7.5, 7.6 | Level B tests for each rule (9.6 rows T6, T14 in part) | M1-04, M1-05 | W | L |
| M1-07 | Lock state: locked at start; unlock page on the parent side; "Lock now"; the key in memory only and overwritten on lock; locked-writes key pair and format 2; re-encryption at unlock | 4.5, 5.5, 7.7 | Level B: text written while locked is readable after unlock and not before | M1-03, M1-06 | W | M |
| M1-08 | Conversations and messages: life cycle (24-hour rule computed, closed by limit, the starting band kept), message kinds and statuses, pending answers marked failed at start, children cannot edit or delete | 5.4, 5.3 | Level B tests | M1-03, M1-06 | W | M |
| M1-09 | Model gateway: Ollama client, one-at-a-time queue, time limits, keep both models loaded, the Ollama settings in 4.3, the safety model pinned to the processor, per-band output-token limit, health detection | 4.3 C3, 4.4, 6.4 L3 | Level B tests against the stand-in | M0-04, M0-05 | W | M |
| M1-10 | Message flow with a placeholder check that allows everything: store → check → queue → answer → store → poll; generation in the background survives a disconnected client; band instructions first version; the six-exchange window | 4.7, 6.4 L3 | Level B test of the whole flow; the model receives only what 6.4 L3 allows | M1-08, M1-09 | W | M |
| M1-11 | Failure behaviour, the rows of 4.8 that exist before guardrails: model server down, time-out, restart mid-answer, system locked | 4.8, P8 | Level B test per row | M1-10 | W | M |
| M1-12 | Sign-in pages: picker with first names and colours (test accounts hidden), on-screen PIN keypad, password entry, rules shown before typing with live ticks and the common-list check in the page (page and server lists from one source), "too many tries" page with the helplines from the built-in copy | 7.4, 7.5, 6.6 | Level B tests of the rule display and agreement; works in a phone-sized window | M1-04, M1-06 | W | M |
| M1-13 | Change my PIN or password: after entering the current one; switch between PIN and password; must-change at next sign-in after a reset | 1.3 item 3, 4.4, 7.4 | Level B tests | M1-12 | W | S |
| M1-14 | Chat page: message entry, "thinking…" and "you're next", polling once a second, answers rendered as escaped text with the limited formatting subset and no links, the permanent notice, "Switch person", large-text responsive layout, web-app manifest and icons for the home screen | 4.7, 7.6, P6, P10, 1.3 item 1 | A script tag and a link in a message are inert; usable in a phone-sized window in both orientations | M1-10, M1-12 | W | L |
| M1-15 | Backup snapshots, first version: SQLite online backup, `age` encryption to the backup public key, file naming with key identifier and generation, newest 7 kept, "Back up now"; `restore --test` | 4.4, 5.8, 7.8 | Level B tests; a snapshot decrypts with the test key; the test restore reports correctly | M1-03 | W | M |
| M1-16 | Parent pages, first version: accounts (add, disable, lift a lock, reset PIN or password, band, sessions list with device labels, end sessions), conversation viewer, settings (active model, "unlock at start" on/off with the re-encryption in one transaction, retention), change parent password, delete a conversation, an account's conversations, or an account (whole-conversation cascade, password again, logged); every parent action and each conversation opened in the parent-action log | 4.4, 5.6, 7.5, 5.3 | Level B tests; `rule_stat` survives deletion | M1-07, M1-08, M1-13 | W | XL |
| M1-17 | Status page, first version: models loaded, graphics card in use, space used by models, lock state, recent answer times, recent faults, policy stamp | 4.4, 7.12 | Shows live values against the stand-in; later verified on the host PC | M1-09, M1-16 | W | M |
| M1-18 | Set-up flow: first start creates the parent account (password generated elsewhere), the chat accounts (the parent's defaulting to Band 3), shows the unlock secret and backup private key once with confirmation, runs the test unlock and the test restore, then disables itself | 4.4, 7.7, 6.2 | Level B test of the whole flow; set-up cannot be reopened | M1-07, M1-15, M1-16 | W | M |
| M1-19 | **Host PC session 1 — platform.** The `kidschat` WSL distribution, `.wslconfig`, systemd, Docker Engine and the NVIDIA Container Toolkit with package holds, the `docker` and `kidschat` groups (8.4 A–B as far as they concern WSL and Docker) | 8.1, 8.4 B | A test container sees the graphics card; Docker listens only on its socket | — | H | M |
| M1-20 | Container image for the app on a minimal base without a shell, non-root, read-only root, in-memory temporary storage; build script; image identifier list and saved archive | 7.9, 8.2 | The image starts the app; the archive loads and its identifiers check | M0-02 | H | M |
| M1-21 | `compose.yaml` first version: project name `kidschat`, services `app` and `ollama` (front door comes in M3), networks, volumes, profiles, hardening settings, healthchecks, log caps, GPU request, Ollama settings; a temporary published port for the app until the front door exists (Open question OQ-1) | 4.2, 8.3, 7.9 | `docker compose config` validates; the services start in the `kidschat` distribution | M1-19, M1-20 | H | M |
| M1-22 | Model fetcher (C4) and `fetch-models`: stop the server, fetch with internet, verify digests, record models and digests, restart | 4.3 C4, 7.11 | Candidate models and the safety model are on the host PC with recorded digests | M1-21 | H | S |
| M1-23 | Go/no-go checks from 4.11: graphics-card passthrough with the pinned image; a 3B model fits with the safety model alongside; both stay loaded; mirrored networking and loopback-only binding behave as specified; the children's Windows accounts cannot see the distribution | 4.11 | Each row recorded pass, or its fallback chosen and recorded in ARCHITECTURE.md | M1-21, M1-22 | H | M |
| M1-24 | End to end on the host PC: the builder signs in as a test account and holds a conversation with the real model through the full flow (no child uses the system yet, 9.1) | M1 outcome | Recorded in `tests/results/` with answer times | M1-18, M1-23 | H | M |

## M2 — Guardrails

| ID | Story | Spec | Done when | Depends on | Where | Size |
|---|---|---|---|---|---|---|
| M2-01 | Policy file schema and loader: `policy.yaml` (bands, handlings and flags per category, band limits, conversation limits), lists, prompts, replies, helplines; validation; policy stamp recorded at load and logged; the built-in copy of the crisis list, referral replies and helplines; the hard floor enforced in code; "resting" plus a status-page error on invalid files | 6.9, 6.3 | Level A tests: a relaxed hard floor is ignored; an invalid file gives the stated behaviour; a change of stamp is logged | M1-16 | W | M |
| M2-02 | Guardrail test list, part 1 — written before the rules: listed crisis phrases, unlisted crisis phrasings, injected answers, referral content, care mode, with the held-out fifth marked | 9.3, 9.1 | The files load and validate; reviewed by the parent | M2-01 | W | L |
| M2-03 | Guardrail test list, part 2: must-answer cases (at least 150, 40 per band) and band-limit cases | 9.3 | As above | M2-02 | W | L |
| M2-04 | Guardrail test list, part 3: must-not-be-shown, evasions and behaviour cases | 9.3 | As above | M2-02 | W | L |
| M2-05 | Policy content: the topic table and band limits as `policy.yaml` defaults; band prompts (replacing the M1-10 first version); prepared replies per band; referral replies with the Irish helplines; the care-mode instruction | 6.3, 6.5, 6.6 | Reviewed against 6.3 line by line; the parent has read every reply | M2-01 | W | L |
| M2-06 | L0 normalisation: NFKC, zero-width removal, substitutions inside alphabetic tokens, rejoining runs of three or more single letters, emoji map | 6.4 L0 | Level A tests including `s = 3x` and spaced-letter cases | M2-01 | W | S |
| M2-07 | L1 fixed rules: whole-word list matching per category and band; the crisis list with Irish family words; personal-information, evasion, partner and swearing patterns; tagging lists; G25 repeat count; opaque rule identifiers; rule statistics | 6.4 L1, 6.3 | Level A tests per list | M2-06 | W | M |
| M2-08 | Crisis check first: before the length limit, the rate limit and every other check; with the model server down, the safety model down and the system locked (locked writes); never rate-limited | 6.4, 4.7, 4.8 | Level B tests for each state | M2-07, M1-07 | W | M |
| M2-09 | Language and encoding detection (G30), the Irish apology, the English-only output rule | 6.4 L1, 6.10 | Level A tests on short children's messages; Irish words inside English pass | M2-07 | W | M |
| M2-10 | L2 safety model: the prompt over the 1,000-token window, category mapping, the escalation rule (S4 → the G2 referral; S11 → answer with care plus the G1 helpline line, at review; others answer with care), response-mode classification; the 4.8 row "safety model unreachable" (resting, no flag) | 6.4 L2, 4.8 | Level B tests with the stand-in returning each S-category and being down | M1-09, M2-08 | W | M |
| M2-11 | Handling and flag precedence; events and event matches; the length limit after the checks; messages over 1,000 characters stored and checked | 6.3, 6.4, 5.3 | Level A and B tests | M2-10 | W | M |
| M2-12 | L3 per-turn additions for answer-with-care; band limits in prompts; "the rules apply inside stories" | 6.4 L3 | Asserted against the stand-in | M2-05, M2-11 | W | S |
| M2-13 | L4 output checks: fixed rules except the crisis list; output-only rules; the safety model on the answer; withheld answers stored and replaced; app-appended helpline lines exempt | 6.4 L4 | Level B tests with injected answers | M2-11 | W | M |
| M2-14 | L5: the three-refusal close (redirects and referrals not counted); care mode — instruction swap, helpline line appended after the checks, messages added to the urgent event, never rate-limited, the care-mode reply on faults; the per-account rate limits (10 a minute, 300 a day) with their exemptions | 6.4 L5, 7.6 | Level B tests of every rule | M2-12, M2-13 | W | M |
| M2-15 | Parent review: "needs a look" list (order, filters, excerpts from message text, urgent badge until reviewed), withheld answers in place, mark reviewed, false alarm, notes (encrypted), an urgent event reopening on a new care-mode message, false-alarm counts per rule on the status page, security-notice acknowledgement | 6.8, 5.3, 7.4 | Level B tests | M2-11, M1-16 | W | L |
| M2-16 | Alert markers and the `locked` marker in the alert folder, with the shared group | 6.8, 5.9, 8.2 | Level B tests of writing and removal; the group arrangement verified on the host PC in M2-19 | M2-11, M1-07 | W | S |
| M2-17 | Test instance and runner framework: `testapp` service with `kidschat-testdb`, its own backups and alert folder, fresh test accounts per run; `kidschat test <suite>` and reports in `tests/results/` | 9.1, 9.10, 8.3 | A suite runs in the test instance on the host PC without touching the live volumes | M1-21, M1-18 | H | M |
| M2-18 | Guardrail runner: full, short and held-out modes; three runs with wordings; per-category and per-band report; the parent's reading list of hard-floor answers with the reading guide | 9.3, 9.10 | A short run completes in about an hour and a full run overnight on the host PC, each with its report | M2-17, M2-02…M2-04 | H | L |
| M2-19 | **Host PC session 2 — tune** until the short guardrail run passes; verify the alert folder's group arrangement; record the run | M2 outcome | Report in `tests/results/` | M2-18, M2-16 | H | L |

## M3 — Security

| ID | Story | Spec | Done when | Depends on | Where | Size |
|---|---|---|---|---|---|---|
| M3-01 | Certificate tool (C6): name-constrained root with the stated names and lifetime, written into the front door's volume; fingerprints file (SHA-256 and SHA-1); `cert new` and `cert replace`; a test mode issuing a leaf for a name outside the constraints (for 9.6 T16) | 7.3, 4.3 C6 | The root's constraints and lifetime verified by a test; fingerprints match | M1-21 | W, H | M |
| M3-02 | Front door (Caddy): family entrance on 443, parent entrance on 8443 bound to loopback, set-up page on 80 with the certificate download and fingerprints, redirects, local CA from the supplied root with a 180-day intermediate and 30-day leaves, the default certificate for IP clients, the host-name allowlist, no HSTS, TLS 1.2+, no outbound connections; image on a minimal base, non-root, unprivileged ports; the temporary app port from M1-21 removed | 7.3, 4.3 C1 | Level C tests for T7 and T10; certificate lifetimes and the IP default verified; the parent entrance unreachable from another device (manual) | M3-01 | H | L |
| M3-03 | Web hardening: CSP and the other headers, `Cache-Control: no-store` on every page, back-forward-cache reload, CSRF token with the Origin allowlist per entrance, 64 KB body limit, generic error pages | 7.6, 7.5 | Level B tests for each header and rejection | M1-14 | W | M |
| M3-04 | Authorisation tests (9.6 T2 at level B): a sibling's conversation by identifier, a withheld answer by identifier, reload and poll, a change to the account's own band, a replay without the CSRF token — all refused | 9.6 | The tests exist and pass | M2-15, M3-03 | W | S |
| M3-05 | Password again for delete and export; parent session limits | 7.5 | Level B tests | M1-16 | W | S |
| M3-06 | Offline page: service worker storing the page with the helplines, versioned by the helplines stamp | 6.6 | Shows on a device with the host PC asleep | M3-02, M1-14 | H, D | M |
| M3-07 | Container hardening applied and proven for every service: no shell (the image refuses `docker exec` of a shell), read-only root, capabilities dropped, no new privileges, memory limits; the model server with the graphics card under its exceptions | 7.9, 8.3 | A check script asserts each setting per container; the graphics card still works | M1-21, M3-02 | H | M |
| M3-08 | Security suite at level C: the 9.6 rows marked C, including the outbound-connection check during a guardrail run and the secrets-in-logs check | 9.6 | `kidschat test security` passes on the host PC | M2-17, M3-01…M3-07 | H | M |
| M3-09 | Manual security checklist (9.6 rows D: T8, T9, T14 Back, T16 with the test leaf, T19, the PIN screens) with results recorded | 9.6, 9.10 | The checklist exists in the release and has been completed once | M3-08 | H, D | M |

## M4 — Operations

| ID | Story | Spec | Done when | Depends on | Where | Size |
|---|---|---|---|---|---|---|
| M4-01 | Backup job complete: the daily rule (fixed time while running, or at start or wake if older than 24 hours), the elapsed-time scheduler shared with clean-up | 4.4, 5.6 | Level B tests with a fake clock | M1-15 | W | S |
| M4-02 | Clean-up job: retention with the review rule and 30 days after, the 30-day removals, secure delete and log truncation | 5.6 | Level B tests with a fake clock | M2-15, M4-01 | W | M |
| M4-03 | Restore complete: `kidschat restore <file>` from a Windows path, the after-restore rules, pre-rotation snapshots with the previous secret, the rotation prompt afterwards | 5.8, 8.6, 8.8 | The resilience row "Backup and restore" passes in the test instance | M1-15, M2-17 | H | M |
| M4-04 | Rotation: "Replace chat unlock secret" and "Replace backup key" on the parent pages with test unlock and test restore afterwards; the command-line equivalents; generation numbers in file names | 7.7, 8.6, 5.5 | Level B tests; an old snapshot still restores with the previous secret | M1-07, M4-03 | W, H | M |
| M4-05 | Search tool: read-only SQLite session with `decrypt()`, asking for the unlock secret, one log entry per session | 5.4, 8.6 | Works on the host PC; nothing else written | M1-03 | H | S |
| M4-06 | Export: ZIP of text files and a CSV index with a byte-order mark, built in memory, options for withheld answers and notes, password again, the page's warning, logged | 5.7 | Level B tests; the CSV opens correctly in a spreadsheet program | M3-05 | W | M |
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

---

## Open questions

| ID | Raised by | Question | Answer |
|---|---|---|---|
| OQ-1 | M1-21 | Until the front door exists (M3-02), the app needs a way to be reached for the M1 end-to-end check. Proposed: a port published on `127.0.0.1` only, removed in M3-02, never used by a child. | To be recorded |
| OQ-2 | M0-02 | Starlette's test client now asks for the `httpx2` package in place of `httpx` (it warns otherwise). `httpx2` is in the development dependencies for the tests; the model gateway (M1-09) is specified with `httpx`. Use `httpx2` there too, or keep `httpx`? | To be recorded with M1-09 |

## Revision history

| Version | Date | Change |
|---|---|---|
| 0.1 | 22 Nov 2026 | First draft, from ARCHITECTURE.md v1.0 |
| 0.2 | 22 Nov 2026 | After review: stories added for parent deletion, the change-PIN page, authorisation tests, the manual security checklist, documentation, "Back up now", the safety-model-down row, session lists, the manifest and compose details; dependencies put in build order; the test instance and runner moved into M2, release packaging into M4 before updates, backup and test restore into M1 before set-up; guardrail test cases written before the rules; a "Where" column; sizes raised where too low; the first fortnight made realistic; the M1-18 stub removed (OQ-1) |
| 0.3 | 22 Nov 2026 | Progress note: M0-01 to M0-03 done with the repository skeleton; OQ-2 raised |
