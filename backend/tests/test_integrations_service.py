"""Integrations, their keys and their manifest (CHAT-TASK-184, 185): what is judged before the database is touched.

DESIGN_INTEGRATION.md 3.2 (I-1, I-4 to I-7) and 15.7. Everything that writes
is in test_integrations_service_db.py, against the migrated database. The keys
are made from one repeated byte, so no file carries anything like a real one.
"""
import base64
import inspect
import json
import logging
import re
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

import pymysql
import pytest
import sqlalchemy as sa

from app.config import settings
from app.integrations import client
from app.integrations import manifest as manifests
from app.integrations import service as integrations
from app.tenancy import service, vault

KEY = base64.b64encode(bytes([2]) * 32).decode()
ACTOR = "kelvin"
SECRET = "orange-river-paper-window"
CREATE = {
    "slug": "acuven",
    "kind": "shop",
    "name": "Example shop",
    "base_url": "https://shop.example.com",
    "tenant_ref": "tenant-apple",
}
NAMED = {"slug": "acuven", "kind": "shop"}


@contextmanager
def keys(current: str = KEY):
    with patch.multiple(settings, chatbot_secrets_key=current, chatbot_secrets_key_previous=""):
        yield


@contextmanager
def instance(demo: bool):
    with patch.object(integrations, "_is_demo_instance", return_value=demo):
        yield


# --- the checks


def test_a_public_id_is_ig_and_24_lowercase_hex_digits_and_new_each_time():
    made = {integrations.new_public_id() for _ in range(50)}

    assert len(made) == 50
    assert all(re.fullmatch(r"ig_[0-9a-f]{24}", public_id) for public_id in made)
    # A key id the signing headers take (section 15.2).
    assert all(len(public_id) <= 32 for public_id in made)


@pytest.mark.parametrize("kind", ["shop", "crm", "erp2", "ab", "a" * 16])
def test_a_kind_is_the_contracts_system_kind(kind):
    assert integrations.check_kind(kind) == kind


@pytest.mark.parametrize("kind", ["", "a", "a" * 17, "Shop", "shop_", "my_shop", "2shop", "shop ", "ｓhop", None, 7])
def test_any_other_kind_is_refused(kind):
    with pytest.raises(service.Refused, match="kind"):
        integrations.check_kind(kind)


@pytest.mark.parametrize("tenant_ref", ["t", "tenant-apple", "T_1:2/3", "~" * 64, "!"])
def test_a_tenant_ref_is_1_to_64_visible_ascii_characters(tenant_ref):
    assert integrations.check_tenant_ref(tenant_ref) == tenant_ref


@pytest.mark.parametrize(
    "tenant_ref", ["", "x" * 65, "tenant apple", "tenant\tapple", "tenant\n", "租户", "tenant\x7f", None, 12]
)
def test_any_other_tenant_ref_is_refused_without_quoting_it(tenant_ref):
    with pytest.raises(service.Refused, match="tenant_ref") as refused:
        integrations.check_tenant_ref(tenant_ref)

    assert "tenant apple" not in str(refused.value) and "租户" not in str(refused.value)


def test_a_direction_is_outbound_or_inbound():
    assert integrations.KEY_DIRECTIONS == ("outbound", "inbound")
    for direction in integrations.KEY_DIRECTIONS:
        assert integrations.check_direction(direction) == direction
    for direction in ["both", "OUTBOUND", "", None]:
        with pytest.raises(service.Refused, match="key direction"):
            integrations.check_direction(direction)


@pytest.mark.parametrize("version", [0, -1, True, "1", 1.0, None])
def test_a_key_version_is_a_whole_number_from_1(version):
    assert integrations.check_key_version(1) == 1
    with pytest.raises(service.Refused, match="key version"):
        integrations.check_key_version(version)


# --- refused before the database is touched


WRITES = [
    (integrations.create_integration, CREATE),
    (integrations.update_integration, {**NAMED, "name": "Shop"}),
    (integrations.generate_key, {**NAMED, "direction": "outbound"}),
    (integrations.switch_key, {**NAMED, "direction": "outbound"}),
    (integrations.revoke_key, {**NAMED, "direction": "outbound", "key_version": 1}),
    (integrations.set_integration_status, {**NAMED, "status": "active"}),
]


@pytest.mark.parametrize(("operation", "arguments"), WRITES)
@pytest.mark.parametrize("actor", ["", "  ", "k" * 65, None])
def test_every_write_needs_an_actor(operation, arguments, actor):
    # No connection at all: the refusal comes before anything would use one.
    with pytest.raises(service.Refused, match="actor"):
        operation(None, actor=actor, **arguments)


@pytest.mark.parametrize(
    ("overrides", "says"),
    [
        ({"slug": "Acuven"}, "slug"),
        ({"kind": "my_shop"}, "kind"),
        ({"name": "   "}, "integration name"),
        ({"name": "n" * 129}, "integration name"),
        ({"tenant_ref": "tenant apple"}, "tenant_ref"),
    ],
)
def test_making_one_with_a_value_wrong_is_refused_before_the_database(overrides, says):
    with pytest.raises(service.Refused, match=says):
        integrations.create_integration(None, actor=ACTOR, **{**CREATE, **overrides})


@pytest.mark.parametrize(
    "base_url",
    [
        "http://shop.example.com",
        "https://203.0.113.7",
        "https://[2001:db8::1]",
        "https://shop.example.com/",
        "https://shop.example.com/api",
        "https://shop.example.com?x=1",
        "https://user:pass@shop.example.com",
        "https://shop.example.com#top",
        "https://*.example.com",
        "https://shop.example.com:0",
        "ftp://shop.example.com",
        "https://商店.example.com",
        "http://localhost:8080",
        "",
        None,
    ],
)
def test_an_address_other_than_https_and_a_domain_is_refused(base_url):
    """I-5: no IP, no user, no path or query; only the demo instance takes localhost."""
    with instance(demo=False), pytest.raises(service.Refused, match="address"):
        integrations.create_integration(None, actor=ACTOR, **{**CREATE, "base_url": base_url})


def test_the_demo_instance_also_takes_localhost_with_its_port():
    with instance(demo=True), pytest.raises(service.Refused, match="port"):
        integrations.create_integration(None, actor=ACTOR, **{**CREATE, "base_url": "http://localhost"})
    with instance(demo=True), pytest.raises(service.Refused, match="address"):
        integrations.create_integration(None, actor=ACTOR, **{**CREATE, "base_url": "http://127.0.0.1:8080"})


def test_changing_nothing_at_all_is_refused():
    with pytest.raises(service.Refused, match="name, an address or a tenant_ref"):
        integrations.update_integration(None, actor=ACTOR, **NAMED)


@pytest.mark.parametrize("same_system", [1, "yes", None])
def test_same_system_is_said_as_true_or_false(same_system):
    with pytest.raises(service.Refused, match="same_system"):
        integrations.update_integration(None, actor=ACTOR, **NAMED, name="Shop", same_system=same_system)


def test_an_inbound_key_has_no_switch():
    with pytest.raises(service.Refused, match="inbound key is not switched"):
        integrations.switch_key(None, actor=ACTOR, **NAMED, direction="inbound")


@pytest.mark.parametrize(
    ("public_id", "version"),
    [
        ("ig_orange", 1),
        ("IG_" + "a" * 24, 1),
        ("ig_" + "A" * 24, 1),
        (None, 1),
        ("ig_" + "a" * 24, 0),
        ("ig_" + "a" * 24, True),
        ("ig_" + "a" * 24, "1"),
    ],
)
def test_a_signed_request_naming_a_key_out_of_form_has_no_key(public_id, version):
    # No connection: what a request's headers carry is judged first.
    assert integrations.inbound_key(None, public_id, version) is None


# --- nothing of a key in a repr or a message


def test_no_repr_shows_a_key_or_an_address():
    endpoint = client.Endpoint("https://shop.example.com", "ig_" + "a" * 24, 2, SECRET)
    shown = [
        repr(integrations.GeneratedKey(1, "ig_" + "a" * 24, "outbound", 2, "current", SECRET)),
        repr(integrations.InboundKey(1, 1, "ig_" + "a" * 24, 2, SECRET)),
        repr(integrations.Outbound(1, 1, "shop", "tenant-apple", "active", endpoint)),
    ]

    for text in shown:
        assert SECRET not in text
        assert "ig_" + "a" * 24 in text
    assert "shop.example.com" not in shown[2]


def test_a_key_the_vault_cannot_open_is_this_modules_error_saying_no_value():
    with keys():
        sealed = vault.encrypt(SECRET, table="integration_key", column="secret_enc")
    damaged = sealed[:-1] + bytes([sealed[-1] ^ 1])

    for data, current in [(damaged, KEY), (sealed, base64.b64encode(bytes([3]) * 32).decode()), (sealed, "")]:
        with keys(current), pytest.raises(integrations.KeyUnreadable) as unreadable:
            integrations._open(data, "ig_" + "a" * 24, "inbound", 2)
        message = str(unreadable.value)
        assert "inbound key 2" in message and "ig_" + "a" * 24 in message
        assert SECRET not in message and data.hex() not in message and repr(data) not in message
        assert unreadable.value.__cause__ is None and unreadable.value.__suppress_context__


def test_an_unreadable_key_is_not_a_refusal_nor_the_vaults_error():
    assert not issubclass(integrations.KeyUnreadable, service.Refused)
    assert not issubclass(integrations.KeyUnreadable, vault.VaultError)


def test_a_key_the_vault_opens_is_given_as_it_was():
    with keys():
        sealed = vault.encrypt(SECRET, table="integration_key", column="secret_enc")
        assert integrations._open(sealed, "ig_" + "a" * 24, "outbound", 1) == SECRET
        # Bound to its column: moved to another, it no longer opens.
        moved = vault.encrypt(SECRET, table="channel", column="identity_key_enc")
        with pytest.raises(integrations.KeyUnreadable):
            integrations._open(moved, "ig_" + "a" * 24, "outbound", 1)


# --- enabling, and the manifest
# The rest of both is against the database, in test_integrations_service_db.py.


PUBLIC_ID = "ig_" + "a" * 24
MANIFEST_TEXT = (
    '{"contract_version": "1.1", "system": {"kind": "shop", "name": "Example shop"}, "capabilities": [{'
    '"name": "shop_order_status", "description": "One of the customer\'s orders.", "risk": "read", '
    '"requires_customer": true, "input_schema": {"type": "object", "properties": {}, '
    '"additionalProperties": false}}]}'
)


def test_the_manifest_these_tests_store_can_be_read_back():
    # Else every "cannot be read" below would pass for the wrong reason.
    assert integrations.read_stored(integrations.stored_value(MANIFEST_TEXT), "shop", PUBLIC_ID) is not None


@pytest.mark.parametrize("status", ["enabled", "ACTIVE", "", None])
def test_an_integration_is_active_or_disabled_and_nothing_else(status):
    with pytest.raises(service.Refused, match="integration status"):
        integrations.set_integration_status(None, actor=ACTOR, **NAMED, status=status)


@pytest.mark.parametrize(
    ("answer", "code", "where"),
    [
        (client.Answer(client.ANSWERED), None, None),
        (client.Answer(client.NOT_SENT), "not_sent", None),
        (client.Answer(client.SIGNATURE_REFUSED), "signature_refused", None),
        # The contract's 404: no manifest to give.
        (client.Answer(client.NO_CAPABILITY), "no_manifest", None),
        (client.Answer(client.UNSURE), "unsure", None),
        (client.Answer(client.UNSURE, manifest_error=manifests.ManifestError("input_schema",
                                                                             "capabilities[3].input_schema")),
         "manifest_input_schema", "capabilities[3].input_schema"),
        (client.Answer(client.UNSURE, manifest_error=manifests.ManifestError("too_large", "")),
         "manifest_too_large", ""),
    ],
    ids=["answered", "not sent", "signature refused", "404", "unsure", "refused", "too large"],
)
def test_each_answer_comes_to_its_error_code_and_place(answer, code, where):
    assert integrations.error_of(answer) == (code, where)


def test_every_error_code_fits_its_column():
    longest = max(len(integrations.MANIFEST_ERROR_PREFIX + code) for code in [
        manifests.TOO_LARGE, manifests.NOT_JSON, manifests.VERSION, manifests.SYSTEM, manifests.KIND,
        manifests.IDENTITY, manifests.CAPABILITIES, manifests.NAME, manifests.DESCRIPTION, manifests.RISK,
        manifests.REQUIRES_CUSTOMER, manifests.CONFIRMABLE, manifests.INPUT_SCHEMA, manifests.RESERVED_FIELD,
    ])
    assert longest <= integrations.INTEGRATION.c.check_error.type.length


def test_a_stored_manifest_is_its_text_read_as_a_fetched_one_is():
    value = integrations.stored_value(MANIFEST_TEXT)

    assert value == {"text": MANIFEST_TEXT}
    manifest, text = integrations.read_stored(value, "shop", PUBLIC_ID)
    assert text == MANIFEST_TEXT
    assert manifest == manifests.read_manifest(MANIFEST_TEXT.encode("utf-8"), "shop")


@pytest.mark.parametrize(
    "value",
    [
        {"text": "orange-river-not-json"},
        {"text": MANIFEST_TEXT.replace('"1.1"', '"orange-river-2.0"')},
        {"text": 5},
        {"other": MANIFEST_TEXT},
        # What MySQL would give back had the manifest itself been stored.
        json.loads(MANIFEST_TEXT),
        ["orange-river"],
        "orange-river",
        # A lone surrogate does not encode as UTF-8.
        {"text": '{"orange-river": "\ud800"}'},
    ],
    ids=["not json", "refused", "not text", "no text", "parsed", "a list", "a string", "surrogate"],
)
def test_a_stored_manifest_that_cannot_be_read_is_none_and_a_warning_naming_the_public_id(value, caplog):
    assert integrations.read_stored(integrations.stored_value(MANIFEST_TEXT), "shop", PUBLIC_ID) is not None
    caplog.set_level(logging.DEBUG, logger=integrations.logger.name)

    assert integrations.read_stored(value, "shop", PUBLIC_ID) is None

    [record] = [record for record in caplog.records if record.name == integrations.logger.name]
    assert record.levelno == logging.WARNING
    assert PUBLIC_ID in record.getMessage()
    assert "orange-river" not in caplog.text


def test_a_manifest_of_another_kind_cannot_be_read_back():
    assert integrations.read_stored(integrations.stored_value(MANIFEST_TEXT), "shop", PUBLIC_ID) is not None
    assert integrations.read_stored(integrations.stored_value(MANIFEST_TEXT), "crm", PUBLIC_ID) is None


def test_no_manifest_stored_is_none_without_a_warning(caplog):
    caplog.set_level(logging.DEBUG, logger=integrations.logger.name)

    assert integrations.read_stored(None, "shop", PUBLIC_ID) is None
    assert not caplog.records


def test_no_repr_shows_the_manifests_text():
    manifest, text = integrations.read_stored(integrations.stored_value(MANIFEST_TEXT), "shop", PUBLIC_ID)
    stored = integrations.StoredManifest(manifest, text, None)

    assert "customer's orders" not in repr(stored)
    assert "customer's orders" not in repr(client.Answer(client.ANSWERED, manifest=manifest, manifest_text=text))


class FakeEngine:
    """An engine whose transactions are only counted."""

    def __init__(self):
        self.begun = 0

    @contextmanager
    def begin(self):
        self.begun += 1
        yield "connection"


def deadlock() -> sa.exc.OperationalError:
    return sa.exc.OperationalError("SELECT 1", {}, pymysql.err.OperationalError(1213, "Deadlock found"))


def failing(*errors):
    errors = list(errors)

    def work(connection):
        assert connection == "connection"
        if errors:
            raise errors.pop(0)
        return "done"

    return work


def test_a_transaction_that_deadlocks_is_run_once_more():
    engine = FakeEngine()

    assert integrations._transaction(engine, failing(deadlock())) == "done"
    assert engine.begun == 2


def test_a_second_deadlock_is_raised():
    engine = FakeEngine()

    with pytest.raises(sa.exc.OperationalError):
        integrations._transaction(engine, failing(deadlock(), deadlock()))
    assert engine.begun == 2


def test_any_other_database_error_is_raised_at_once():
    engine = FakeEngine()
    other = sa.exc.OperationalError("SELECT 1", {}, pymysql.err.OperationalError(1205, "Lock wait timeout"))

    with pytest.raises(sa.exc.OperationalError):
        integrations._transaction(engine, failing(other))
    assert engine.begun == 1


# --- the module's place in the app


def test_config_change_is_only_ever_inserted_into():
    source = Path(integrations.__file__).read_text(encoding="utf-8")

    assert "CONFIG_CHANGE.insert(" in source
    assert "CONFIG_CHANGE.update(" not in source
    assert "CONFIG_CHANGE.delete(" not in source


def test_nothing_is_committed_or_rolled_back_here_and_only_fetching_begins_a_transaction():
    source = Path(integrations.__file__).read_text(encoding="utf-8")

    assert not re.search(r"\.(commit|rollback)\(", source)
    # The one place, used by fetch_manifest alone: the writes run in the caller's transaction.
    assert len(re.findall(r"\.begin\(", source)) == 1
    assert ".begin(" in inspect.getsource(integrations._transaction)
    fetching = inspect.getsource(integrations.fetch_manifest)
    assert source.count("_transaction(engine,") == fetching.count("_transaction(engine,") == 2


def test_a_key_is_logged_by_its_version_and_status_only():
    """Every logging call here names no plaintext, secret or address (section 4's rule for logs)."""
    source = Path(integrations.__file__).read_text(encoding="utf-8")
    calls = re.findall(r"logger\.\w+\((.*?)\)\n", source, re.DOTALL)

    assert calls
    for call in calls:
        assert not re.search(r"plaintext|secret|sealed|base_url|tenant_ref", call)
