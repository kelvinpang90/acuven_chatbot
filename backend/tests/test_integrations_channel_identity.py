"""A web chat channel's identity token keys (CHAT-TASK-188), without a database: DESIGN_INTEGRATION.md 15.9.

What is refused before the database is touched, and what the results show.
The database's cases are test_integrations_channel_identity_db.py's.
"""
import inspect
from unittest.mock import patch

import pytest

from app.integrations import channel_identity
from app.tenancy import service, vault

ACTOR = "kelvin"
SITE_KEY = "ws_" + "0123456789abcdef01234567"
SECRET = "demo-identity-key-not-real"

WRITES = [
    (channel_identity.generate_identity_key, {"site_key": SITE_KEY}),
    (channel_identity.revoke_identity_key, {"site_key": SITE_KEY, "which": "current"}),
]


def test_the_results_do_not_show_the_key():
    made = channel_identity.GeneratedIdentityKey(7, SITE_KEY, True, SECRET)
    read = channel_identity.IdentityKeys(7, (SECRET, "demo-previous-key"))

    assert SECRET not in repr(made) and SITE_KEY in repr(made)
    assert SECRET not in repr(read) and "demo-previous-key" not in repr(read)
    assert read.knows_members
    assert not channel_identity.IdentityKeys(7, ()).knows_members


def test_the_columns_are_the_channels_two():
    assert (channel_identity.CURRENT_KEY.name, channel_identity.PREVIOUS_KEY.name) == (
        "identity_key_enc", "identity_key_previous_enc"
    )
    assert channel_identity.CURRENT_KEY.table.name == channel_identity.PREVIOUS_KEY.table.name == "channel"


def test_the_writes_take_an_actor_and_the_read_does_not():
    for write, _arguments in WRITES:
        assert {"connection", "actor", "site_key"} <= set(inspect.signature(write).parameters)
    assert "actor" not in inspect.signature(channel_identity.identity_keys).parameters


@pytest.mark.parametrize(("operation", "arguments"), WRITES)
@pytest.mark.parametrize("actor", ["", "  ", "k" * 65, None])
def test_every_write_needs_an_actor(operation, arguments, actor):
    # No connection at all: the refusal comes before anything would use one.
    with pytest.raises(service.Refused, match="actor"):
        operation(None, actor=actor, **arguments)


@pytest.mark.parametrize(("operation", "arguments"), WRITES)
@pytest.mark.parametrize("site_key", ["ws_123", "ws_" + "G" * 24, "60123456789", None])
def test_a_site_key_of_another_form_is_not_found_before_the_database(operation, arguments, site_key):
    with pytest.raises(service.NotFound) as refused:
        operation(None, actor=ACTOR, **{**arguments, "site_key": site_key})

    assert "60123456789" not in str(refused.value)


@pytest.mark.parametrize("which", ["both", "Current", "", None, 1])
def test_only_the_current_or_the_previous_key_is_revoked(which):
    with pytest.raises(service.Refused, match="identity key to revoke"):
        channel_identity.revoke_identity_key(None, actor=ACTOR, site_key=SITE_KEY, which=which)


def test_a_key_the_vault_cannot_open_is_this_modules_error_naming_no_value():
    sealed = b"\x01" + b"\x00" * 40
    with patch.object(vault, "decrypt", side_effect=vault.CannotDecrypt("cannot decrypt")):
        with pytest.raises(channel_identity.KeyUnreadable) as refused:
            channel_identity._open(sealed, channel_identity.PREVIOUS_KEY, f"the channel {SITE_KEY}")

    message = str(refused.value)
    assert "previous identity key" in message and SITE_KEY in message
    assert "CannotDecrypt" in message
    assert repr(sealed) not in message
