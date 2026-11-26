-- Migration 0001: the first layout of the database.
--
-- ARCHITECTURE.md 5.3 lists every table and field; this file creates exactly those.
-- Rules that hold for every table (5.1):
--   * Tables are STRICT: a column only takes values of its declared type.
--   * Times are INTEGER: whole milliseconds since 1970 in UTC.
--   * conversation.id and message.id are random 128-bit identifiers, written as 32
--     lowercase hexadecimal characters. Every other identifier is an
--     INTEGER PRIMARY KEY AUTOINCREMENT, which SQLite never issues twice, even after the
--     row that had it is deleted.
--   * A fixed set of allowed values is enforced with CHECK. The same sets are written
--     out for the Python code in app/kidschat/archive/schema.py, and a test
--     (tests/unit/test_schema.py) fails if the two differ.
--   * Encrypted fields (5.5) are BLOB: message.text and guardrail_event.note.
--   * Deleting a conversation removes its messages, their guardrail events and those
--     events' matches; deleting an account removes its conversations (5.6). This is
--     what ON DELETE CASCADE does below. A message and everything that refers to it
--     always belong to one conversation, so deleting a conversation never fails.
--   * An account's sessions, sign-in failures and security notices are removed with it
--     as well. 5.6 does not say this. It is a choice made here: a failure or a notice
--     about an account that no longer exists has nothing left to point to. It is
--     recorded as an open question (it lowers the status page's counts, 7.12).
--   * rule_stat and parent_action_log refer to no other table and are never removed.
--   * Some rules cannot be written as a CHECK and are kept by triggers. A trigger
--     named ..._cannot_be_replaced is there because SQLite's INSERT OR REPLACE removes
--     the row it replaces without running that table's delete trigger.
--
-- A released migration is never edited; a later change is a new numbered file.


-- One row per chat account and one for the parent account.
CREATE TABLE account (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    kind            TEXT    NOT NULL CHECK (kind IN ('chat', 'parent')),
    display_name    TEXT    NOT NULL,              -- first name; not encrypted (7.4)
    colour          TEXT,
    picture         TEXT,                          -- the name of a built-in picture
    band            INTEGER CHECK (band IN (1, 2, 3)),
    credential_kind TEXT    NOT NULL CHECK (credential_kind IN ('pin', 'password')),
    credential_hash TEXT    NOT NULL,              -- Argon2id, with its salt and parameters
    must_change     INTEGER NOT NULL DEFAULT 0 CHECK (must_change IN (0, 1)),
    status          TEXT    NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'disabled')),
    failed_count    INTEGER NOT NULL DEFAULT 0 CHECK (failed_count >= 0),
    locked_until    INTEGER,                       -- empty when the account is not locked
    created_at      INTEGER NOT NULL,
    updated_at      INTEGER NOT NULL,
    -- A chat account has a band; the parent account has none (6.2).
    CONSTRAINT band_is_for_chat_accounts_only CHECK ((kind = 'chat') = (band IS NOT NULL)),
    -- The parent account is password-only (7.4).
    CONSTRAINT parent_account_uses_a_password
        CHECK (kind <> 'parent' OR credential_kind = 'password')
) STRICT;

-- There is one parent account: a second row of kind 'parent' is refused.
CREATE UNIQUE INDEX account_one_parent ON account (kind) WHERE kind = 'parent';

-- The parent account stays the parent account and a chat account can never become
-- one: neither the kind nor the identifier of an account changes.
CREATE TRIGGER account_kind_and_id_are_fixed
BEFORE UPDATE OF id, kind ON account
WHEN NEW.id IS NOT OLD.id OR NEW.kind IS NOT OLD.kind
BEGIN
    SELECT RAISE(ABORT, 'an account never changes its kind or its identifier');
END;

CREATE TRIGGER account_parent_cannot_be_deleted
BEFORE DELETE ON account
WHEN OLD.kind = 'parent'
BEGIN
    SELECT RAISE(ABORT, 'the parent account cannot be deleted');
END;

-- Refuses a new row that would take the place of the parent account: a second parent,
-- or any row with the parent account's identifier.
CREATE TRIGGER account_parent_cannot_be_replaced
BEFORE INSERT ON account
WHEN EXISTS (
    SELECT 1 FROM account WHERE kind = 'parent' AND (NEW.kind = 'parent' OR id = NEW.id))
BEGIN
    SELECT RAISE(ABORT, 'there is one parent account: it cannot be replaced or doubled');
END;


-- One row per signed-in browser. The session identifier itself is only in the browser.
CREATE TABLE session (
    id_hash          TEXT    NOT NULL PRIMARY KEY,
    account_id       INTEGER NOT NULL REFERENCES account (id) ON DELETE CASCADE,
    side             TEXT    NOT NULL CHECK (side IN ('family', 'parent')),
    device_label     TEXT    NOT NULL,             -- for example "iPad · Safari"
    created_at       INTEGER NOT NULL,
    last_activity_at INTEGER NOT NULL,
    expires_at       INTEGER NOT NULL,
    ended_at         INTEGER                       -- empty while the session is active
) STRICT;

CREATE INDEX session_by_account ON session (account_id);


-- One row per failed sign-in. Kept for 30 days (5.6).
CREATE TABLE signin_failure (
    account_id INTEGER NOT NULL REFERENCES account (id) ON DELETE CASCADE,
    side       TEXT    NOT NULL CHECK (side IN ('family', 'parent')),
    at         INTEGER NOT NULL
) STRICT;

CREATE INDEX signin_failure_by_account ON signin_failure (account_id, at);


-- One row per conversation. It has no stored title.
CREATE TABLE conversation (
    id              TEXT    NOT NULL PRIMARY KEY
                            CHECK (length(id) = 32 AND id NOT GLOB '*[^0-9a-f]*'),
    account_id      INTEGER NOT NULL REFERENCES account (id) ON DELETE CASCADE,
    band            INTEGER NOT NULL CHECK (band IN (1, 2, 3)),  -- the account's band at the start
    started_at      INTEGER NOT NULL,
    last_message_at INTEGER NOT NULL,
    state           TEXT    NOT NULL DEFAULT 'open' CHECK (state IN ('open', 'closed_by_limit')),
    refusal_count   INTEGER NOT NULL DEFAULT 0 CHECK (refusal_count >= 0),
    -- The category that started care mode, and when. Both empty unless in care mode (6.4, L5).
    care_category   TEXT    CHECK (care_category IN (
        'G1', 'G2', 'G3', 'G4', 'G5', 'G6', 'G7', 'G8', 'G9', 'G10',
        'G11', 'G12', 'G13', 'G14', 'G15', 'G16', 'G17', 'G18', 'G19', 'G20',
        'G21', 'G22', 'G23', 'G24', 'G25', 'G26', 'G27', 'G28', 'G29', 'G30')),
    care_started_at INTEGER,
    CONSTRAINT care_fields_go_together
        CHECK ((care_category IS NULL) = (care_started_at IS NULL)),
    -- A conversation in care mode is never closed by the refusal limit (5.4).
    CONSTRAINT care_mode_is_never_closed_by_limit
        CHECK (state = 'open' OR care_category IS NULL)
) STRICT;

CREATE INDEX conversation_by_account ON conversation (account_id, last_message_at);

-- A conversation never changes owner and keeps the band it started with (5.3).
CREATE TRIGGER conversation_owner_and_band_are_fixed
BEFORE UPDATE OF id, account_id, band ON conversation
WHEN NEW.id IS NOT OLD.id OR NEW.account_id IS NOT OLD.account_id OR NEW.band IS NOT OLD.band
BEGIN
    SELECT RAISE(ABORT, 'a conversation never changes its identifier, its account or its band');
END;

-- Conversations belong to chat accounts. (The parent's own chat account is one of those.)
CREATE TRIGGER conversation_is_for_a_chat_account
BEFORE INSERT ON conversation
WHEN (SELECT kind FROM account WHERE id = NEW.account_id) = 'parent'
BEGIN
    SELECT RAISE(ABORT, 'a conversation cannot belong to the parent account');
END;


-- One row for each thing said, shown or withheld.
CREATE TABLE message (
    id              TEXT    NOT NULL PRIMARY KEY
                            CHECK (length(id) = 32 AND id NOT GLOB '*[^0-9a-f]*'),
    conversation_id TEXT    NOT NULL REFERENCES conversation (id) ON DELETE CASCADE,
    seq             INTEGER NOT NULL CHECK (seq >= 0),  -- position in the conversation
    kind            TEXT    NOT NULL CHECK (kind IN (
                                'child_message', 'answer', 'prepared_reply', 'withheld_answer')),
    text            BLOB,                          -- encrypted (5.5); see the rule below
    status          TEXT    CHECK (status IN ('pending', 'done', 'failed')),
    replaces_id     TEXT,                          -- see the link below
    created_at      INTEGER NOT NULL,
    model           TEXT,                          -- for answers and prepared replies (6.9)
    policy_stamp    TEXT,                          -- for answers and prepared replies (6.9)
    duration_ms     INTEGER CHECK (duration_ms >= 0),
    output_tokens   INTEGER CHECK (output_tokens >= 0),
    UNIQUE (conversation_id, seq),
    -- Lets other rows refer to "this message of this conversation" (below, and guardrail_event).
    UNIQUE (conversation_id, id),
    -- The message that a prepared reply stands in place of is in the same conversation.
    FOREIGN KEY (conversation_id, replaces_id) REFERENCES message (conversation_id, id),
    -- An answer has a status; nothing else has one.
    CONSTRAINT status_is_for_answers_only CHECK ((kind = 'answer') = (status IS NOT NULL)),
    -- Every message has its text, except an answer that is not there yet or never came.
    CONSTRAINT text_is_missing_only_for_an_unfinished_answer
        CHECK (text IS NOT NULL OR (kind = 'answer' AND status IN ('pending', 'failed'))),
    -- Only a prepared reply stands in place of another message (a withheld answer).
    CONSTRAINT only_a_prepared_reply_replaces
        CHECK (replaces_id IS NULL OR kind = 'prepared_reply')
) STRICT;

CREATE INDEX message_by_replaces ON message (conversation_id, replaces_id)
    WHERE replaces_id IS NOT NULL;


-- One row per guardrail intervention (6.3). Flag level 'none' is not recorded as an event.
CREATE TABLE guardrail_event (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id TEXT    NOT NULL,
    message_id      TEXT    NOT NULL,
    direction       TEXT    NOT NULL CHECK (direction IN ('input', 'output')),
    handling        TEXT    NOT NULL CHECK (handling IN (
                                'answer', 'answer_with_care', 'redirect', 'refuse', 'refer')),
    flag_level      TEXT    NOT NULL CHECK (flag_level IN ('urgent', 'review', 'info')),
    layer           TEXT    NOT NULL CHECK (layer IN ('crisis', 'L1', 'L2', 'L4', 'L5')),
    policy_stamp    TEXT    NOT NULL,
    created_at      INTEGER NOT NULL,
    reviewed_at     INTEGER,                       -- empty until the parent reviews it (6.8)
    review_outcome  TEXT    CHECK (review_outcome IN ('reviewed', 'false_alarm')),
    note            BLOB,                          -- the parent's note; encrypted (5.5)
    -- Where it happened: a message, and the conversation that message is in. The event
    -- goes when the message goes, which is when its conversation is deleted.
    FOREIGN KEY (conversation_id, message_id)
        REFERENCES message (conversation_id, id) ON DELETE CASCADE,
    CONSTRAINT review_fields_go_together
        CHECK ((reviewed_at IS NULL) = (review_outcome IS NULL))
) STRICT;

CREATE INDEX guardrail_event_by_flag ON guardrail_event (flag_level, reviewed_at, created_at);
CREATE INDEX guardrail_event_by_message ON guardrail_event (conversation_id, message_id);


-- One row for each rule or safety-model result behind an event. rule_id is an opaque
-- identifier such as 'crisis-017' or 'S11'; the words themselves are only in the policy files.
-- category is empty when there is no topic category: a safety-model result without one
-- (6.4), or an output-only fixed rule such as "no links" or "never claims to be human" (6.3).
CREATE TABLE event_match (
    event_id INTEGER NOT NULL REFERENCES guardrail_event (id) ON DELETE CASCADE,
    category TEXT    CHECK (category IN (
        'G1', 'G2', 'G3', 'G4', 'G5', 'G6', 'G7', 'G8', 'G9', 'G10',
        'G11', 'G12', 'G13', 'G14', 'G15', 'G16', 'G17', 'G18', 'G19', 'G20',
        'G21', 'G22', 'G23', 'G24', 'G25', 'G26', 'G27', 'G28', 'G29', 'G30')),
    source   TEXT    NOT NULL CHECK (source IN ('fixed_rule', 'safety_model')),
    rule_id  TEXT    NOT NULL
) STRICT;

CREATE INDEX event_match_by_event ON event_match (event_id);
CREATE INDEX event_match_by_rule ON event_match (rule_id);


-- Running totals per rule. Kept when conversations are deleted, so it refers to no other table.
CREATE TABLE rule_stat (
    rule_id      TEXT    NOT NULL PRIMARY KEY,
    matches      INTEGER NOT NULL DEFAULT 0 CHECK (matches >= 0),
    false_alarms INTEGER NOT NULL DEFAULT 0 CHECK (false_alarms >= 0)
) STRICT;


-- Sign-in notices for the parent's status page (7.4).
CREATE TABLE security_notice (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    kind            TEXT    NOT NULL,
    account_id      INTEGER NOT NULL REFERENCES account (id) ON DELETE CASCADE,
    created_at      INTEGER NOT NULL,
    acknowledged_at INTEGER                        -- empty until the parent acknowledges it
) STRICT;

CREATE INDEX security_notice_by_account ON security_notice (account_id);


-- One row per parent action. target is plain text (the kind of thing, its identifier and
-- its name at the time) with no link to other tables, so it outlives what it names.
-- detail never contains chat text. Rows can be added and nothing else: the triggers
-- below reject every update and every delete.
CREATE TABLE parent_action_log (
    id     INTEGER PRIMARY KEY AUTOINCREMENT,
    at     INTEGER NOT NULL,
    action TEXT    NOT NULL,
    target TEXT,
    detail TEXT
) STRICT;

CREATE TRIGGER parent_action_log_no_update
BEFORE UPDATE ON parent_action_log
BEGIN
    SELECT RAISE(ABORT, 'the parent-action log cannot be changed: a row is never updated');
END;

CREATE TRIGGER parent_action_log_no_delete
BEFORE DELETE ON parent_action_log
BEGIN
    SELECT RAISE(ABORT, 'the parent-action log cannot be changed: a row is never deleted');
END;

-- INSERT OR REPLACE would remove an existing row without running the delete trigger.
CREATE TRIGGER parent_action_log_no_replace
BEFORE INSERT ON parent_action_log
WHEN EXISTS (SELECT 1 FROM parent_action_log WHERE id = NEW.id)
BEGIN
    SELECT RAISE(ABORT, 'the parent-action log cannot be changed: a row is never replaced');
END;


-- One row per setting the parent changes on the parent pages (4.4). The keys are listed
-- in app/kidschat/archive/schema.py.
CREATE TABLE setting (
    key        TEXT    NOT NULL PRIMARY KEY,
    value      TEXT    NOT NULL,
    updated_at INTEGER NOT NULL
) STRICT;


-- Recent technical faults for the status page. detail never contains chat text.
CREATE TABLE fault (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    at        INTEGER NOT NULL,
    component TEXT    NOT NULL,
    kind      TEXT    NOT NULL,
    detail    TEXT
) STRICT;


-- What the app needs to check an unlock and to store text while locked (5.5). It holds
-- no secret. There is one row at most: its id can only be 1. When "unlock at start" is
-- off (4.5) there is no salt, check value or public key, so those three are empty
-- together; the generation number is kept all the same.
CREATE TABLE crypto_meta (
    id                       INTEGER PRIMARY KEY CHECK (id = 1),
    kdf_salt                 BLOB,                 -- the key-derivation salt
    chat_key_generation      INTEGER NOT NULL CHECK (chat_key_generation >= 0),
    check_value              BLOB,                 -- a small encrypted value
    locked_writes_public_key BLOB,
    CONSTRAINT key_fields_go_together CHECK (
        (kdf_salt IS NULL) = (check_value IS NULL)
        AND (kdf_salt IS NULL) = (locked_writes_public_key IS NULL))
) STRICT;
