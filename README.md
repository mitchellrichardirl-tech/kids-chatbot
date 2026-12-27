# Kids Chatbot

A private chat assistant for the children of one household, running a small local language model through Ollama on the family's own PC. Nothing a child types leaves the home; a parent can read every conversation.

- **Specification:** [ARCHITECTURE.md](ARCHITECTURE.md) — what the system is and why. Complete (v1.3); every decision is recorded in its Appendix A.
- **Backlog:** [BACKLOG.md](BACKLOG.md) — the work, in build order.
- `old/` holds an earlier, conversational draft of the specification, kept for its discussion notes.

## Getting started (development)

Development happens in a dev container, opened from WSL.

1. Clone the repository **inside the WSL filesystem** (for example `~/src/kids-chatbot`), not under `/mnt/c`.
2. Use your everyday WSL distribution for development. The separate `kidschat` distribution described in the specification (8.1) is for running the system, and nothing else is installed there.
3. From that folder in WSL: `code .`
4. In VS Code: **Dev Containers: Reopen in Container**. The first build takes a few minutes; it installs Python 3.12 and uv and runs `uv sync`.
5. In the container's terminal: `make test`

Without the dev container, the same works in any shell that has uv: `uv sync && make test`.

## Everyday commands

| Command | What it does |
|---|---|
| `make test` | Level A and B tests with a coverage report (specification 9.2), on every core. One test runs the page's own copy of the PIN and password rules with Node.js, which the dev container has after a rebuild ("Dev Containers: Rebuild Container"); without Node.js that one test is skipped and says so. The browser tests (`tests/browser`) run the pages' own scripts in a headless Chromium, which the dev container installs when it is created; without it they are skipped and say so |
| `make test-browser` | Only the browser tests. To install the browser by hand: `uv run playwright install --only-shell chromium` (and, outside the dev container, `sudo uv run playwright install-deps chromium-headless-shell`) |
| `make test-one-at-a-time` | The same, one test at a time: for a failure that shows only in parallel, or to read the tests' output in order. A single file needs no `make`: `uv run pytest tests/unit/test_config.py` |
| `make lint` | Ruff lint and format check |
| `make format` | Ruff format and autofix |
| `make try-setup` | For the try-out (MVP.md step 1), until the real set-up exists: asks in the terminal for your parent password, your own chat account (name, PIN or password, band, colour) and the model to use, and makes them in the development database in `data/`. Run it again to change the model; restart `make run` afterwards |
| `make run` | Runs the app locally: the family side and the parent side on the two ports in `config.yaml` (8000 and 8001 unless changed). Needs a `config.yaml` — copy `config.example.yaml` once. Creates the database in `data/` on first start. Sets `KIDSCHAT_ENV=development`, which lets pages opened directly on those two ports make requests (in the installed system only the entrances' own addresses may). `KIDSCHAT_CONFIG` and `KIDSCHAT_DATA` point it at another file or folder; `KIDSCHAT_ENV=production` makes the log replace refused values instead of raising |
| `uv add <package>` | Adds a dependency and updates `uv.lock` |
| `uv sync` | Makes the environment match `uv.lock` |

## Layout

| Path | Content | Built in |
|---|---|---|
| `app/kidschat/` | The app (specification 4.4): pages, accounts, chat, guardrails, model gateway, archive, backup, status, set-up | M1, M2 |
| `app/kidschat/archive/` | The database layer (`db.py`), the migrations (`migrations/`, one numbered SQL file per schema version in `migrations/sql/`), the names used by the schema (`schema.py`), encryption of stored text (`crypto.py`), the lock state (`lock.py`: locked at start, unlock, "Lock now"), switching "unlock at start" on or off (`switching.py`) and the parent-action log writer (`action_log.py`) (5.1, 5.3, 5.5, 4.5) | M1-01 to M1-04, M1-07 |
| `app/kidschat/accounts/` | PIN and password rules with the bundled common lists (`data/`), Argon2id hashing, lockout and delays, account operations (7.4) | M1-04 |
| `tests/unit/`, `tests/integration/` | Level A and level B tests (9.2) | from M0 |
| `tests/standin/` | The stand-in model server used by level B tests | M0-04 |
| `tests/guardrails/` | The guardrail test list (9.3) | M2-02 to M2-04 |
| `tests/results/` | Test reports; not committed | — |
| `reviews/` | One short review guide per story, from M1-05 on: what changed, the app code, how to try it | — |
| `guardrails/` | Guardrail policy files (6.9): `policy.yaml`, `lists/`, `prompts/`, `replies/`, `helplines.yaml`; read at start, checked by `app/kidschat/guardrails/policy.py`; a fault in a file is named on the parent's home page (and the file in the technical log), and children see "resting" until it is mended | M2-01 (schema and loader), M2-05 and M2-07 (content) |
| `frontdoor/` | The front door (Caddy) image and configuration (4.3 C1, 7.3) | M3-02 |
| `certtool/` | The certificate tool (4.3 C6, 7.3) | M3-01 |
| `windows/` | The Windows-side script `kidschat-windows.ps1` (8.6) | M4-09 |
| `release-tools/` | Scripts that build a release file from this repository (8.2) | M4-15 |
| `kidschat` | The operator script (8.6) | M4-07 |
| `compose.yaml` | Container definitions (8.3) | M1-21 |
| `config.example.yaml` | Example of the installation settings (4.4); copied to `config.yaml` at installation | M0-05 |

## Rules of the road

- The specification is the source of truth. If building something shows it must change, change the specification first (its Appendix A or D), then the code.
- Anything the specification does not settle goes into the backlog's Open questions, not into the code.
- Tests never use real conversations (9.1).
- No secrets in the repository, in configuration files, or in logs (7.7). The technical log (`kidschat.logs`) takes no free text: log an event name and typed fields, and wrap PINs, passwords, session identifiers, secrets and message text in `Sensitive` where they enter the app.
