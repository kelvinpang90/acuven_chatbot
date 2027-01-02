"""Handing content to the page and saving the draft (CHAT-TASK-226): what is judged before the database.

DESIGN_SELF_SERVICE_CONTENT.md section 15.6. Everything that reads or writes
the database is in test_content_service_db.py, marked integration.
"""
import re
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import pytest

from app.content import document as doc
from app.content import service
from app.tenancy import service as tenancy
from app.workbench import manage, views

NOW = datetime(2026, 12, 15, 10, 0, 0)
VIEWER = views.Viewer(1, 2, "supervisor")


def test_each_refusal_with_details_is_a_manage_refusal_of_its_own_reason():
    assert service.StaleRevision(revision=4) == service.StaleRevision("stale_revision", 4)
    for refused, reason in (
        (service.StaleRevision(revision=4), "stale_revision"),
        (service.ContentRefused(problems=()), "invalid_content"),
        (service.DraftTooLarge(size_bytes=7), "draft_too_large"),
    ):
        assert isinstance(refused, manage.Refused)
        assert refused.reason == reason
    assert service.NOT_PAGE_MANAGED == "not_page_managed"


@pytest.mark.parametrize(
    ("operation", "arguments", "says"),
    [
        (service.enable, {"actor": "", "slug": "acuven", "bot_key": "retail"}, "actor"),
        (service.enable, {"actor": "kelvin", "slug": "Acuven", "bot_key": "retail"}, "slug"),
        (service.enable, {"actor": "kelvin", "slug": "acuven", "bot_key": "Retail"}, "bot_key"),
        (service.disable, {"actor": None, "slug": "acuven"}, "actor"),
        (service.disable, {"actor": "kelvin", "slug": "a b"}, "slug"),
    ],
)
def test_a_command_is_refused_before_the_database_is_touched(operation, arguments, says):
    # No connection at all: the refusal comes before anything would use one.
    with pytest.raises(tenancy.Refused, match=says):
        operation(None, **arguments)


@pytest.mark.parametrize(
    ("arguments", "error"),
    [
        ({"section": "prices"}, ValueError),
        ({"revision": -1}, ValueError),
        ({"revision": "3"}, ValueError),
        ({"revision": True}, ValueError),
        ({"now": "2026-12-15"}, TypeError),
    ],
)
def test_a_save_the_endpoint_should_never_send_is_an_error_not_a_refusal(arguments, error):
    values = {"revision": 0, "section": "company", "content": {}, "now": NOW, **arguments}

    with patch.object(manage, "change") as change, pytest.raises(error):
        service.save_section(VIEWER, **values)

    change.assert_not_called()


@pytest.mark.parametrize(("section", "seen"), [("company", 1), ("faq", 1), ("products", 0), ("products", True)])
def test_a_product_seen_outside_the_products_is_a_bad_value_before_the_database(section, seen):
    with patch.object(manage, "change") as change:
        refused = service.save_section(VIEWER, revision=0, section=section, content=[], seen=seen, now=NOW)

    assert refused == service.ContentRefused(
        problems=({"code": "bad_value", "section": section, "index": None, "field": "restriction_seen"},)
    )
    change.assert_not_called()


def test_the_viewer_is_checked_first():
    with pytest.raises(TypeError):
        service.read_draft(None, now=NOW)
    with pytest.raises(TypeError):
        service.save_section("ding", revision=0, section="company", content={}, now=NOW)


def test_a_bot_has_human_help_only_when_its_tools_list_it():
    assert service.has_human_help({"tools": ["request_human_help", "erp_get_inventory"]})
    for config in ({"tools": []}, {"tools": ["erp_get_inventory"]}, {}, {"tools": "request_human_help"}, None):
        assert not service.has_human_help(config)


def _products(*names):
    return [
        {"id": f"{n:012x}", "name": name, "category": "", "price": "", "description": "", "restricted": None,
         "source": {"kind": "typed", "by": "ding"}}
        for n, name in enumerate(names, start=1)
    ]


def test_what_was_seen_is_kept_only_of_the_products_still_there():
    products = _products("Red Wine", "Beer")
    seen = {"000000000001": "a" * 64, "000000000009": "b" * 64}

    assert service.kept_seen(seen, products, None) == {"000000000001": "a" * 64}
    assert service.kept_seen(None, products, 2) == {"000000000002": doc.fingerprint(products[1])}
    # Seen again as it is now: the fingerprint is the one of now.
    assert service.kept_seen(seen, products, 1) == {"000000000001": doc.fingerprint(products[0])}
    assert service.kept_seen("not a mapping", products, None) == {}


def test_the_module_only_ever_inserts_into_config_change():
    source = Path(service.__file__).read_text(encoding="utf-8")

    assert "CONFIG_CHANGE.insert(" in source
    assert "CONFIG_CHANGE.update(" not in source and "CONFIG_CHANGE.delete(" not in source
    assert not re.search(r"(?i)\b(update|delete\s+from)\s+`?config_change\b", source)


def test_the_tenants_row_is_never_locked_exclusive():
    """C-7: a login takes the tenant's row shared after the settings row; an exclusive lock here would deadlock it."""
    source = Path(service.__file__).read_text(encoding="utf-8")

    for statement in re.findall(r"sa\.select\(TENANT[^\n]*", source):
        assert "with_for_update()" not in statement
