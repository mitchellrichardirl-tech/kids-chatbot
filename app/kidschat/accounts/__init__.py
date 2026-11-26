"""Accounts and sessions: PINs, passwords, lockout, sessions (4.4, 7.4, 7.5).

* credentials.py — the PIN and password rules and the bundled lists in data/ (7.4).
* hashing.py — Argon2id hashing and checking, outside the event loop (7.4 "Storage").
* lockout.py — the lockout table, the parent delay and the global slow-down (7.4).
* service.py — AccountService: creating and changing accounts, and checking sign-ins.

* sessions.py — Sessions: the session rules, in the database (7.5; BACKLOG.md M1-06a).

Cookies and the sign-in requests come with M1-06b, the CSRF token with M1-06c.
"""
