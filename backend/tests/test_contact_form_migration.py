"""Migration 0020 against a real MySQL: the contact form's cards, address rules, daily limit and details.

The tests of the migration build a database at 0019 and upgrade to 0020 by
name rather than to head, so a later migration does not change what is checked
here. Checked against DESIGN_CONTACT_FORM.md section 12.5: the new table column
for column, the rows already there keeping every value and the three new
columns empty, every other table as it was, a run again or after a failure
ending where one run does, and downgrading refused while a row or value 0019
has no place for is there.

Every CHECK this migration adds or lets wider, and the new unique key, are
tested here too, at head, each with rows it takes and rows it refuses; the
CHECKs of one column's values are also test_tenancy_db's, which makes sure
every CHECK is tested somewhere. The encrypted column is test_tenancy_vault's.

Stand-in ciphertexts, ids and numbers are made of plain words. Runs in CI's
integration job (see conftest's `mysql_url`), but for the first tests, which
read only the migration scripts and the models.
"""
import re
import uuid

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory

from app.tenancy import models
from tests.test_assignment_columns_migration import _version
from tests.test_assignment_migration import _indexes
from tests.test_audit_tenant_migration import _execute, _select
from tests.test_bot_content_migration import _at_0018, content_row
from tests.test_business_systems_migration import (
    AT,
    CIPHERTEXT,
    CONVERSATION_ID,
    ID,
    INVOCATION_ID,
    NULL_AT,
    OTHER_PUBLIC_ID,
    PRIMARY,
    STATUSES_0016,
    UNSENT_0016,
    _add,
    _check_refused,
    _duplicate,
    _refused,
    _text,
    action_row,
    capability_row,
    integration_row,
)
from tests.test_last_customer_message_migration import _column_names, _constraints
from tests.test_migrations import (
    BACKEND,
    CONTACT_TABLE,
    MOMENT,
    VERSION_TABLE,
    _snapshot,
    _structure,
    _tables,
    at_head,
    bot_row,
    migrate,
    tenant_row,
)
from tests.test_webchat_channel_migration import _columns, _foreign_keys, webchat_row

TARGET = "0020"
PREVIOUS = "0019"
ER_NO_REFERENCED_ROW_2 = 1452
ER_CHECK_CONSTRAINT_DUP_NAME = 3822

TENANT = "tenant"
CHANNEL = "channel"
INTEGRATION = "integration"
CAPABILITY = "integration_capability"
ACTION = "business_action"
CONTACT = CONTACT_TABLE
FORM = "form"
# The design's, written out here rather than read from the models.
ADDRESS_RULES = ("none", "optional", "required")

STATUS_CHECK = "ck_business_action_status"
SENT_CHECK = "ck_business_action_sent_at"
ADDRESS_RULE_CHECK = "ck_business_action_address_rule"
OPENED_ADDRESS_CHECK = "ck_integration_capability_opened_address"
DAILY_LIMIT_CHECK = "ck_integration_contact_daily_limit"
VERSION_CHECK = "ck_action_contact_version"
# Across columns, tested below; test_tenancy_db counts it as tested.
FORM_CHECK = "ck_business_action_form"
CONTACT_CHECKS = (FORM_CHECK,)

# Each table's new column, in the order they are added, and its shape as `_columns` reads it.
UNICODE = "utf8mb4_unicode_ci"
BIN = "utf8mb4_bin"
NEW_COLUMNS = {
    ACTION: ("address_rule", ("varchar(8)", "YES", None, "", UNICODE)),
    CAPABILITY: ("opened_address", ("varchar(8)", "YES", None, "", UNICODE)),
    INTEGRATION: ("contact_daily_limit", ("int unsigned", "YES", None, "", None)),
}
CHANGED = tuple(NEW_COLUMNS)
NEW_CHECKS = {
    ACTION: {ADDRESS_RULE_CHECK, FORM_CHECK},
    CAPABILITY: {OPENED_ADDRESS_CHECK},
    INTEGRATION: {DAILY_LIMIT_CHECK},
}

# Section 12.5's table, in its order.
CONTACT_COLUMNS = {
    "id": PRIMARY,
    "tenant_id": ID,
    "integration_id": ID,
    "channel_id": ID,
    "conversation_id": ("char(36)", "NO", None, "", UNICODE),
    "subject": _text(128, "YES", collation=BIN),
    "capability": _text(48),
    "invocation_id": _text(36, collation=BIN),
    "version": ("char(32)", "NO", None, "", UNICODE),
    "ref": _text(100, "YES", collation=BIN),
    "contact_enc": ("varbinary(2048)", "NO", None, "", None),
    "created_at": AT,
    "sent_at": NULL_AT,
}
CONTACT_INDEXES = {
    "PRIMARY": (True, ["id"]),
    "uq_action_contact_invocation_id": (True, ["invocation_id"]),
    "idx_action_contact_tenant_id_ref": (False, ["tenant_id", "ref"]),
    "idx_action_contact_tenant_id_subject": (False, ["tenant_id", "subject"]),
    "idx_action_contact_tenant_id_sent_at": (False, ["tenant_id", "sent_at"]),
    # MySQL's own, for the two foreign keys no index begins with.
    "fk_action_contact_integration_id": (False, ["integration_id"]),
    "fk_action_contact_channel_id": (False, ["channel_id"]),
}
CONTACT_FOREIGN_KEYS = {
    ("fk_action_contact_tenant_id", "tenant_id", TENANT, "RESTRICT"),
    ("fk_action_contact_integration_id", "integration_id", INTEGRATION, "RESTRICT"),
    ("fk_action_contact_channel_id", "channel_id", CHANNEL, "RESTRICT"),
}

# 32 lowercase hexadecimal digits, plainly not random.
VERSION = "0123456789abcdef" * 2
REF = "REF-Apple-77"


def contact_row(tenant_id: int, integration_id: int, channel_id: int, invocation_id: str = INVOCATION_ID, **overrides) -> dict:
    """A customer's details for a card checked and not yet sent."""
    row = {
        "tenant_id": tenant_id,
        "integration_id": integration_id,
        "channel_id": channel_id,
        "conversation_id": CONVERSATION_ID,
        "subject": "member-green-tree",
        "capability": "service_report",
        "invocation_id": invocation_id,
        "version": VERSION,
        "contact_enc": CIPHERTEXT,
        "created_at": MOMENT,
    }
    return {**row, **overrides}


# A card waiting for the customer to fill the form in: no summary yet (5.1).
A_FORM = {"status": FORM, "address_rule": "optional", "summary": ""}


def _at_0019(url, monkeypatch) -> str:
    """0018's test database at 0019, with a card sent beside the draft and a tenant's content."""
    _at_0018(url, monkeypatch)
    migrate(monkeypatch, url, "demo", target=PREVIOUS)
    [(tenant, integration, channel)] = _select(url, f"SELECT tenant_id, integration_id, channel_id FROM {ACTION}")
    _add(url, ACTION, action_row(tenant, integration, channel, "invocation-sent", status="sending", sent_at=MOMENT))
    _add(url, "bot_content", content_row(tenant))
    return url


def _clauses(url, table: str) -> dict[str, str]:
    """Each CHECK of `table` and its clause, as information_schema shows them."""
    return dict(
        _select(
            url,
            "SELECT c.CONSTRAINT_NAME, c.CHECK_CLAUSE FROM information_schema.CHECK_CONSTRAINTS c"
            " JOIN information_schema.TABLE_CONSTRAINTS t"
            " ON t.CONSTRAINT_SCHEMA = c.CONSTRAINT_SCHEMA AND t.CONSTRAINT_NAME = c.CONSTRAINT_NAME"
            " WHERE c.CONSTRAINT_SCHEMA = DATABASE() AND t.TABLE_NAME = %s",
            (table,),
        )
    )


def _named(clause: str) -> list[str]:
    # MySQL shows the literals with their quotes escaped: `_utf8mb4\'draft\'`.
    return re.findall(r"'(\w+)'", clause.replace("\\'", "'"))


@pytest.fixture
def before(mysql_url, monkeypatch):
    return _at_0019(mysql_url, monkeypatch)


@pytest.fixture
def migrated(before, monkeypatch):
    migrate(monkeypatch, before, "demo", target=TARGET)
    return before


def test_the_migration_follows_0019():
    script = ScriptDirectory.from_config(Config(str(BACKEND / "alembic.ini")))

    assert script.get_revision(TARGET).down_revision == PREVIOUS


def test_the_models_put_form_first_and_among_those_never_sent():
    assert models.ACTION_STATUSES == (FORM, *STATUSES_0016)
    assert models.UNSENT_ACTION_STATUSES == (FORM, *UNSENT_0016)
    assert models.ADDRESS_RULES == ADDRESS_RULES
    assert models.CONTACT_DAILY_LIMITS == (1, 10000)


# --- upgrading ---------------------------------------------------------------------------------


@pytest.mark.integration
@pytest.mark.parametrize("table", CHANGED)
def test_every_row_already_there_keeps_its_values_and_the_new_column_is_empty(before, monkeypatch, table):
    old_columns = _column_names(before, table)
    rows = _select(before, f"SELECT {', '.join(old_columns)} FROM {table} ORDER BY id")
    shape = _columns(before, table)
    assert len(rows) >= 2

    migrate(monkeypatch, before, "demo", target=TARGET)

    assert _version(before) == [(TARGET,)]
    assert _select(before, f"SELECT {', '.join(old_columns)} FROM {table} ORDER BY id") == rows
    column, new_shape = NEW_COLUMNS[table]
    after = _columns(before, table)
    assert list(after) == [*old_columns, column]
    for old in old_columns:
        assert after[old] == shape[old], old
    assert after[column] == new_shape
    assert _select(before, f"SELECT {column} FROM {table}") == [(None,)] * len(rows)


@pytest.mark.integration
def test_the_new_table_is_section_12_5s(migrated):
    columns = _columns(migrated, CONTACT)

    assert columns == CONTACT_COLUMNS
    assert list(columns) == list(CONTACT_COLUMNS)
    assert _indexes(migrated, CONTACT) == CONTACT_INDEXES
    assert _foreign_keys(migrated, CONTACT) == CONTACT_FOREIGN_KEYS
    assert _constraints(migrated, CONTACT) == {
        ("PRIMARY", "PRIMARY KEY"),
        ("uq_action_contact_invocation_id", "UNIQUE"),
        *((name, "FOREIGN KEY") for name, *_ in CONTACT_FOREIGN_KEYS),
        (VERSION_CHECK, "CHECK"),
    }
    assert _select(migrated, f"SELECT COUNT(*) FROM {CONTACT}") == [(0,)]
    # The same as the card's columns of these names, and as every other `_enc` column but for being required.
    card = _columns(migrated, ACTION)
    for name in ("conversation_id", "subject", "capability", "invocation_id"):
        assert columns[name] == card[name], name
    assert columns["contact_enc"][0] == _columns(migrated, CHANNEL)["business_token_enc"][0]


@pytest.mark.integration
def test_every_other_table_column_index_and_row_is_as_it_was(before, monkeypatch):
    snapshot = _snapshot(before)
    kept = {table: (_indexes(before, table), _foreign_keys(before, table)) for table in CHANGED}
    constraints = {table: _constraints(before, table) for table in CHANGED}
    clauses = {table: _clauses(before, table) for table in CHANGED}
    assert CONTACT not in snapshot

    migrate(monkeypatch, before, "demo", target=TARGET)

    after = _snapshot(before)
    assert set(after) == set(snapshot) | {CONTACT}
    others = set(snapshot) - set(CHANGED) - {VERSION_TABLE}
    assert {table: after[table] for table in others} == {table: snapshot[table] for table in others}
    for table in CHANGED:
        assert (_indexes(before, table), _foreign_keys(before, table)) == kept[table], table
        assert _constraints(before, table) == constraints[table] | {(name, "CHECK") for name in NEW_CHECKS[table]}
        # Every CHECK already there as it was, but the two let wider.
        now = _clauses(before, table)
        widened = {STATUS_CHECK, SENT_CHECK} if table == ACTION else set()
        assert {name: now[name] for name in clauses[table] if name not in widened} == {
            name: clause for name, clause in clauses[table].items() if name not in widened
        }, table
    now = _clauses(before, ACTION)
    assert _named(now[STATUS_CHECK]) == [FORM, *STATUSES_0016]
    assert _named(now[SENT_CHECK]) == [FORM, *UNSENT_0016]
    assert _named(clauses[ACTION][STATUS_CHECK]) == list(STATUSES_0016)
    assert _named(clauses[ACTION][SENT_CHECK]) == list(UNSENT_0016)


@pytest.mark.integration
def test_the_code_from_before_writes_as_it_did(migrated):
    [(tenant, channel)] = _select(migrated, f"SELECT tenant_id, id FROM {CHANNEL} WHERE kind = 'webchat'")
    third = _add(migrated, TENANT, tenant_row("third-shop"))
    made = _add(migrated, INTEGRATION, integration_row(third, "ig_third_stone"))
    _add(migrated, CAPABILITY, capability_row(made, "shop_return", enabled=1, opened_risk="write_low", opened_requires_customer=0))
    for status, sent in (("draft", None), ("sending", MOMENT), ("cancelled", None)):
        _add(migrated, ACTION, action_row(tenant, made, channel, f"invocation-old-{status}", status=status, sent_at=sent))

    for table, (column, _) in NEW_COLUMNS.items():
        assert _select(migrated, f"SELECT COUNT(*) FROM {table} WHERE {column} IS NOT NULL") == [(0,)], table
    assert _select(migrated, f"SELECT COUNT(*) FROM {ACTION} WHERE integration_id = %s", (made,)) == [(3,)]
    assert _select(migrated, f"SELECT COUNT(*) FROM {CONTACT}") == [(0,)]


# --- running again, and failing part way --------------------------------------------------------------


@pytest.mark.integration
def test_run_again_once_done_it_ends_where_one_run_does(migrated, monkeypatch):
    expected = _snapshot(migrated)
    _execute(migrated, f"UPDATE {VERSION_TABLE} SET version_num = '{PREVIOUS}'")

    migrate(monkeypatch, migrated, "demo", target=TARGET)

    assert _snapshot(migrated) == expected
    assert _version(migrated) == [(TARGET,)]


# The steps in their order: a CHECK name each one adds, and what the step says.
STEPS = [
    (VERSION_CHECK, f"create table {CONTACT}"),
    *((sorted(NEW_CHECKS[table])[0], f"add {column} to {table}") for table, (column, _) in NEW_COLUMNS.items()),
]


def _done(url) -> list[bool]:
    """Whether each of STEPS is done: the table is there, each column is."""
    return [CONTACT in _tables(url)] + [column in _columns(url, table) for table, (column, _) in NEW_COLUMNS.items()]


@pytest.mark.integration
@pytest.mark.parametrize(("failing", "taken", "step"), [(n, *step) for n, step in enumerate(STEPS)], ids=["table", *CHANGED])
def test_a_failed_step_says_which_and_a_run_after_it_carries_on(mysql_url, monkeypatch, failing, taken, step):
    url = _at_0019(mysql_url, monkeypatch)
    migrate(monkeypatch, url, "demo", target=TARGET)
    expected = _snapshot(url)
    url = _at_0019(mysql_url, monkeypatch)
    # CHECK names are one namespace per database. Not on `id`: MySQL lets no
    # CHECK name an AUTO_INCREMENT column.
    _execute(url, f"ALTER TABLE {TENANT} ADD CONSTRAINT {taken} CHECK (slug <> '')")
    structure = _structure(url, list(CHANGED))

    with pytest.raises(RuntimeError) as failed:
        migrate(monkeypatch, url, "demo", target=TARGET)

    error = failed.value
    assert type(error).__name__ == "ContactFormMigrationError"
    assert re.fullmatch(
        rf"migration 0020 failed at {step}: \w+, MySQL error {ER_CHECK_CONSTRAINT_DUP_NAME}", str(error)
    ), str(error)
    assert error.__cause__ is None and error.__suppress_context__
    # The steps before it are done; it and those after it changed nothing.
    assert _done(url) == [n < failing for n in range(len(STEPS))]
    untouched = CHANGED[max(failing - 1, 0):]
    assert _structure(url, list(untouched)) == {table: structure[table] for table in untouched}
    assert _version(url) == [(PREVIOUS,)]

    _execute(url, f"ALTER TABLE {TENANT} DROP CHECK {taken}")
    migrate(monkeypatch, url, "demo", target=TARGET)

    assert _snapshot(url) == expected


# --- downgrading ---------------------------------------------------------------------------------


def _the_card(url) -> tuple[int, int, int, int]:
    """The draft 0016's database has: its id, tenant, integration and channel."""
    [row] = _select(url, f"SELECT id, tenant_id, integration_id, channel_id FROM {ACTION} WHERE status = 'draft'")
    return row


def _a_contact(url) -> list[tuple[str, int]]:
    _, *where = _the_card(url)
    return [("contact", _add(url, CONTACT, contact_row(*where, "invocation-kept", ref=REF, sent_at=MOMENT)))]


def _a_form(url) -> list[tuple[str, int]]:
    _, *where = _the_card(url)
    card = _add(url, ACTION, action_row(*where, "invocation-form", **A_FORM))
    return [("form", card), ("address_rule", card)]


def _an_address_rule(url) -> list[tuple[str, int]]:
    card, *_ = _the_card(url)
    _execute(url, f"UPDATE {ACTION} SET address_rule = 'none' WHERE id = {card}")
    return [("address_rule", card)]


def _an_opened_address(url) -> list[tuple[str, int]]:
    [(capability,)] = _select(url, f"SELECT MIN(id) FROM {CAPABILITY}")
    _execute(url, f"UPDATE {CAPABILITY} SET opened_address = 'required' WHERE id = {capability}")
    return [("opened_address", capability)]


def _a_daily_limit(url) -> list[tuple[str, int]]:
    [(integration,)] = _select(url, f"SELECT MAX(id) FROM {INTEGRATION}")
    _execute(url, f"UPDATE {INTEGRATION} SET contact_daily_limit = 50 WHERE id = {integration}")
    return [("contact_daily_limit", integration)]


VALUES = {
    "a-contact": _a_contact,
    "a-form": _a_form,
    "an-address-rule": _an_address_rule,
    "an-opened-address": _an_opened_address,
    "a-daily-limit": _a_daily_limit,
}
# In the order the refusal names them.
SAID = {
    "contact": f"{CONTACT} id(s) {{ids}} are still there",
    "form": f"{ACTION} id(s) {{ids}} are a form",
    "address_rule": f"{ACTION} id(s) {{ids}} still have address_rule",
    "opened_address": f"{CAPABILITY} id(s) {{ids}} still have opened_address",
    "contact_daily_limit": f"{INTEGRATION} id(s) {{ids}} still have contact_daily_limit",
}


@pytest.mark.integration
@pytest.mark.parametrize("made", [[name] for name in VALUES] + [list(VALUES)], ids=[*VALUES, "all"])
def test_downgrading_is_refused_while_a_row_or_value_0019_has_no_place_for_is_there(migrated, monkeypatch, made):
    found = [pair for name in made for pair in VALUES[name](migrated)]
    snapshot = _snapshot(migrated)

    with pytest.raises(RuntimeError) as refused:
        migrate(monkeypatch, migrated, "demo", action="downgrade", target=PREVIOUS)

    error = refused.value
    assert type(error).__name__ == "ContactFormDowngradeRefused"
    assert error.__cause__ is None
    assert _snapshot(migrated) == snapshot
    assert _version(migrated) == [(TARGET,)]
    said = []
    for kind, words in SAID.items():
        ids = sorted(row for found_kind, row in found if found_kind == kind)
        if ids:
            said.append(words.format(ids=", ".join(map(str, ids))))
    assert str(error) == (
        "migration 0020 will not downgrade, and changed nothing: " + "; ".join(said) + ", and 0019 has no place for them"
    )
    # The deployment log is public: nothing of a tenant, an integration, a card or a contact but ids.
    private = (
        _select(migrated, f"SELECT slug, name FROM {TENANT}")
        + _select(migrated, f"SELECT public_id, name, base_url, tenant_ref FROM {INTEGRATION}")
        + _select(migrated, f"SELECT name FROM {CAPABILITY}")
        + _select(migrated, f"SELECT invocation_id, conversation_id, customer_ref, subject, summary FROM {ACTION}")
        + _select(migrated, f"SELECT invocation_id, subject, capability, version, ref FROM {CONTACT}")
    )
    for value in {value for row in private for value in row if isinstance(value, str) and value} | {"not-a-ciphertext"}:
        assert value not in str(error), value


@pytest.mark.integration
def test_downgrading_without_one_gives_0019_back_and_upgrading_again_0020(before, monkeypatch):
    at_0019 = _snapshot(before)

    migrate(monkeypatch, before, "demo", target=TARGET)
    at_0020 = _snapshot(before)
    migrate(monkeypatch, before, "demo", action="downgrade", target=PREVIOUS)

    assert _snapshot(before) == at_0019
    assert _version(before) == [(PREVIOUS,)]

    migrate(monkeypatch, before, "demo", target=TARGET)

    assert _snapshot(before) == at_0020


@pytest.mark.integration
def test_a_downgrade_run_again_once_done_ends_where_one_run_does(before, monkeypatch):
    at_0019 = _snapshot(before)
    migrate(monkeypatch, before, "demo", target=TARGET)
    migrate(monkeypatch, before, "demo", action="downgrade", target=PREVIOUS)
    _execute(before, f"UPDATE {VERSION_TABLE} SET version_num = '{TARGET}'")

    migrate(monkeypatch, before, "demo", action="downgrade", target=PREVIOUS)

    assert _snapshot(before) == at_0019


# --- the CHECKs and the unique key, at head ---------------------------------------------------------------


@pytest.fixture
def world(mysql_url, monkeypatch) -> dict:
    """At head: a tenant with a web chat channel and a shop."""
    at_head(monkeypatch, mysql_url, "demo")
    tenant = _add(mysql_url, TENANT, tenant_row("acuven"))
    bot = _add(mysql_url, "bot", bot_row(tenant))
    return {
        "url": mysql_url,
        "tenant": tenant,
        "channel": _add(mysql_url, CHANNEL, webchat_row(tenant, bot)),
        "integration": _add(mysql_url, INTEGRATION, integration_row(tenant)),
    }


def _where(world) -> tuple[int, int, int]:
    return world["tenant"], world["integration"], world["channel"]


# Every status as it should be, a form of each rule, and a rule on a draft and on a card sent.
CARDS_TAKEN = [
    *(
        {"status": status, "sent_at": None if status in models.UNSENT_ACTION_STATUSES else MOMENT}
        | ({"address_rule": "none", "summary": ""} if status == FORM else {})
        for status in models.ACTION_STATUSES
    ),
    *({**A_FORM, "address_rule": rule} for rule in ADDRESS_RULES),
    *({"status": "draft", "address_rule": rule} for rule in ADDRESS_RULES),
    {"status": "sending", "sent_at": MOMENT, "address_rule": "required"},
]
# Each refused by the one CHECK it is under, and by no other.
CARDS_REFUSED = {
    STATUS_CHECK: {"an-unknown-status": {"status": "queued", "sent_at": MOMENT}},
    SENT_CHECK: {
        "a-form-sent": {**A_FORM, "sent_at": MOMENT},
        "a-draft-sent": {"status": "draft", "sent_at": MOMENT},
        "sending-never-sent": {"status": "sending"},
    },
    FORM_CHECK: {
        "a-form-without-its-rule": {**A_FORM, "address_rule": None},
    },
    ADDRESS_RULE_CHECK: {
        "an-unknown-rule": {"address_rule": "always"},
        "an-empty-rule": {"address_rule": ""},
        "an-unknown-rule-on-a-form": {**A_FORM, "address_rule": "maybe"},
    },
}


@pytest.mark.integration
@pytest.mark.parametrize(
    ("check", "refused"),
    [(check, refused) for check, cases in CARDS_REFUSED.items() for refused in cases.values()],
    ids=[f"{check}-{name}" for check, cases in CARDS_REFUSED.items() for name in cases],
)
def test_a_cards_check_takes_every_card_as_it_should_be_and_refuses_the_rest(world, check, refused):
    url = world["url"]
    for n, values in enumerate(CARDS_TAKEN):
        _add(url, ACTION, action_row(*_where(world), f"invocation-{n}", **values))

    _check_refused(_refused(url, ACTION, action_row(*_where(world), "invocation-refused", **refused)), check)
    assert _select(url, f"SELECT COUNT(*) FROM {ACTION}") == [(len(CARDS_TAKEN),)]
    assert _select(url, f"SELECT COUNT(*) FROM {ACTION} WHERE status = %s", (FORM,)) == [(4,)]


OPENED = {"enabled": 1, "opened_risk": "write_low", "opened_requires_customer": 0}


@pytest.mark.integration
@pytest.mark.parametrize("value", ["always", ""], ids=["an-unknown-rule", "an-empty-rule"])
def test_a_capability_is_opened_with_one_of_the_three_rules_or_none(world, value):
    url, integration = world["url"], world["integration"]
    _add(url, CAPABILITY, capability_row(integration, "shop_never_opened"))
    _add(url, CAPABILITY, capability_row(integration, "shop_without_a_form", **OPENED))
    for rule in ADDRESS_RULES:
        _add(url, CAPABILITY, capability_row(integration, f"service_{rule}", **OPENED, opened_address=rule))

    _check_refused(
        _refused(url, CAPABILITY, capability_row(integration, "service_refused", **OPENED, opened_address=value)),
        OPENED_ADDRESS_CHECK,
    )
    assert _select(url, f"SELECT COUNT(*) FROM {CAPABILITY}") == [(5,)]


@pytest.mark.integration
@pytest.mark.parametrize("limit", [0, 10001], ids=["none-a-day", "over-ten-thousand"])
def test_an_integrations_daily_limit_is_from_1_to_10000_or_empty(world, limit):
    url = world["url"]
    # One integration of a kind in a tenant: each in a tenant of its own.
    for n, taken in enumerate([1, 200, 10000]):
        tenant = _add(url, TENANT, tenant_row(f"shop-{n}"))
        _add(url, INTEGRATION, integration_row(tenant, f"ig_limit_{n}", contact_daily_limit=taken))
    other = _add(url, TENANT, tenant_row("refused"))

    _check_refused(
        _refused(url, INTEGRATION, integration_row(other, OTHER_PUBLIC_ID, contact_daily_limit=limit)), DAILY_LIMIT_CHECK
    )
    assert _select(url, f"SELECT contact_daily_limit FROM {INTEGRATION} ORDER BY id") == [(None,), (1,), (200,), (10000,)]


@pytest.mark.integration
@pytest.mark.parametrize(
    "version",
    [VERSION.upper(), VERSION[:31], "g" * 32, VERSION[:31] + "-", ""],
    ids=["uppercase", "one-short", "not-hexadecimal", "a-hyphen", "empty"],
)
def test_a_contacts_version_is_32_lowercase_hexadecimal_digits(world, version):
    url = world["url"]
    _add(url, CONTACT, contact_row(*_where(world), "invocation-one"))
    _add(url, CONTACT, contact_row(*_where(world), "invocation-two", version=uuid.uuid4().hex))

    _check_refused(_refused(url, CONTACT, contact_row(*_where(world), "invocation-refused", version=version)), VERSION_CHECK)
    assert _select(url, f"SELECT COUNT(*) FROM {CONTACT}") == [(2,)]


@pytest.mark.integration
def test_each_invocation_id_once_and_case_tells_two_apart(world):
    url = world["url"]
    _add(url, CONTACT, contact_row(*_where(world)))
    _add(url, CONTACT, contact_row(*_where(world), INVOCATION_ID.upper()))

    _duplicate(_refused(url, CONTACT, contact_row(*_where(world), version=uuid.uuid4().hex)), "uq_action_contact_invocation_id")
    assert sorted(row[0] for row in _select(url, f"SELECT invocation_id FROM {CONTACT}")) == sorted(
        [INVOCATION_ID, INVOCATION_ID.upper()]
    )


@pytest.mark.integration
def test_a_contact_outlives_its_card_and_needs_none(world):
    url = world["url"]
    card = _add(url, ACTION, action_row(*_where(world), **A_FORM))
    _add(url, CONTACT, contact_row(*_where(world), ref=REF, sent_at=MOMENT))
    # No card of this invocation_id at all.
    _add(url, CONTACT, contact_row(*_where(world), "invocation-no-card"))

    _execute(url, f"DELETE FROM {ACTION} WHERE id = {card}")

    assert _select(url, f"SELECT invocation_id, ref FROM {CONTACT} ORDER BY id") == [
        (INVOCATION_ID, REF),
        ("invocation-no-card", None),
    ]
    # The business system's number, told apart by case.
    assert _select(url, f"SELECT COUNT(*) FROM {CONTACT} WHERE ref = %s", (REF.lower(),)) == [(0,)]


@pytest.mark.integration
@pytest.mark.parametrize("column", ["tenant_id", "integration_id", "channel_id"])
def test_a_contact_belongs_to_a_tenant_an_integration_and_a_channel_there(world, column):
    url = world["url"]

    error = _refused(url, CONTACT, {**contact_row(*_where(world)), column: 999999})

    assert error.args[0] == ER_NO_REFERENCED_ROW_2, error
    assert f"fk_action_contact_{column}" in str(error)
    assert _select(url, f"SELECT COUNT(*) FROM {CONTACT}") == [(0,)]
