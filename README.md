# Kids Chatbot

A private chat assistant for the children of one household, running a small local language model through Ollama on the family's own PC. Nothing a child types leaves the home; a parent can read every conversation.

- **Specification:** [ARCHITECTURE.md](ARCHITECTURE.md) — what the system is and why. Complete (v1.0); every decision is recorded in its Appendix A.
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
| `make test` | Level A and B tests with a coverage report (specification 9.2) |
| `make lint` | Ruff lint and format check |
| `make format` | Ruff format and autofix |
| `make run` | Runs the app locally on ports 8000 (family side) and 8001 (parent side) |
| `uv add <package>` | Adds a dependency and updates `uv.lock` |
| `uv sync` | Makes the environment match `uv.lock` |

## Layout

| Path | Content | Built in |
|---|---|---|
| `app/kidschat/` | The app (specification 4.4): pages, accounts, chat, guardrails, model gateway, archive, backup, status, set-up | M1, M2 |
| `tests/unit/`, `tests/integration/` | Level A and level B tests (9.2) | from M0 |
| `tests/standin/` | The stand-in model server used by level B tests | M0-04 |
| `tests/guardrails/` | The guardrail test list (9.3) | M2-02 to M2-04 |
| `tests/results/` | Test reports; not committed | — |
| `guardrails/` | Guardrail policy files (6.9): `policy.yaml`, `lists/`, `prompts/`, `replies/`, `helplines.yaml` | M2 |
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
- No secrets in the repository, in configuration files, or in logs (7.7).
