"""Publishing, the difference and restoring (CHAT-TASK-227): the rules, without a database.

DESIGN_SELF_SERVICE_CONTENT.md section 15.7. Everything that reads or writes
the database is in test_content_publish_db.py, marked integration. Company and
product names are plainly examples.
"""
from datetime import datetime

import pytest

from app.content import document as doc
from app.content import publish
from app.content import service
from app.workbench import manage, views

NOW = datetime(2026, 12, 15, 10, 0, 0)
VIEWER = views.Viewer(1, 2, "supervisor")
SOURCE = {"kind": "typed", "by": "ding"}


def _id(n: int) -> str:
    return f"{n:012x}"


def _product(n: int, name="House Sambal Jar", price="RM 18", restricted=None, **overrides) -> dict:
    return {"id": _id(n), "name": name, "category": "", "price": price, "description": "", "restricted": restricted,
            "source": SOURCE, **overrides}


def _faq(n: int, question="Do you deliver?", answer="Yes, within Klang Valley.") -> dict:
    return {"id": _id(n), "question": question, "answer": answer, "source": SOURCE}


def _document(products=(), faq=(), name="Lotus Pond Kitchen", phone="03-1234 5678", hours="10am to 10pm") -> dict:
    document = doc.empty_document()
    document["company"].update(name=name, phone=phone)
    document["hours"]["regular"] = hours
    document["products"] = [dict(product) for product in products]
    document["faq"] = [dict(item) for item in faq]
    return document


def _judge(document, **overrides):
    arguments = {"revision": 3, "check_state": "unavailable", "check_revision": 3, "conflicts": None, "seen": {},
                 "opened": (), "unchecked_ok": True, **overrides}
    return publish.judge(document, **arguments)


def _codes(reasons) -> list[str]:
    return [reason.code for reason in reasons]


# --- whether a draft may be published


def test_a_complete_draft_checked_or_confirmed_is_publishable_without_notices():
    document = _document([_product(1)])

    assert _judge(document) == publish.Judgement((), ())
    assert _judge(document, check_state="done", unchecked_ok=False).publishable


@pytest.mark.parametrize(
    ("document", "overrides", "code", "items"),
    [
        (_document([_product(1)], name=""), {}, "no_company_name", []),
        (_document(), {}, "nothing_to_say", []),
        (_document(faq=[_faq(n, answer="a" * 2000) for n in range(70)]), {}, "too_long", []),
        (_document([_product(1), _product(2, restricted="unset")]), {}, "restriction_unset", [_id(2)]),
        (_document([_product(1, name="Red Wine")]), {}, "restriction_unseen", [_id(1)]),
        (_document([_product(1)]), {"conflicts": [{"a": _id(1), "b": _id(2)}]}, "conflicts_open", []),
        (_document([_product(1)]), {"check_state": "waiting"}, "conflicts_pending", []),
        (_document([_product(1)]), {"check_state": "checking"}, "conflicts_pending", []),
        (_document([_product(1)]), {"check_state": "done", "check_revision": 2}, "conflicts_pending", []),
        (_document([_product(1)]), {"check_state": None, "check_revision": None}, "conflicts_pending", []),
        (_document([_product(1)]), {"unchecked_ok": False}, "conflicts_unchecked", []),
    ],
)
def test_each_reason_stops_publishing_on_its_own(document, overrides, code, items):
    judgement = _judge(document, **overrides)

    assert not judgement.publishable
    assert [reason.as_dict() for reason in judgement.reasons] == [{"code": code, "items": items}]


def test_every_reason_is_listed_at_once():
    document = _document([_product(1, restricted="unset"), _product(2, name="Rokok Kretek", restricted=None)], name="")

    judgement = _judge(document, conflicts=[{"a": _id(1), "b": _id(2)}], unchecked_ok=False)

    assert _codes(judgement.reasons) == [
        "no_company_name", "restriction_unset", "restriction_unseen", "conflicts_open", "conflicts_unchecked"
    ]


def test_an_open_conflict_stops_publishing_whatever_the_check_and_the_confirmation():
    conflicts = [{"a": _id(1), "b": _id(2)}]
    for state in ("done", "unavailable"):
        judgement = _judge(_document([_product(1)]), check_state=state, conflicts=conflicts, unchecked_ok=True)
        assert _codes(judgement.reasons) == ["conflicts_open"]


def test_confirming_counts_only_when_the_check_could_not_be_made():
    document = _document([_product(1)])

    assert _codes(_judge(document, check_state="waiting", unchecked_ok=True).reasons) == ["conflicts_pending"]
    assert _judge(document, check_state="unavailable", unchecked_ok=True).publishable


def test_a_product_seen_as_it_is_is_not_asked_about_again():
    wine = _product(1, name="Red Wine")

    assert _judge(_document([wine]), seen={_id(1): doc.fingerprint(wine)}).publishable
    # Chosen as alcohol, the name's kind, it is not asked about at all.
    assert _judge(_document([_product(1, name="Red Wine", restricted="alcohol")])).publishable
    # What the AI found is added to the name list's.
    found = _judge(_document([_product(1, name="Loratadine 10mg")]), found={_id(1): ["medicine"]})
    assert [reason.as_dict() for reason in found.reasons] == [{"code": "restriction_unseen", "items": [_id(1)]}]


def test_the_notices_are_told_and_do_not_stop_publishing():
    document = _document(
        [_product(1, price=""), _product(2, name="Red Wine", restricted="alcohol"),
         _product(3, name="Panadol", restricted="otc_medicine"), _product(4, name="Panadol Extra",
                                                                          restricted="otc_medicine")],
        phone="", hours="",
    )

    judgement = _judge(document)

    assert judgement.publishable
    assert [notice.as_dict() for notice in judgement.notices] == [
        {"code": "no_hours", "items": []},
        {"code": "no_contact", "items": []},
        {"code": "no_price", "items": [_id(1)]},
        {"code": "alcohol_not_opened", "items": [_id(2)]},
        {"code": "otc_medicine_not_opened", "items": [_id(3), _id(4)]},
    ]
    opened = _judge(document, opened=("alcohol",))
    assert "alcohol_not_opened" not in _codes(opened.notices)
    assert "otc_medicine_not_opened" in _codes(opened.notices)


def test_an_email_alone_or_holidays_alone_is_enough():
    document = _document([_product(1)], phone="", hours="")
    document["company"]["email"] = "hello@example.com"
    document["hours"]["holidays"] = "Closed on public holidays."

    assert _judge(document).notices == ()


# --- the switches, and whether it was checked


@pytest.mark.parametrize(
    ("switches", "opened"),
    [
        (None, ()),
        ("alcohol", ()),
        ({}, ()),
        ({"alcohol": {"open": True, "blocked": False}}, ("alcohol",)),
        ({"alcohol": {"open": True, "blocked": False}, "otc_medicine": {"open": True, "blocked": False}},
         ("alcohol", "otc_medicine")),
        ({"otc_medicine": {"open": True, "blocked": False}, "alcohol": {"open": True, "blocked": False}},
         ("alcohol", "otc_medicine")),
        ({"alcohol": {"open": True, "blocked": True}}, ()),
        ({"alcohol": {"open": True}}, ()),
        ({"alcohol": {"open": "yes", "blocked": False}}, ()),
        ({"alcohol": {"open": 1, "blocked": 0}}, ()),
        ({"alcohol": True}, ()),
        ({"tobacco": {"open": True, "blocked": False}}, ()),
    ],
)
def test_only_open_and_not_blocked_is_open_and_anything_unreadable_is_closed(switches, opened):
    assert publish.opened_kinds(switches) == opened


def test_a_version_is_checked_only_when_this_revision_was_checked_to_the_end():
    assert publish.checked("done", 3, 3)
    assert not publish.checked("done", 2, 3)
    assert not publish.checked("unavailable", 3, 3)
    assert not publish.checked(None, None, 0)


# --- the same as the version in use, and the difference


def test_the_same_document_and_kinds_are_the_same_sources_and_order_aside():
    live = _document([_product(1), _product(2, name="Kaya Jar")])
    draft = _document([_product(2, name="Kaya Jar", source={"kind": "typed", "by": "jia"}), _product(1)])

    assert publish.same_as_live(draft, (), live, [])
    assert publish.same_as_live(draft, ("alcohol",), live, ["alcohol"])


def test_the_same_document_with_other_kinds_open_is_different():
    document = _document([_product(1)])

    assert not publish.same_as_live(document, ("alcohol",), document, [])
    assert not publish.same_as_live(document, (), document, ["alcohol"])


def test_a_version_without_a_document_is_always_different():
    assert not publish.same_as_live(_document([_product(1)]), (), None, [])


def test_the_difference_lists_added_removed_changed_and_the_kinds():
    live = _document([_product(1), _product(2, name="Kaya Jar")], faq=[_faq(5)])
    draft = _document([_product(1, price="RM 20"), _product(3, name="Chilli Oil")], faq=[_faq(5)], phone="")

    changes = publish.compare(draft, ("alcohol",), 4, live, ["otc_medicine"])

    assert changes == publish.Changes(
        "compared", 4,
        {"products": {"added": [_id(3)], "removed": [_id(2)], "changed": [_id(1)]}, "company": {"changed": ["phone"]}},
        opened=("alcohol",), closed=("otc_medicine",),
    )


def test_only_the_kinds_differing_is_a_difference_too():
    document = _document([_product(1)])

    assert publish.compare(document, ("alcohol",), 2, document, []) == publish.Changes(
        "compared", 2, {}, opened=("alcohol",)
    )


def test_never_published_is_the_first_and_one_without_a_document_cannot_be_compared():
    document = _document([_product(1)])

    assert publish.compare(document, (), None, None, None) == publish.Changes("first", None, {})
    assert publish.compare(document, (), 1, None, []) == publish.Changes("not_comparable", 1, {})


# --- the refusals, and what is judged before the database


def test_each_refusal_with_details_is_a_manage_refusal_of_its_own_reason():
    for refused, reason in (
        (publish.StaleVersion(live_version=3), "stale_version"),
        (publish.NotPublishable(reasons=()), "not_publishable"),
    ):
        assert isinstance(refused, manage.Refused)
        assert refused.reason == reason
    assert publish.StaleVersion(live_version=None) == publish.StaleVersion("stale_version", None)
    assert publish.NOT_PAGE_MANAGED == service.NOT_PAGE_MANAGED
    fixed = (publish.BOT_DISABLED, publish.TOOL_UNAVAILABLE, publish.WEB_CHAT_TOOLS, publish.WHATSAPP_CAPABILITIES,
             publish.NO_VERSION)
    assert fixed == ("bot_disabled", "tool_unavailable", "web_chat_tools", "whatsapp_capabilities", "no_version")


@pytest.mark.parametrize(
    ("arguments", "error"),
    [
        ({"revision": -1, "live_version": None}, ValueError),
        ({"revision": True, "live_version": None}, ValueError),
        ({"revision": 1, "live_version": 0}, ValueError),
        ({"revision": 1, "live_version": "2"}, ValueError),
        ({"revision": 1, "live_version": None, "unchecked_ok": "yes"}, TypeError),
    ],
)
def test_publishing_with_wrong_arguments_is_an_error_before_the_database(arguments, error):
    with pytest.raises(error):
        publish.publish(VIEWER, now=NOW, **arguments)


@pytest.mark.parametrize(("version", "live_version"), [(0, None), ("1", None), (1, 0), (1, False)])
def test_restoring_with_wrong_arguments_is_an_error_before_the_database(version, live_version):
    with pytest.raises(ValueError):
        publish.restore(VIEWER, version=version, live_version=live_version, now=NOW)


def test_a_version_of_a_wrong_number_is_an_error_before_the_database():
    with pytest.raises(ValueError):
        publish.version(VIEWER, 0, now=NOW)
