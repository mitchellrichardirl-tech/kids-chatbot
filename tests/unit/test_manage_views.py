"""Level A: what the parent's account pages show (kidschat.pages.manage; BACKLOG.md M1-16b)."""

from dataclasses import replace

from kidschat.accounts import credentials
from kidschat.accounts.service import Account
from kidschat.archive.schema import AccountKind, AccountStatus, Band, CredentialKind
from kidschat.pages import manage

CHILD = Account(
    id=2,
    kind=AccountKind.CHAT,
    display_name="Aoife",
    colour="pink",
    picture=None,
    band=Band(1),
    credential_kind=CredentialKind.PIN,
    must_change=False,
    status=AccountStatus.ACTIVE,
    failed_count=0,
    locked_until=None,
    created_at=0,
    updated_at=0,
)


def test_each_rule_not_met_is_named_once_in_the_pages_words() -> None:
    failed = (credentials.PIN_NOT_COMMON, credentials.PASSWORD_NOT_COMMON, credentials.PIN_FORM)
    assert manage.rule_words(failed) == [credentials.TOO_EASY_MESSAGE, "4 to 8 numbers."]
    assert manage.rule_words(()) == []


def test_the_rules_are_listed_without_the_common_list_line() -> None:
    shown = manage.rules_view()
    assert [r["id"] for r in shown["pin"]["rules"]] == [
        "pin_form",
        "pin_not_all_same",
        "pin_not_a_pattern",
    ]
    assert [r["id"] for r in shown["password"]["rules"]] == ["password_length"]
    assert shown["pin"]["summary"] == credentials.PIN_SUMMARY
    assert manage.rules_view(parent=True) == {
        "parent": {
            "summary": "At least 12 characters, anything allowed.",
            "rules": [
                {
                    "id": "parent_password_length",
                    "message": "At least 12 characters, anything allowed.",
                }
            ],
        }
    }


def test_the_disable_button_says_how_many_sessions_it_ends() -> None:
    assert manage.ended_words(0) == "Disable"
    assert manage.ended_words(1) == "Disable (ends 1 session)"
    assert manage.ended_words(3) == "Disable (ends 3 sessions)"


def test_the_actions_offered_follow_the_account() -> None:
    shown = manage.actions_view(CHILD, 2)
    assert shown == {
        "parent": False,
        "disabled": False,
        "disable_words": "Disable (ends 2 sessions)",
        "lockable": False,
        "sessions": 2,
        "bands": (1, 2, 3),
    }
    assert manage.actions_view(replace(CHILD, status=AccountStatus.DISABLED), 0)["disabled"]
    assert manage.actions_view(replace(CHILD, failed_count=1), 0)["lockable"]
    assert manage.actions_view(replace(CHILD, locked_until=5), 0)["lockable"]
    parent = replace(CHILD, kind=AccountKind.PARENT, band=None)
    assert manage.actions_view(parent, 1) == {"parent": True}


def test_every_done_word_and_problem_has_its_words() -> None:
    assert set(manage.DONE) == {"added", "disabled", "enabled", "lifted", "band", "ended", "reset"}
    assert set(manage.NAME_WORDS) == set(manage.NameProblem)
