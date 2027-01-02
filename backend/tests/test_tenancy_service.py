"""The tenant configuration services (CHAT-TASK-009): the checks, the operations, their records.

The checks, and what is refused before the database is touched, are unit tests.
Everything that writes is marked integration and runs against the migrated
database, the rows it starts from written with the migration tests' own helpers.
The keys are made from one repeated byte and the credentials are short example
values, so no file carries anything that looks like a real one.
"""
import base64
import itertools
import json
import logging
import re
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import pymysql
import pytest
import sqlalchemy as sa

from app.config import settings
from app.tenancy import db, models, service, vault
from tests.test_business_systems_migration import integration_row, key_row
from tests.test_migrations import MOMENT, at_head, bot_row, channel_row, insert, meta_app_row, raw, tenant_row
from tests.test_webchat_channel_migration import webchat_row

BACKEND = Path(__file__).resolve().parents[1]

OLD = base64.b64encode(bytes([1]) * 32).decode()
NEW = base64.b64encode(bytes([2]) * 32).decode()
OTHER = base64.b64encode(bytes([3]) * 32).decode()

SECRET = "demo-app-secret"
VERIFY = "demo-verify"
ACTOR = "kelvin"
STORED_MOMENT = datetime.fromisoformat(MOMENT)
# Migration 0016's encrypted columns, which may be empty, and 0020's, whose
# table may be.
BUSINESS_ENC_COLUMNS = (
    "channel.identity_key_enc",
    "channel.identity_key_previous_enc",
    "integration_key.secret_enc",
    "action_contact.contact_enc",
)


@contextmanager
def keys(current: str = NEW, previous: str = ""):
    with patch.multiple(
        settings, chatbot_secrets_key=current, chatbot_secrets_key_previous=previous
    ):
        yield


# --- the checks, without a database


def test_the_actor_is_required_and_at_most_64_characters():
    assert service.check_actor("kelvin") == "kelvin"
    assert service.check_actor("  kelvin \n") == "kelvin"
    assert service.check_actor("k" * 64) == "k" * 64
    for actor in [None, "", "   ", "k" * 65, 7]:
        with pytest.raises(service.Refused, match="actor"):
            service.check_actor(actor)


@pytest.mark.parametrize("slug", ["a", "7", "acuven", "demo-showcase", "0-a", "a" * 32, "a-"])
def test_a_slug_is_lowercase_letters_digits_and_hyphens(slug):
    assert service.check_slug(slug) == slug


@pytest.mark.parametrize(
    "slug", ["", "-a", "Acuven", "a_b", "a b", "a.b", "a" * 33, "acuven\n", "é", "ａ", None, 7]
)
def test_any_other_slug_is_refused(slug):
    with pytest.raises(service.Refused, match="slug"):
        service.check_slug(slug)


def test_a_name_is_stored_without_surrounding_whitespace():
    assert service.check_name("  Acuven Tech \n", "tenant name", 128) == "Acuven Tech"
    assert service.check_name(" " + "名" * 128 + " ", "tenant name", 128) == "名" * 128


@pytest.mark.parametrize("name", ["", "   ", "n" * 129, None, b"Acuven"])
def test_an_empty_or_too_long_name_is_refused(name):
    with pytest.raises(service.Refused, match="tenant name"):
        service.check_name(name, "tenant name", 128)


@pytest.mark.parametrize(
    ("choices", "value"),
    [
        (service.TENANT_KINDS, "reseller"),
        (service.TENANT_KINDS, "Demo"),
        (service.TENANT_STATUSES, "deleted"),
        (service.HANDOVERS, "email"),
        (service.HANDOVERS, None),
    ],
)
def test_a_value_outside_the_models_list_is_refused(choices, value):
    for allowed in choices:
        assert service.check_choice(allowed, choices, "thing") == allowed
    with pytest.raises(service.Refused, match="the thing must be one of"):
        service.check_choice(value, choices, "thing")


def test_the_models_lists_are_the_ones_checked():
    assert service.TENANT_KINDS == ("internal", "customer", "demo")
    assert service.TENANT_STATUSES == ("active", "suspended", "closed")
    assert service.HANDOVERS == ("phone_app", "workbench")


def test_crm_inbox_is_not_a_handover_that_can_be_given():
    """DESIGN_CRM_LINK.md section 15 rules 15 and 21: any of the models' list, which has no crm_inbox."""
    for handover in service.HANDOVERS:
        assert service.check_handover(handover) == handover
    assert service.check_handover(None) is None
    with pytest.raises(service.Refused) as refused:
        service.check_handover("crm_inbox")
    assert str(refused.value) == "the channel handover must be one of phone_app, workbench; got 'crm_inbox'"


@pytest.mark.parametrize(
    ("operation", "arguments", "what"),
    [
        (service.create_tenant, {"slug": "acuven", "name": "Acuven", "kind": "internal"}, "default handover"),
        (service.set_tenant_default_handover, {"slug": "acuven"}, "default handover"),
    ],
)
def test_a_tenant_is_never_given_crm_inbox_as_its_default(operation, arguments, what):
    # No connection at all: the refusal comes before anything would use one.
    with pytest.raises(service.Refused) as refused:
        operation(None, actor=ACTOR, default_handover="crm_inbox", **arguments)
    assert str(refused.value) == f"the {what} must be one of phone_app, workbench; got 'crm_inbox'"


@pytest.mark.parametrize(
    "operation",
    [
        lambda handover: service.create_tenant(
            None, actor=ACTOR, slug="acuven", name="Acuven", kind="internal", default_handover=handover
        ),
        lambda handover: service.set_tenant_default_handover(
            None, actor=ACTOR, slug="acuven", default_handover=handover
        ),
    ],
    ids=["create_tenant", "set_tenant_default_handover"],
)
def test_a_tenant_never_follows_the_whatsapp_link(operation):
    """DESIGN_WEB_CHAT.md D-3: whatsapp_link is a web chat channel's own handover, never a default."""
    assert models.CHANNEL_HANDOVERS == (*service.HANDOVERS, "whatsapp_link")
    with pytest.raises(service.Refused) as refused:
        operation("whatsapp_link")
    assert str(refused.value) == "the default handover must be one of phone_app, workbench; got 'whatsapp_link'"


@pytest.mark.parametrize("months", [1, 12, 65535])
def test_retention_is_what_the_column_holds(months):
    assert service.check_retention_months(months) == months


@pytest.mark.parametrize("months", [0, -1, 65536, True, "12", 1.5, None])
def test_retention_outside_it_is_refused(months):
    with pytest.raises(service.Refused, match="retention"):
        service.check_retention_months(months)


@pytest.mark.parametrize("app_id", ["1", "1000000001", "9" * 32])
def test_an_app_id_is_digits(app_id):
    assert service.check_app_id(app_id) == app_id


# Arabic-Indic digits are digits to `str.isdigit`, not to Meta.
@pytest.mark.parametrize("app_id", ["", "9" * 33, "12a", " 12", "12\n", "١٢", 1000000001, None])
def test_any_other_app_id_is_refused(app_id):
    with pytest.raises(service.Refused, match="app_id"):
        service.check_app_id(app_id)


def test_a_credential_up_to_the_vaults_limit_is_taken():
    assert service.check_credential(SECRET, "app secret") == SECRET
    longest = "x" * vault.MAX_PLAINTEXT_BYTES
    assert service.check_credential(longest, "app secret") == longest


@pytest.mark.parametrize(
    ("value", "says"),
    [
        ("", "empty"),
        (f"{SECRET} ", "whitespace"),
        ("demo\tsecret", "whitespace"),
        ("demo\nsecret", "whitespace"),
        ("demo　secret", "whitespace"),
        ("demo\x00secret", "control"),
        ("demo\x7fsecret", "control"),
        ("demo​secret", "control"),
        (f"demo{chr(0xD800)}secret", "control"),
        ("x" * (vault.MAX_PLAINTEXT_BYTES + 1), str(vault.MAX_PLAINTEXT_BYTES)),
        ("密" * (vault.MAX_PLAINTEXT_BYTES // 3 + 1), str(vault.MAX_PLAINTEXT_BYTES)),
        (None, "text"),
        (b"demo-secret", "text"),
    ],
)
def test_a_credential_the_vault_would_not_take_is_refused_without_quoting_it(value, says):
    with pytest.raises(service.Refused, match=says) as refused:
        service.check_credential(value, "app secret")

    message = str(refused.value)
    assert "app secret" in message
    assert "demo" not in message and "xxxx" not in message and "密" not in message


@pytest.mark.parametrize("limit", [1, 50, 500])
def test_up_to_500_changes_are_listed(limit):
    assert service.check_limit(limit) == limit


@pytest.mark.parametrize("limit", [0, -1, 501, True, "50", None])
def test_more_than_500_changes_are_not(limit):
    with pytest.raises(service.Refused, match="500"):
        service.check_limit(limit)


def test_every_refusal_is_one_kind_of_error_and_not_the_vaults():
    for kind in (service.NotFound, service.AlreadyExists):
        assert issubclass(kind, service.Refused)
    assert not issubclass(service.Refused, vault.VaultError)
    assert not issubclass(vault.VaultError, service.Refused)


# --- refused before the database or the vault is touched


TENANT = {"slug": "acuven", "name": "Acuven", "kind": "internal", "default_handover": "phone_app"}
APP = {"app_id": "1000000001", "name": "Acuven Connect", "app_secret": SECRET, "verify_token": VERIFY}
# What creating a tenant writes, besides the two timestamps.
TENANT_COLUMNS = ("slug", "name", "kind", "status", "default_handover", "retention_months")


@pytest.mark.parametrize(
    ("operation", "arguments"),
    [
        (service.create_tenant, TENANT),
        (service.set_tenant_status, {"slug": "acuven", "status": "closed"}),
        (service.set_tenant_default_handover, {"slug": "acuven", "default_handover": "phone_app"}),
        (service.set_tenant_retention_months, {"slug": "acuven", "retention_months": 6}),
        (service.create_meta_app, APP),
        (service.set_meta_app_secret, {"app_id": "1000000001", "app_secret": SECRET}),
        (service.set_meta_app_verify_token, {"app_id": "1000000001", "verify_token": VERIFY}),
        (service.reencrypt_credentials, {}),
    ],
)
@pytest.mark.parametrize("actor", ["", "  ", "k" * 65, None])
def test_every_write_needs_an_actor(operation, arguments, actor):
    # No connection at all: the refusal comes before anything would use one.
    with pytest.raises(service.Refused, match="actor"):
        operation(None, actor=actor, **arguments)


@pytest.mark.parametrize(
    ("operation", "arguments"),
    [
        (service.create_meta_app, {**APP, "app_secret": "demo secret"}),
        (service.create_meta_app, {**APP, "verify_token": ""}),
        (service.set_meta_app_secret, {"app_id": "1000000001", "app_secret": "demo\x00"}),
        (service.set_meta_app_verify_token, {"app_id": "1000000001", "verify_token": "x" * 2020}),
    ],
)
def test_a_refused_credential_never_reaches_the_vault(operation, arguments):
    with patch.object(vault, "encrypt") as encrypt, keys():
        with pytest.raises(service.Refused):
            operation(None, actor=ACTOR, **arguments)

    encrypt.assert_not_called()


def test_re_encrypting_without_a_previous_key_is_refused_saying_what_to_do():
    with keys(NEW, ""), patch.object(vault, "reencrypt") as reencrypt:
        with pytest.raises(service.Refused) as refused:
            service.reencrypt_credentials(None, actor=ACTOR)

    message = str(refused.value)
    assert "CHATBOT_SECRETS_KEY_PREVIOUS" in message
    assert "container" in message
    reencrypt.assert_not_called()


def test_a_malformed_previous_key_is_the_vaults_error_not_a_refusal():
    with keys(NEW, "not*base64"):
        with pytest.raises(vault.KeyConfigError):
            service.reencrypt_credentials(None, actor=ACTOR)


# --- the module's place in the app


def test_only_the_cli_uses_the_service():
    """CHAT-010's command line, CHAT-011's demo seed and CHAT-091's acceptance seed are the callers,
    and CHAT-043's workbench accounts, CHAT-071's assignment switch, CHAT-073's channel templates and
    CHAT-094's CRM link take its checks and its refusal, as CHAT-184's integrations, CHAT-186's capabilities
    and CHAT-203's packs and CHAT-206's acceptance run do, and CHAT-226's content handover and CHAT-227's
    publishing and restoring, and CHAT-239's contact commands; elsewhere a comment may name it, no import may."""
    imports = re.compile(
        r"^\s*(from\s+app\.tenancy\s+import\s.*\bservice\b|(from|import)\s+app\.tenancy\.service\b)",
        re.MULTILINE,
    )
    users = [
        path.relative_to(BACKEND).as_posix()
        for path in (BACKEND / "app").rglob("*.py")
        if imports.search(path.read_text(encoding="utf-8"))
    ]
    assert sorted(users) == [
        "app/content/publish.py",
        "app/content/service.py",
        "app/integrations/acceptance_run.py",
        "app/integrations/capabilities.py",
        "app/integrations/channel_identity.py",
        "app/integrations/contact_admin.py",
        "app/integrations/pack_service.py",
        "app/integrations/service.py",
        "app/tenancy/cli.py",
        "app/tenancy/seed_acceptance.py",
        "app/tenancy/seed_demo.py",
        "app/workbench/accounts.py",
        "app/workbench/crm_link.py",
        "app/workbench/switch.py",
        "app/workbench/templates.py",
    ]


def test_config_change_is_only_ever_inserted_into():
    source = Path(service.__file__).read_text(encoding="utf-8")

    assert "CONFIG_CHANGE.insert(" in source
    assert "CONFIG_CHANGE.update(" not in source
    assert "CONFIG_CHANGE.delete(" not in source
    assert not re.search(r"(?i)\b(update|delete\s+from)\s+`?config_change\b", source)


# --- against the migrated database


def _migrated(url, monkeypatch, env):
    at_head(monkeypatch, url, env)
    # The suite runs as demo; whatever the database is, the process says demo.
    monkeypatch.setenv("CHATBOT_ENV", "demo")
    return url


@pytest.fixture
def migrated(mysql_url, monkeypatch):
    return _migrated(mysql_url, monkeypatch, "demo")


@pytest.fixture
def engine(migrated):
    engine = db.engine_from_url(migrated, feature="the service tests")
    yield engine
    engine.dispose()


def _engine(url):
    return db.engine_from_url(url, feature="the service tests")


def _run(engine, operation, **arguments):
    """One operation in a transaction of its own, committed."""
    with engine.begin() as connection:
        return operation(connection, **arguments)


def _rows(url, sql, params=()) -> list[dict]:
    """Read on a connection of its own, as anyone else would see the database."""
    conn = raw(url)
    try:
        with conn.cursor(pymysql.cursors.DictCursor) as cursor:
            cursor.execute(sql, params)
            return list(cursor.fetchall())
    finally:
        conn.close()


def _execute(url, sql, params=()):
    conn = raw(url)
    try:
        with conn.cursor() as cursor:
            cursor.execute(sql, params)
    finally:
        conn.close()


def _tenants(url):
    return _rows(url, "SELECT * FROM tenant ORDER BY id")


def _apps(url):
    return _rows(url, "SELECT * FROM meta_app ORDER BY id")


def _records(url) -> list[dict]:
    rows = _rows(url, "SELECT * FROM config_change ORDER BY id")
    for row in rows:
        row["changes"] = json.loads(row["changes"])
    return rows


def _everything(url):
    return {"tenant": _tenants(url), "meta_app": _apps(url), "config_change": _records(url)}


def _seed_tenant(url, slug="acuven", **overrides) -> int:
    conn = raw(url)
    try:
        return insert(conn, "tenant", tenant_row(slug, **overrides))
    finally:
        conn.close()


def _sealed(plaintext, key=NEW, column="app_secret_enc", table="meta_app") -> bytes:
    with keys(key):
        return vault.encrypt(plaintext, table=table, column=column)


def _seed_app(url, app_id="1000000001", key=NEW, suffix="") -> int:
    conn = raw(url)
    try:
        return insert(
            conn,
            "meta_app",
            meta_app_row(
                app_id,
                app_secret_enc=_sealed(SECRET + suffix, key, "app_secret_enc"),
                verify_token_enc=_sealed(VERIFY + suffix, key, "verify_token_enc"),
            ),
        )
    finally:
        conn.close()


def _opened(data, column):
    with keys(NEW, OLD):
        return vault.decrypt(data, table="meta_app", column=column)


def _just_now() -> tuple[datetime, datetime]:
    return datetime.now() - timedelta(seconds=1), datetime.now() + timedelta(seconds=1)


@contextmanager
def _statements(engine):
    """The SQL the engine sends, as sent."""
    sent = []

    def capture(conn, cursor, statement, parameters, context, executemany):
        sent.append(statement)

    sa.event.listen(engine, "before_cursor_execute", capture)
    try:
        yield sent
    finally:
        sa.event.remove(engine, "before_cursor_execute", capture)


# --- creating a tenant


@pytest.mark.integration
def test_a_tenant_is_created_active_and_recorded_with_every_column_it_wrote(engine, migrated):
    started = datetime.now() - timedelta(seconds=1)

    outcome = _run(
        engine,
        service.create_tenant,
        actor=" kelvin ",
        slug="acuven",
        name="  Acuven Tech \n",
        kind="internal",
        default_handover="phone_app",
    )

    finished = datetime.now()
    [row] = _tenants(migrated)
    assert outcome == service.Outcome(row["id"], True)
    assert {key: row[key] for key in TENANT_COLUMNS} == {
        "slug": "acuven",
        "name": "Acuven Tech",
        "kind": "internal",
        "status": "active",
        "default_handover": "phone_app",
        "retention_months": 12,
    }
    # The process's local time, to the millisecond, as the audit rows are.
    assert started <= row["created_at"] == row["updated_at"] <= finished
    assert row["created_at"].microsecond % 1000 == 0
    [record] = _records(migrated)
    assert record == {
        "id": record["id"],
        "tenant_id": row["id"],
        "actor": "kelvin",
        "action": "tenant.create",
        "target_type": "tenant",
        "target_id": row["id"],
        "changes": {
            "slug": {"from": None, "to": "acuven"},
            "name": {"from": None, "to": "Acuven Tech"},
            "kind": {"from": None, "to": "internal"},
            "status": {"from": None, "to": "active"},
            "default_handover": {"from": None, "to": "phone_app"},
            "retention_months": {"from": None, "to": 12},
        },
        "created_at": row["created_at"],
    }


@pytest.mark.integration
def test_the_status_and_retention_are_written_not_left_to_the_columns_defaults(engine):
    with _statements(engine) as sent:
        _run(engine, service.create_tenant, actor=ACTOR, **TENANT)

    [statement] = [s for s in sent if s.lstrip().upper().startswith("INSERT INTO TENANT")]
    for column in (*TENANT_COLUMNS, "created_at", "updated_at"):
        assert re.search(rf"\b{column}\b", statement), column


@pytest.mark.integration
def test_a_retention_can_be_given(engine, migrated):
    _run(engine, service.create_tenant, actor=ACTOR, retention_months=36, **TENANT)

    assert _tenants(migrated)[0]["retention_months"] == 36
    assert _records(migrated)[0]["changes"]["retention_months"] == {"from": None, "to": 36}


@pytest.mark.integration
def test_a_slug_already_taken_is_refused_and_the_transaction_goes_on(engine, migrated):
    _seed_tenant(migrated, "acuven")

    with engine.begin() as connection:
        second = service.create_tenant(connection, actor=ACTOR, **{**TENANT, "slug": "second"})
        with pytest.raises(service.AlreadyExists, match="acuven") as refused:
            service.create_tenant(connection, actor=ACTOR, **{**TENANT, "name": "Another"})

    assert not isinstance(refused.value, sa.exc.DBAPIError)
    assert refused.value.__cause__ is None and refused.value.__suppress_context__
    assert "Duplicate entry" not in str(refused.value)
    # The caller's transaction was not spoilt: what it wrote before is kept, and committed.
    assert [row["slug"] for row in _tenants(migrated)] == ["acuven", "second"]
    assert [(r["action"], r["target_id"]) for r in _records(migrated)] == [("tenant.create", second.id)]


@pytest.mark.integration
@pytest.mark.parametrize(
    "arguments",
    [
        {"slug": "Acuven"},
        {"name": " "},
        {"kind": "reseller"},
        {"default_handover": "email"},
        {"default_handover": "crm_inbox"},
        {"retention_months": 0},
    ],
)
def test_a_refused_tenant_writes_nothing(engine, migrated, arguments):
    before = _everything(migrated)

    with pytest.raises(service.Refused):
        _run(engine, service.create_tenant, actor=ACTOR, **{**TENANT, **arguments})

    assert _everything(migrated) == before


# --- the demo tenant rule


@pytest.mark.integration
def test_a_demo_tenant_is_created_in_the_demo_instance(engine, migrated, monkeypatch):
    # The database's record decides, not the process: here they disagree.
    monkeypatch.setenv("CHATBOT_ENV", "production")
    with patch.object(settings, "chatbot_env", "production"):
        outcome = _run(engine, service.create_tenant, actor=ACTOR, **{**TENANT, "kind": "demo"})

    assert outcome.changed
    assert _tenants(migrated)[0]["kind"] == "demo"


@pytest.mark.integration
def test_a_demo_tenant_is_refused_in_the_production_instance(mysql_url, monkeypatch):
    url = _migrated(mysql_url, monkeypatch, "production")
    engine = _engine(url)
    try:
        # CHATBOT_ENV (and so settings) say demo: the database's record still says production.
        with pytest.raises(service.Refused, match="production") as refused:
            _run(engine, service.create_tenant, actor=ACTOR, **{**TENANT, "kind": "demo"})
        # Every other kind is created there.
        _run(engine, service.create_tenant, actor=ACTOR, **{**TENANT, "kind": "customer"})
    finally:
        engine.dispose()

    assert "demo" in str(refused.value)
    assert [row["kind"] for row in _tenants(url)] == ["customer"]
    assert len(_records(url)) == 1


@pytest.mark.integration
@pytest.mark.parametrize("missing", ["DELETE FROM chatbot_instance", "DROP TABLE chatbot_instance"])
def test_a_demo_tenant_is_refused_without_an_instance_record(engine, migrated, missing):
    _execute(migrated, missing)

    with pytest.raises(service.Refused, match="chatbot_instance"):
        _run(engine, service.create_tenant, actor=ACTOR, **{**TENANT, "kind": "demo"})

    assert _tenants(migrated) == [] and _records(migrated) == []


# --- changing a tenant


@pytest.mark.integration
@pytest.mark.parametrize(("start", "to"), list(itertools.permutations(service.TENANT_STATUSES, 2)))
def test_any_status_can_become_any_other(engine, migrated, start, to):
    tenant = _seed_tenant(migrated, status=start)
    started, finished = _just_now()

    outcome = _run(engine, service.set_tenant_status, actor=ACTOR, slug="acuven", status=to)

    assert outcome == service.Outcome(tenant, True)
    [row] = _tenants(migrated)
    assert row["status"] == to
    assert row["created_at"] == STORED_MOMENT
    assert started <= row["updated_at"] <= finished
    [record] = _records(migrated)
    assert {key: record[key] for key in ("tenant_id", "actor", "action", "target_type", "target_id", "changes")} == {
        "tenant_id": tenant,
        "actor": ACTOR,
        "action": "tenant.set_status",
        "target_type": "tenant",
        "target_id": tenant,
        "changes": {"status": {"from": start, "to": to}},
    }
    assert record["created_at"] == row["updated_at"]


TENANT_CHANGES = [
    (service.set_tenant_status, "status", "suspended", "tenant.set_status"),
    (service.set_tenant_default_handover, "default_handover", "phone_app", "tenant.set_default_handover"),
    (service.set_tenant_retention_months, "retention_months", 24, "tenant.set_retention_months"),
]


@pytest.mark.integration
@pytest.mark.parametrize(("operation", "column", "value", "action"), TENANT_CHANGES)
def test_each_tenant_change_records_only_what_changed(engine, migrated, operation, column, value, action):
    tenant = _seed_tenant(migrated)
    before = _tenants(migrated)[0]

    outcome = _run(engine, operation, actor=ACTOR, slug="acuven", **{column: value})

    after = _tenants(migrated)[0]
    assert outcome == service.Outcome(tenant, True)
    assert {key for key in after if after[key] != before[key]} == {column, "updated_at"}
    [record] = _records(migrated)
    assert (record["action"], record["tenant_id"], record["target_id"]) == (action, tenant, tenant)
    assert record["changes"] == {column: {"from": before[column], "to": value}}


@pytest.mark.integration
@pytest.mark.parametrize(("operation", "column", "value", "action"), TENANT_CHANGES)
def test_setting_what_is_already_there_changes_and_records_nothing(engine, migrated, operation, column, value, action):
    tenant = _seed_tenant(migrated, **{column: value})
    before = _everything(migrated)

    outcome = _run(engine, operation, actor=ACTOR, slug="acuven", **{column: value})

    assert outcome == service.Outcome(tenant, False)
    assert _everything(migrated) == before


@pytest.mark.integration
@pytest.mark.parametrize("status", ["suspended", "closed"])
def test_a_tenants_status_does_not_stop_its_configuration(engine, migrated, status):
    _seed_tenant(migrated, status=status)

    for operation, column, value, _action in TENANT_CHANGES[1:]:
        assert _run(engine, operation, actor=ACTOR, slug="acuven", **{column: value}).changed

    assert len(_records(migrated)) == 2


@pytest.mark.integration
@pytest.mark.parametrize(("operation", "column", "value", "action"), TENANT_CHANGES)
def test_a_tenant_that_is_not_there_is_not_found(engine, migrated, operation, column, value, action):
    _seed_tenant(migrated)

    with pytest.raises(service.NotFound, match="nobody"):
        _run(engine, operation, actor=ACTOR, slug="nobody", **{column: value})

    assert _records(migrated) == []


@pytest.mark.integration
@pytest.mark.parametrize(
    ("operation", "arguments"),
    [
        (service.set_tenant_status, {"status": "deleted"}),
        (service.set_tenant_default_handover, {"default_handover": "email"}),
        (service.set_tenant_default_handover, {"default_handover": "crm_inbox"}),
        (service.set_tenant_retention_months, {"retention_months": 65536}),
    ],
)
def test_a_refused_change_writes_nothing(engine, migrated, operation, arguments):
    _seed_tenant(migrated)
    before = _everything(migrated)

    with pytest.raises(service.Refused):
        _run(engine, operation, actor=ACTOR, slug="acuven", **arguments)

    assert _everything(migrated) == before


# --- the default handover and the channels that follow it (R-9.32, D-24)


def _seed_channel(url, tenant, phone_number_id, **overrides) -> int:
    """A WhatsApp channel of the tenant's, on a Meta App of its own, written directly."""
    conn = raw(url)
    try:
        app = insert(conn, "meta_app", meta_app_row(f"10000{phone_number_id}"))
        return insert(conn, "channel", channel_row(tenant, app, phone_number_id, **overrides))
    finally:
        conn.close()


def _set_default(engine, default_handover):
    return _run(engine, service.set_tenant_default_handover, actor=ACTOR, slug="acuven", default_handover=default_handover)


@pytest.mark.integration
@pytest.mark.parametrize("default_handover", ["phone_app"])
def test_the_default_does_not_leave_the_workbench_while_a_channel_following_it_assigns(engine, migrated, default_handover):
    tenant = _seed_tenant(migrated, default_handover="workbench")
    _seed_channel(migrated, tenant, "3000000001")
    _seed_channel(migrated, tenant, "3000000002", assignment_enabled=1)
    before = _everything(migrated)
    channels = _rows(migrated, "SELECT * FROM channel ORDER BY id")

    with pytest.raises(service.Refused, match="3000000002.*follows the default.*assignment disable") as refused:
        _set_default(engine, default_handover)

    assert "3000000001" not in str(refused.value)
    assert _everything(migrated) == before
    assert _rows(migrated, "SELECT * FROM channel ORDER BY id") == channels


@pytest.mark.integration
def test_a_channel_on_the_workbench_by_its_own_setting_does_not_hold_the_default(engine, migrated):
    tenant = _seed_tenant(migrated, default_handover="workbench")
    _seed_channel(migrated, tenant, "3000000001", handover="workbench", assignment_enabled=1)
    # Another tenant's channel that assigns is not this tenant's.
    other = _seed_tenant(migrated, slug="beta", default_handover="workbench")
    _seed_channel(migrated, other, "3000000002", assignment_enabled=1)

    assert _set_default(engine, "phone_app").changed

    assert _tenants(migrated)[0]["default_handover"] == "phone_app"
    [record] = _records(migrated)
    assert record["changes"] == {"default_handover": {"from": "workbench", "to": "phone_app"}}


@pytest.mark.integration
def test_the_default_moves_freely_when_no_channel_following_it_assigns(engine, migrated):
    tenant = _seed_tenant(migrated, default_handover="workbench")
    _seed_channel(migrated, tenant, "3000000001")

    assert _set_default(engine, "phone_app").changed
    assert _set_default(engine, "workbench").changed
    # The same default again is no change, and nothing is judged.
    assert not _set_default(engine, "workbench").changed
    assert len(_records(migrated)) == 2


@pytest.mark.integration
def test_the_default_becomes_the_workbench_only_for_whatsapp_channels_following_it(engine, migrated):
    # Every channel in the database is WhatsApp's (its CHECK): the kind is judged by `workbench_allowed`.
    tenant = _seed_tenant(migrated, default_handover="phone_app")
    _seed_channel(migrated, tenant, "3000000001")
    before = _everything(migrated)

    with patch.object(service, "workbench_allowed", return_value=False) as allowed:
        with pytest.raises(service.Refused, match="3000000001.*only a whatsapp channel"):
            _set_default(engine, "workbench")
        assert _everything(migrated) == before
        allowed.assert_called_once_with("whatsapp")
        # Another default is not judged by it: written straight in on the workbench, it moves off it.
        _execute(migrated, "UPDATE tenant SET default_handover = 'workbench' WHERE id = %s", (tenant,))
        assert _set_default(engine, "phone_app").changed

    assert _set_default(engine, "workbench").changed


@pytest.mark.integration
def test_the_channels_following_the_default_are_read_under_a_lock_after_the_tenants(engine, migrated):
    tenant = _seed_tenant(migrated, default_handover="workbench")
    _seed_channel(migrated, tenant, "3000000001")

    with _statements(engine) as sent:
        _set_default(engine, "phone_app")

    reads = [s for s in sent if s.lstrip().upper().startswith("SELECT")]
    tenant_lock = next(i for i, s in enumerate(reads) if "FROM tenant" in s and s.rstrip().upper().endswith("FOR UPDATE"))
    channel_read = next(i for i, s in enumerate(reads) if "FROM channel" in s)
    assert tenant_lock < channel_read
    assert reads[channel_read].rstrip().upper().endswith(("FOR SHARE", "LOCK IN SHARE MODE"))


@pytest.mark.integration
def test_the_row_is_read_under_a_lock_before_it_changes(engine, migrated):
    _seed_tenant(migrated)

    with _statements(engine) as sent:
        _run(engine, service.set_tenant_status, actor=ACTOR, slug="acuven", status="closed")

    reads = [index for index, s in enumerate(sent) if s.lstrip().upper().startswith("SELECT")]
    writes = [index for index, s in enumerate(sent) if s.lstrip().upper().startswith("UPDATE TENANT")]
    assert len(writes) == 1
    assert any(index < writes[0] and sent[index].rstrip().upper().endswith("FOR UPDATE") for index in reads)


@pytest.mark.integration
def test_the_change_compares_with_the_row_as_it_is_not_the_callers_earlier_snapshot(engine, migrated):
    _seed_tenant(migrated)

    with engine.begin() as connection:
        # REPEATABLE READ: from this read on, a plain read in this transaction sees "active".
        assert connection.execute(sa.text("SELECT status FROM tenant")).scalar_one() == "active"
        _execute(migrated, "UPDATE tenant SET status = 'suspended'")
        assert connection.execute(sa.text("SELECT status FROM tenant")).scalar_one() == "active"

        unchanged = service.set_tenant_status(connection, actor=ACTOR, slug="acuven", status="suspended")
        closed = service.set_tenant_status(connection, actor=ACTOR, slug="acuven", status="closed")

    assert unchanged.changed is False and closed.changed is True
    [record] = _records(migrated)
    assert record["changes"] == {"status": {"from": "suspended", "to": "closed"}}


# --- Meta Apps


@pytest.mark.integration
def test_a_meta_app_is_created_with_its_credentials_encrypted(engine, migrated, caplog):
    caplog.set_level(logging.DEBUG, logger="app")
    started, finished = _just_now()

    with keys():
        outcome = _run(engine, service.create_meta_app, actor=ACTOR, **{**APP, "name": " Acuven Connect "})

    [row] = _apps(migrated)
    assert outcome == service.Outcome(row["id"], True)
    assert (row["app_id"], row["name"]) == ("1000000001", "Acuven Connect")
    assert started <= row["created_at"] == row["updated_at"] <= finished
    # The raw bytes carry no plaintext; the vault opens them, with the current key, to the original.
    for column, plaintext in (("app_secret_enc", SECRET), ("verify_token_enc", VERIFY)):
        stored = bytes(row[column])
        assert plaintext.encode() not in stored
        opened = _opened(stored, column)
        assert (opened.plaintext, opened.key) == (plaintext, vault.CURRENT)
    [record] = _records(migrated)
    assert record == {
        "id": record["id"],
        "tenant_id": None,
        "actor": ACTOR,
        "action": "meta_app.create",
        "target_type": "meta_app",
        "target_id": row["id"],
        "changes": {
            "app_id": {"from": None, "to": "1000000001"},
            "name": {"from": None, "to": "Acuven Connect"},
            "app_secret_enc": "changed",
            "verify_token_enc": "changed",
        },
        "created_at": row["created_at"],
    }
    shown = repr(outcome) + json.dumps(record["changes"]) + caplog.text
    assert SECRET not in shown and VERIFY not in shown


@pytest.mark.integration
def test_an_app_id_already_taken_is_refused(engine, migrated):
    _seed_app(migrated)
    before = _everything(migrated)

    with keys(), pytest.raises(service.AlreadyExists, match="1000000001") as refused:
        _run(engine, service.create_meta_app, actor=ACTOR, **APP)

    assert refused.value.__cause__ is None and refused.value.__suppress_context__
    assert SECRET not in str(refused.value)
    assert _everything(migrated) == before


@pytest.mark.integration
def test_without_a_key_the_vaults_own_error_comes_through_and_nothing_is_written(engine, migrated):
    _seed_app(migrated)
    before = _everything(migrated)

    with keys(""):
        with pytest.raises(vault.KeyConfigError):
            _run(engine, service.create_meta_app, actor=ACTOR, **{**APP, "app_id": "1000000002"})
        with pytest.raises(vault.KeyConfigError):
            _run(engine, service.set_meta_app_secret, actor=ACTOR, app_id="1000000001", app_secret="demo-new")

    assert _everything(migrated) == before


CREDENTIALS = [
    (service.set_meta_app_secret, "app_secret", "app_secret_enc", "verify_token_enc", "meta_app.set_app_secret"),
    (service.set_meta_app_verify_token, "verify_token", "verify_token_enc", "app_secret_enc", "meta_app.set_verify_token"),
]


@pytest.mark.integration
@pytest.mark.parametrize(("operation", "argument", "column", "other", "action"), CREDENTIALS)
def test_a_credential_is_replaced_and_recorded_as_changed(engine, migrated, operation, argument, column, other, action):
    app = _seed_app(migrated)
    [before] = _apps(migrated)
    started, finished = _just_now()

    with keys():
        outcome = _run(engine, operation, actor=ACTOR, app_id="1000000001", **{argument: "demo-new"})

    [after] = _apps(migrated)
    assert outcome == service.Outcome(app, True)
    assert _opened(after[column], column).plaintext == "demo-new"
    assert after[other] == before[other]
    assert after["created_at"] == STORED_MOMENT
    assert started <= after["updated_at"] <= finished
    [record] = _records(migrated)
    assert (record["tenant_id"], record["action"], record["target_type"], record["target_id"]) == (
        None, action, "meta_app", app,
    )
    assert record["changes"] == {column: "changed"}


@pytest.mark.integration
@pytest.mark.parametrize(("operation", "argument", "column", "other", "action"), CREDENTIALS)
def test_the_same_credential_again_still_counts_as_a_change(engine, migrated, operation, argument, column, other, action):
    """Not decrypted to compare: a replaced credential is always a change."""
    _seed_app(migrated)
    [before] = _apps(migrated)
    same = _opened(before[column], column).plaintext

    with keys():
        outcome = _run(engine, operation, actor=ACTOR, app_id="1000000001", **{argument: same})

    [after] = _apps(migrated)
    assert outcome.changed
    assert after[column] != before[column]
    assert [record["changes"] for record in _records(migrated)] == [{column: "changed"}]


@pytest.mark.integration
@pytest.mark.parametrize(("operation", "argument", "column", "other", "action"), CREDENTIALS)
def test_a_meta_app_that_is_not_there_is_not_found(engine, migrated, operation, argument, column, other, action):
    _seed_app(migrated)
    before = _everything(migrated)

    with keys(), pytest.raises(service.NotFound, match="1000000009"):
        _run(engine, operation, actor=ACTOR, app_id="1000000009", **{argument: "demo-new"})

    assert _everything(migrated) == before


# --- re-encrypting


@pytest.mark.integration
def test_re_encrypting_is_recorded_once_against_the_instance(engine, migrated):
    _seed_app(migrated, "1000000001", key=OLD)
    _seed_app(migrated, "1000000002", key=NEW, suffix="-2")
    before = _apps(migrated)

    with keys(NEW, OLD):
        result = _run(engine, service.reencrypt_credentials, actor=ACTOR)

    assert result == service.Reencrypted(
        {
            "meta_app.app_secret_enc": vault.Tally(reencrypted=1, current=1),
            "meta_app.verify_token_enc": vault.Tally(reencrypted=1, current=1),
            "channel.business_token_enc": vault.Tally(reencrypted=0, current=0),
            # Migrations 0016's and 0020's: no row has one.
            **{name: vault.Tally() for name in BUSINESS_ENC_COLUMNS},
        },
        True,
    )
    after = _apps(migrated)
    assert _opened(after[0]["app_secret_enc"], "app_secret_enc").key == vault.CURRENT
    # Only the key moved, not the credential: updated_at is kept (CHAT-008's rule).
    assert [row["updated_at"] for row in after] == [row["updated_at"] for row in before]
    [record] = _records(migrated)
    assert {key: record[key] for key in ("tenant_id", "actor", "action", "target_type", "target_id", "changes")} == {
        "tenant_id": None,
        "actor": ACTOR,
        "action": "chatbot_instance.reencrypt",
        "target_type": "chatbot_instance",
        "target_id": 1,
        # The channel's column had no row to move, so it is not listed.
        "changes": {"meta_app.app_secret_enc": "changed", "meta_app.verify_token_enc": "changed"},
    }


@pytest.mark.integration
def test_re_encrypting_with_nothing_to_move_records_nothing(engine, migrated):
    _seed_app(migrated, key=NEW)
    before = _everything(migrated)

    with keys(NEW, OLD):
        result = _run(engine, service.reencrypt_credentials, actor=ACTOR)

    assert result.changed is False
    assert {tally.reencrypted for tally in result.columns.values()} == {0}
    assert _everything(migrated) == before


@pytest.mark.integration
def test_re_encrypting_a_row_no_key_opens_is_the_vaults_error(engine, migrated):
    _seed_app(migrated, "1000000001", key=OLD)
    _seed_app(migrated, "1000000002", key=OTHER)
    before = _everything(migrated)

    with keys(NEW, OLD), pytest.raises(vault.UnreadableRow):
        _run(engine, service.reencrypt_credentials, actor=ACTOR)

    assert _everything(migrated) == before


# --- the caller's transaction


def _tenant_seeded(url):
    _seed_tenant(url)


def _app_seeded(url):
    _seed_app(url)


def _app_on_the_old_key(url):
    _seed_app(url, key=OLD)


TRANSACTIONAL = [
    pytest.param(None, service.create_tenant, TENANT, id="create_tenant"),
    pytest.param(_tenant_seeded, service.set_tenant_status, {"slug": "acuven", "status": "closed"}, id="set_status"),
    pytest.param(
        _tenant_seeded,
        service.set_tenant_default_handover,
        {"slug": "acuven", "default_handover": "phone_app"},
        id="set_default_handover",
    ),
    pytest.param(
        _tenant_seeded,
        service.set_tenant_retention_months,
        {"slug": "acuven", "retention_months": 3},
        id="set_retention_months",
    ),
    pytest.param(None, service.create_meta_app, APP, id="create_meta_app"),
    pytest.param(
        _app_seeded, service.set_meta_app_secret, {"app_id": "1000000001", "app_secret": "demo-new"}, id="set_app_secret"
    ),
    pytest.param(
        _app_seeded,
        service.set_meta_app_verify_token,
        {"app_id": "1000000001", "verify_token": "demo-new"},
        id="set_verify_token",
    ),
    pytest.param(_app_on_the_old_key, service.reencrypt_credentials, {}, id="reencrypt"),
]


@pytest.mark.integration
@pytest.mark.parametrize(("seed", "operation", "arguments"), TRANSACTIONAL)
@pytest.mark.parametrize("ending", ["commit", "rollback"])
def test_the_change_and_its_record_are_the_callers_to_commit(engine, migrated, seed, operation, arguments, ending):
    if seed:
        seed(migrated)
    before = _everything(migrated)

    with keys(NEW, OLD), engine.connect() as connection:
        assert operation(connection, actor=ACTOR, **arguments)
        # Not committed here: another connection sees neither the change nor its record.
        assert _everything(migrated) == before
        getattr(connection, ending)()

    after = _everything(migrated)
    if ending == "rollback":
        assert after == before
    else:
        assert len(after["config_change"]) == len(before["config_change"]) + 1
        assert after["tenant"] != before["tenant"] or after["meta_app"] != before["meta_app"]


# --- reading


@pytest.mark.integration
def test_credentials_are_counted_by_the_key_that_opens_them(engine, migrated):
    _seed_app(migrated, "1000000001", key=NEW)
    _seed_app(migrated, "1000000002", key=OLD)
    _seed_app(migrated, "1000000003", key=OTHER)
    before = _everything(migrated)

    with keys(NEW, OLD), engine.begin() as connection:
        both = service.check_credentials(connection)
    with keys(NEW), engine.begin() as connection:
        current_only = service.check_credentials(connection)

    for column in ("meta_app.app_secret_enc", "meta_app.verify_token_enc"):
        assert both[column] == service.KeyCount(current=1, previous=1, unreadable=1)
        assert current_only[column] == service.KeyCount(current=1, previous=0, unreadable=2)
    for column in ("channel.business_token_enc", *BUSINESS_ENC_COLUMNS):
        assert both[column] == service.KeyCount(), column
    shown = repr(both) + repr(current_only)
    assert SECRET not in shown and VERIFY not in shown
    assert _everything(migrated) == before


def _seed_business_keys(url) -> None:
    """A web chat channel with no identity key and one with both; a shop's key in use and one revoked."""
    conn = raw(url)
    try:
        tenant = insert(conn, "tenant", tenant_row("acuven"))
        bot = insert(conn, "bot", bot_row(tenant))
        insert(conn, "channel", webchat_row(tenant, bot, "ws_no-keys"))
        insert(
            conn,
            "channel",
            webchat_row(
                tenant,
                bot,
                "ws_two-keys",
                identity_key_enc=_sealed("demo-identity-new", NEW, "identity_key_enc", "channel"),
                identity_key_previous_enc=_sealed("demo-identity-old", OLD, "identity_key_previous_enc", "channel"),
            ),
        )
        shop = insert(conn, "integration", integration_row(tenant))
        insert(conn, "integration_key", key_row(shop, 1, status="revoked", secret_enc=None))
        insert(conn, "integration_key", key_row(shop, 2, secret_enc=_sealed("demo-signing", OTHER, "secret_enc", "integration_key")))
    finally:
        conn.close()


@pytest.mark.integration
def test_the_business_keys_are_counted_and_empty_ones_skipped(engine, migrated):
    _seed_business_keys(migrated)

    with keys(NEW, OLD), engine.begin() as connection:
        found = service.check_credentials(connection)

    assert {name: found[name] for name in BUSINESS_ENC_COLUMNS} == {
        "channel.identity_key_enc": service.KeyCount(current=1),
        "channel.identity_key_previous_enc": service.KeyCount(previous=1),
        # The revoked key has no ciphertext, so it is not counted at all.
        "integration_key.secret_enc": service.KeyCount(unreadable=1),
        # No contact is kept.
        "action_contact.contact_enc": service.KeyCount(),
    }


@pytest.mark.integration
def test_checking_credentials_without_a_key_is_the_vaults_error(engine):
    with keys(""), engine.begin() as connection:
        with pytest.raises(vault.KeyConfigError):
            service.check_credentials(connection)


@pytest.mark.integration
def test_tenants_are_listed_and_found_by_slug(engine, migrated):
    for slug in ("acuven", "beta"):
        _run(engine, service.create_tenant, actor=ACTOR, **{**TENANT, "slug": slug})

    with engine.connect() as connection:
        listed = service.list_tenants(connection)
        found = service.get_tenant(connection, "beta")
        with pytest.raises(service.NotFound, match="nobody"):
            service.get_tenant(connection, "nobody")

    assert [tenant.slug for tenant in listed] == ["acuven", "beta"]
    assert found == listed[1]
    assert (found.name, found.kind, found.status, found.retention_months) == ("Acuven", "internal", "active", 12)


@pytest.mark.integration
def test_meta_apps_are_listed_without_their_credentials(engine, migrated):
    with keys():
        _run(engine, service.create_meta_app, actor=ACTOR, **APP)
    [row] = _apps(migrated)

    with engine.connect() as connection:
        [app] = service.list_meta_apps(connection)

    assert app == service.MetaAppView(
        id=row["id"],
        app_id="1000000001",
        name="Acuven Connect",
        has_app_secret=True,
        has_verify_token=True,
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )
    shown = repr(app)
    for column in ("app_secret_enc", "verify_token_enc"):
        assert repr(bytes(row[column])) not in shown and bytes(row[column]).hex() not in shown


@pytest.mark.integration
def test_recent_changes_are_a_tenants_or_those_of_no_tenant_newest_first(engine, migrated):
    _run(engine, service.create_tenant, actor=ACTOR, **TENANT)
    _run(engine, service.create_tenant, actor=ACTOR, **{**TENANT, "slug": "beta"})
    for retention in (6, 9):
        _run(engine, service.set_tenant_retention_months, actor=ACTOR, slug="acuven", retention_months=retention)
    with keys():
        _run(engine, service.create_meta_app, actor=ACTOR, **APP)

    with engine.connect() as connection:
        acuven = service.recent_changes(connection, slug="acuven")
        latest = service.recent_changes(connection, slug="acuven", limit=2)
        beta = service.recent_changes(connection, slug="beta")
        nobody = service.recent_changes(connection)
        with pytest.raises(service.NotFound):
            service.recent_changes(connection, slug="nobody")
        with pytest.raises(service.Refused, match="500"):
            service.recent_changes(connection, limit=501)

    assert [change.action for change in acuven] == [
        "tenant.set_retention_months",
        "tenant.set_retention_months",
        "tenant.create",
    ]
    assert [change.id for change in acuven] == sorted((change.id for change in acuven), reverse=True)
    assert acuven[0].changes == {"retention_months": {"from": 6, "to": 9}}
    assert latest == acuven[:2]
    assert [change.action for change in beta] == ["tenant.create"]
    assert [(change.action, change.tenant_id) for change in nobody] == [("meta_app.create", None)]


@pytest.mark.integration
def test_recent_changes_default_to_the_latest_50(engine, migrated):
    _seed_tenant(migrated)
    for months in range(1, 53):
        _run(engine, service.set_tenant_retention_months, actor=ACTOR, slug="acuven", retention_months=months)

    with engine.connect() as connection:
        listed = service.recent_changes(connection, slug="acuven")

    assert len(listed) == 50
    assert listed[0].changes == {"retention_months": {"from": 51, "to": 52}}
