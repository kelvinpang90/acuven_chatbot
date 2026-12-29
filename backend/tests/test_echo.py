"""A colleague's reply from the phone (CHAT-TASK-038): `app.channels.echo`.

DESIGN.md section 3, taking over by echo, and sections 8.1 and 8.3: an echo
puts the conversation with the colleagues, `via` `phone_app`, and files what
they wrote in the customer's history; `#bot` gives it back. The handover state
is conftest's in-memory stand-in (`conversations`), the CRM is
`crm_events.enqueue`, and every number and id is a short example value.
"""
import logging
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from app.channels import echo
from app.routers.whatsapp_webhook import dispatch_message
from app.services import audit, crm_events, handover, llm
from app.services.user_store import user_store
from app.session_store import session_store
from app.tenancy import resolve

PHONE = "60123450001"
BUSINESS = "60100000000"

CHANNEL = resolve.ResolvedChannel(
    id=438,
    phone_number_id="3000000438",
    status="active",
    tenant_id=438,
    tenant_slug="tenant-438",
    tenant_status="active",
    app_id="1000000438",
    business_token="demo-token-438",
    app_secret="demo-secret-438",
    reply_scope="everyone",
    coexistence=True,
)

_seq = iter(range(1, 1_000_000))


def _echo(kind: str = "text", to: str = PHONE, message_id: str | None = None, **block) -> dict:
    """One object of `value.message_echoes`, as Meta sends it."""
    return {
        "from": BUSINESS,
        "to": to,
        "id": message_id or f"wamid.echo.{next(_seq)}",
        "timestamp": "1760000200",
        "type": kind,
        **block,
    }


def _text(body: str, **kwargs) -> dict:
    return _echo("text", text={"body": body}, **kwargs)


def _edit(body: str, **kwargs) -> dict:
    return _echo(
        "edit",
        edit={"original_message_id": "wamid.echo.0", "message": {"type": "text", "text": {"body": body}}},
        **kwargs,
    )


def _image(**kwargs) -> dict:
    return _echo("image", image={"id": "1000000000000001", "mime_type": "image/jpeg"}, **kwargs)


@pytest.fixture
def told():
    """What the CRM is told, and the audit rows written, each with the turn it was written in."""
    rows = []

    def record(role, content, source=audit.TEXT):
        rows.append((role, content, source, audit.current()))

    with patch.object(crm_events, "enqueue") as enqueue, patch.object(audit, "record_message", side_effect=record):
        yield SimpleNamespace(crm=enqueue, audit=rows)


def _row(conversations, key: str = PHONE):
    return conversations.row(CHANNEL.id, key)


def _record(key: str = PHONE):
    with resolve.serving(CHANNEL):
        return user_store.get(key)


def _said(seq: int, text: str = "so when can you deliver?") -> dict:
    return {"id": f"wamid.in.{seq}", "from": PHONE, "type": "text", "text": {"body": text}}


def _customer_in_a_demo():
    with resolve.serving(CHANNEL):
        profile = user_store.get_or_create(PHONE)
        profile.bot_id = "retail"
        profile.add_message("user", "do you have helmets?")
        user_store.save(profile)


def _handover_changes(told) -> list:
    return [call for call in told.crm.call_args_list if call.args[0] == "handover_changed"]


# --- a colleague's text


def test_a_text_takes_the_conversation_over_from_the_phone(conversations, told):
    echo.handle(_text("Hi, this is Mei from the shop"), CHANNEL)

    row = _row(conversations)
    assert row.state == handover.MODE_HUMAN
    assert row.via == "phone_app"
    assert len(_handover_changes(told)) == 1


def test_the_colleagues_words_go_into_the_history_without_their_whitespace(conversations, told):
    echo.handle(_text("  Tomorrow at 3pm works.\n"), CHANNEL)

    history = _record().history
    assert [(m.role, m.content) for m in history] == [("assistant", "Tomorrow at 3pm works.")]


def test_the_reply_is_audited_as_a_persons_in_the_records_conversation(conversations, told):
    echo.handle(_text("Tomorrow at 3pm works."), CHANNEL)

    [(role, content, source, turn)] = told.audit
    assert (role, content, source) == ("assistant", "Tomorrow at 3pm works.", audit.HUMAN)
    # A new customer's conversation id is minted before the save, and saved with it.
    assert turn.conversation_id == _record().conversation_id
    assert turn.channel_id == CHANNEL.id
    assert audit.current() is None


def test_the_echo_is_handled_on_its_channel_whatever_turn_it_was_called_in(conversations, told):
    echo.handle(_text("hello"), CHANNEL)

    assert _row(conversations) is not None
    assert user_store.get(PHONE) is None  # not on the demo channel the test runs on


def test_the_bot_stays_quiet_while_the_colleague_has_it(conversations, told):
    _customer_in_a_demo()
    echo.handle(_text("Mei here, let me check"), CHANNEL)

    with resolve.serving(CHANNEL), patch.object(llm, "get_reply", return_value="(the bot should not answer)") as reply:
        sent = dispatch_message(_said(1))

    assert sent == []
    reply.assert_not_called()


def test_a_second_text_renews_the_takeover_and_is_filed_too(conversations, told):
    echo.handle(_text("one moment"), CHANNEL)
    round_no = _row(conversations).round_no

    echo.handle(_text("found it"), CHANNEL)

    assert _row(conversations).round_no == round_no
    assert [m.content for m in _record().history] == ["one moment", "found it"]
    assert len(_handover_changes(told)) == 2


# --- #bot


@pytest.mark.parametrize("said", ["#bot", "  #BOT\n", "#Bot"])
def test_bot_gives_the_conversation_back(conversations, told, said):
    echo.handle(_text("one moment"), CHANNEL)

    echo.handle(_text(said), CHANNEL)

    assert _row(conversations).state == handover.MODE_AI
    assert [m.content for m in _record().history] == ["one moment"]


def test_an_edit_to_bot_gives_it_back_too(conversations, told):
    echo.handle(_text("one moment"), CHANNEL)

    echo.handle(_edit(" #bot "), CHANNEL)

    assert _row(conversations).state == handover.MODE_AI


def test_the_bot_picks_up_after_bot_having_read_the_colleague(conversations, told):
    _customer_in_a_demo()
    echo.handle(_text("The red one is RM 120."), CHANNEL)
    echo.handle(_text("#bot"), CHANNEL)

    with resolve.serving(CHANNEL), patch.object(llm, "get_reply", return_value="Shall I order it?") as reply:
        sent = dispatch_message(_said(2, "ok I take it"))

    reply.assert_called_once()
    history = [(m.role, m.content) for m in reply.call_args.args[2]]
    assert ("assistant", "The red one is RM 120.") in history
    assert sent[0]["text"]["body"] == "Shall I order it?"


def test_bot_gives_back_a_takeover_that_only_ever_saw_media(conversations, told):
    echo.handle(_image(), CHANNEL)
    assert _record().history == []

    echo.handle(_text("#bot"), CHANNEL)

    assert _row(conversations).state == handover.MODE_AI


def test_bot_with_nothing_held_is_not_an_error(conversations, told):
    echo.handle(_text("#bot"), CHANNEL)

    row = _row(conversations)
    assert row is None or row.state == handover.MODE_AI
    told.crm.assert_not_called()


def test_a_hand_back_that_was_not_written_is_raised(conversations, told):
    echo.handle(_text("one moment"), CHANNEL)

    with patch.object(handover, "end", return_value=False), pytest.raises(echo.EchoNotHandled):
        echo.handle(_text("#bot"), CHANNEL)


# --- edits, media and the rest


def test_an_edit_takes_over_again_without_a_second_line(conversations, told):
    echo.handle(_text("RM 120"), CHANNEL)
    with resolve.serving(CHANNEL):
        handover.end(user_store.get(PHONE))

    echo.handle(_edit("RM 110"), CHANNEL)

    assert _row(conversations).state == handover.MODE_HUMAN
    assert _row(conversations).via == "phone_app"
    assert [m.content for m in _record().history] == ["RM 120"]


def test_media_takes_over_and_writes_no_history(conversations, told):
    echo.handle(_image(), CHANNEL)

    assert _row(conversations).state == handover.MODE_HUMAN
    assert _record().history == []
    # Filed as the colleague's, under the conversation id saved with the record (DESIGN_FULL_RECORD F-5).
    [(role, content, source, turn)] = told.audit
    assert (role, content, source) == ("assistant", "[photo]", audit.HUMAN)
    assert turn.conversation_id == _record().conversation_id


@pytest.mark.parametrize("body", ["", "   \n"])
def test_a_blank_text_takes_over_and_writes_nothing(conversations, told, body):
    echo.handle(_text(body), CHANNEL)

    assert _row(conversations).state == handover.MODE_HUMAN
    assert _record() is None


@pytest.mark.parametrize(
    "shaped",
    [
        _echo("edit", edit="not an object"),
        _echo("edit", edit={"message": "not an object"}),
        _echo("edit", edit={"message": {"type": "image", "image": {"id": "1"}}}),
        _echo("edit", edit={"message": {"type": "text", "text": "not an object"}}),
        _echo("text", text={"body": 12}),
        _echo("text"),
    ],
    ids=["edit-not-object", "message-not-object", "edit-to-media", "text-not-object", "body-not-string", "no-text"],
)
def test_a_misshapen_text_counts_as_none(conversations, told, shaped):
    echo.handle(shaped, CHANNEL)

    assert _row(conversations).state == handover.MODE_HUMAN
    assert _record() is None


def test_a_revoke_changes_nothing(conversations, told):
    echo.handle(_text("one moment"), CHANNEL)
    row = _row(conversations)

    echo.handle(_echo("revoke", revoke={"original_message_id": "wamid.echo.0"}), CHANNEL)

    assert _row(conversations) == row
    assert len(_handover_changes(told)) == 1


def test_an_echo_of_a_message_we_sent_is_skipped(conversations, told):
    session_store.mark_sent(CHANNEL, "wamid.echo.ours")

    echo.handle(_text("Your order is on its way.", message_id="wamid.echo.ours"), CHANNEL)

    assert _row(conversations) is None
    assert _record() is None


def test_the_same_echo_twice_is_handled_once(conversations, told):
    repeated = _text("one moment", message_id="wamid.echo.twice")

    echo.handle(repeated, CHANNEL)
    echo.handle(repeated, CHANNEL)

    assert [m.content for m in _record().history] == ["one moment"]
    assert len(_handover_changes(told)) == 1


@pytest.mark.parametrize(
    "broken",
    [
        {"to": PHONE, "type": "text", "text": {"body": "hi"}},
        {"id": 12, "to": PHONE, "type": "text", "text": {"body": "hi"}},
        {"id": "", "to": PHONE, "type": "text", "text": {"body": "hi"}},
        {"id": "wamid.echo.no-to", "type": "text", "text": {"body": "hi"}},
        {"id": "wamid.echo.to-number", "to": 60123450001, "type": "text", "text": {"body": "hi"}},
        {"id": "wamid.echo.to-blank", "to": "  ", "type": "text", "text": {"body": "hi"}},
    ],
    ids=["no-id", "id-not-string", "id-empty", "no-to", "to-not-string", "to-nobody"],
)
def test_an_echo_without_an_id_or_a_customer_is_skipped_with_a_warning(conversations, told, caplog, broken):
    caplog.set_level(logging.WARNING, logger=echo.logger.name)

    echo.handle(broken, CHANNEL)

    assert conversations.rows == {}
    assert CHANNEL.phone_number_id in caplog.text
    told.crm.assert_not_called()


# --- what fails is raised, and can be done again


def test_a_takeover_that_was_not_written_is_raised_and_the_retry_is_done(conversations, told):
    failing = _text("one moment", message_id="wamid.echo.retried")
    conversations.fail_writes = True

    with pytest.raises(echo.EchoNotHandled):
        echo.handle(failing, CHANNEL)
    assert _record() is None

    conversations.fail_writes = False
    echo.handle(failing, CHANNEL)

    assert _row(conversations).state == handover.MODE_HUMAN
    assert [m.content for m in _record().history] == ["one moment"]


def test_a_save_that_did_not_land_is_raised_before_anything_is_audited(conversations, told):
    failing = _text("one moment", message_id="wamid.echo.unsaved")

    with patch.object(user_store, "save", return_value=False), pytest.raises(echo.EchoNotHandled):
        echo.handle(failing, CHANNEL)
    assert told.audit == []
    assert audit.current() is None

    echo.handle(failing, CHANNEL)

    assert [content for _, content, _, _ in told.audit] == ["one moment"]


def test_a_customer_store_skipping_redis_is_a_failure(conversations, told):
    with patch.object(user_store, "offline", return_value=True), pytest.raises(echo.EchoNotHandled):
        echo.handle(_text("one moment"), CHANNEL)

    assert conversations.rows == {}


def test_a_customer_store_that_goes_offline_mid_echo_is_a_failure(conversations, told):
    answers = iter([False, True])

    with patch.object(user_store, "offline", side_effect=lambda: next(answers, True)), \
            pytest.raises(echo.EchoNotHandled):
        echo.handle(_text("one moment"), CHANNEL)


def test_a_mark_that_cannot_be_taken_back_is_logged_and_the_first_error_raised(conversations, told, caplog):
    caplog.set_level(logging.ERROR, logger=echo.logger.name)
    conversations.fail_writes = True

    with patch.object(session_store, "forget_message", side_effect=ConnectionError("wamid.echo.kept")), \
            pytest.raises(echo.EchoNotHandled):
        echo.handle(_text("one moment", message_id="wamid.echo.kept"), CHANNEL)

    assert "ConnectionError" in caplog.text
    assert "wamid.echo.kept" not in caplog.text
    # Kept: the retry is skipped as a repeat, which is accepted.
    conversations.fail_writes = False
    echo.handle(_text("one moment", message_id="wamid.echo.kept"), CHANNEL)
    assert conversations.rows == {}


# --- media and edits on the record (DESIGN_FULL_RECORD F-5, CHAT-TASK-144)


@pytest.mark.parametrize(
    ("sent", "line"),
    [
        (lambda: _image(), "[photo]"),
        (lambda: _echo("audio", audio={"id": "1000000000000002", "mime_type": "audio/ogg"}), "[voice]"),
        (
            lambda: _echo("document", document={"id": "1000000000000003", "filename": "quote.pdf", "caption": "v2"}),
            "[document] quote.pdf v2",
        ),
        (
            lambda: _echo("location", location={"name": "Pavilion KL", "latitude": 3.149, "longitude": 101.713}),
            "[location] Pavilion KL | 3.149, 101.713",
        ),
    ],
    ids=["photo", "voice", "file", "location"],
)
def test_media_from_the_phone_is_one_line_of_the_colleagues(conversations, told, sent, line):
    _customer_in_a_demo()

    echo.handle(sent(), LINKED)

    assert [(role, content, source) for role, content, source, _ in told.audit] == [("assistant", line, audit.HUMAN)]
    # What the model is replayed, and what the CRM is told, are as they were.
    assert [(m.role, m.content) for m in _record().history] == [("user", "do you have helmets?")]
    assert [call.args[0] for call in told.crm.call_args_list] == ["handover_changed"]


def test_an_edited_text_is_a_line_of_its_own_and_not_history(conversations, told):
    echo.handle(_text("RM 120"), LINKED)

    echo.handle(_edit("  RM 110 "), LINKED)

    assert [(content, source) for _, content, source, _ in told.audit] == [
        ("RM 120", audit.HUMAN),
        ("[edited] RM 110", audit.HUMAN),
    ]
    assert [m.content for m in _record().history] == ["RM 120"]
    assert [call.args[0] for call in told.crm.call_args_list] == ["handover_changed", "phone_reply", "handover_changed"]


@pytest.mark.parametrize(
    "then",
    [
        lambda: _text("   "),
        lambda: _echo("edit", edit={"message": {"type": "image", "image": {"id": "1"}}}),
        lambda: _echo("revoke", revoke={"original_message_id": "wamid.echo.0"}),
        lambda: _echo("reaction", reaction={"message_id": "wamid.echo.0"}),
        lambda: _text("#bot"),
    ],
    ids=["blank", "edit-to-media", "revoke", "reaction-taken-back", "bot"],
)
def test_what_was_never_filed_is_still_not(conversations, told, then):
    echo.handle(_text("one moment"), CHANNEL)

    echo.handle(then(), CHANNEL)

    assert [content for _, content, _, _ in told.audit] == ["one moment"]


def test_media_repeated_or_sent_by_us_is_not_filed(conversations, told):
    repeated = _image(message_id="wamid.echo.photo-twice")
    session_store.mark_sent(CHANNEL, "wamid.echo.photo-ours")

    echo.handle(repeated, CHANNEL)
    echo.handle(repeated, CHANNEL)
    echo.handle(_image(message_id="wamid.echo.photo-ours"), CHANNEL)

    assert [content for _, content, _, _ in told.audit] == ["[photo]"]


def test_a_record_with_a_conversation_is_not_saved_for_media(conversations, told):
    _customer_in_a_demo()
    with resolve.serving(CHANNEL):
        profile = user_store.get(PHONE)
        profile.conversation_id = "conversation-144"
        user_store.save(profile)

    with patch.object(user_store, "save", wraps=user_store.save) as save:
        echo.handle(_image(), CHANNEL)

    save.assert_not_called()
    [(_, _, _, turn)] = told.audit
    assert turn.conversation_id == "conversation-144"


def test_media_whose_record_was_not_saved_is_raised_and_filed_once_on_the_retry(conversations, told):
    failing = _image(message_id="wamid.echo.photo-unsaved")

    with patch.object(user_store, "save", return_value=False), pytest.raises(echo.EchoNotHandled):
        echo.handle(failing, CHANNEL)
    assert told.audit == []
    assert audit.current() is None

    echo.handle(failing, CHANNEL)

    assert [content for _, content, _, _ in told.audit] == ["[photo]"]
    assert told.audit[0][3].conversation_id == _record().conversation_id


# --- the CRM's phone_reply (CHAT-TASK-099)

# The coexistence number linked to the CRM. Whether a channel is the CRM's is `crm_events.enqueue`'s to judge.
LINKED = resolve.ResolvedChannel(**{**CHANNEL.__dict__, "crm_linked": True})


def _phone_replies(told) -> list:
    return [call for call in told.crm.call_args_list if call.args[0] == "phone_reply"]


def test_a_text_on_a_linked_coexistence_number_is_pushed_as_a_phone_reply(conversations, told):
    histories = []
    told.crm.side_effect = lambda event_type, *args, **kwargs: histories.append(
        (event_type, [m.content for m in (user_store.get(PHONE).history if user_store.get(PHONE) else [])])
    )

    echo.handle(_text("  Tomorrow at 3pm works.\n", message_id="wamid.echo.pushed"), LINKED)

    [pushed] = _phone_replies(told)
    who, kwargs = pushed.args[1], pushed.kwargs
    assert who == {"phone": PHONE, "bsuid": None, "profile_name": None}
    assert kwargs == {
        "occurred_at": 1760000200.0,
        "key_id": PHONE,
        "message": {"wa_message_id": "wamid.echo.pushed", "body": "Tomorrow at 3pm works."},
    }
    assert "crm_user_ref" not in kwargs
    # The takeover first, as `handover` tells it; the reply once it is in the history.
    assert histories == [("handover_changed", []), ("phone_reply", ["Tomorrow at 3pm works."])]


@pytest.mark.parametrize("stamp", [None, "", "soon", True, "nan", "-5"])
def test_an_echo_whose_moment_does_not_read_is_pushed_as_of_now(conversations, told, stamp):
    shaped = _text("one moment")
    if stamp is None:
        del shaped["timestamp"]
    else:
        shaped["timestamp"] = stamp

    echo.handle(shaped, LINKED)

    [pushed] = _phone_replies(told)
    assert pushed.kwargs["occurred_at"] is None


@pytest.mark.parametrize(
    "first, then",
    [
        (None, _image()),
        (None, _text("   ")),
        (None, _echo("text", text={"body": 12})),
        (_text("one moment"), _edit("two moments")),
        (_text("one moment"), _echo("revoke", revoke={"original_message_id": "wamid.echo.0"})),
        (_text("one moment"), _text("#bot")),
    ],
    ids=["media", "blank", "no-text", "edit", "revoke", "bot"],
)
def test_an_echo_not_written_down_as_a_reply_is_not_pushed(conversations, told, first, then):
    if first is not None:
        echo.handle(first, LINKED)
    pushed_before = len(_phone_replies(told))

    echo.handle(then, LINKED)

    assert len(_phone_replies(told)) == pushed_before


def test_a_repeat_and_one_we_sent_are_not_pushed(conversations, told):
    repeated = _text("one moment", message_id="wamid.echo.again")
    session_store.mark_sent(LINKED, "wamid.echo.ours")

    echo.handle(repeated, LINKED)
    echo.handle(repeated, LINKED)
    echo.handle(_text("Your order is on its way.", message_id="wamid.echo.ours"), LINKED)

    assert [call.kwargs["message"]["wa_message_id"] for call in _phone_replies(told)] == ["wamid.echo.again"]


def test_a_queue_that_raises_changes_nothing_of_the_echo(conversations, told, caplog):
    def enqueue(event_type, *args, **kwargs):
        if event_type == "phone_reply":
            raise RuntimeError(f"cannot queue {PHONE}: one moment")

    told.crm.side_effect = enqueue

    echo.handle(_text("one moment", message_id="wamid.echo.unqueued"), LINKED)

    assert _row(conversations).state == handover.MODE_HUMAN
    assert [m.content for m in _record().history] == ["one moment"]
    assert "RuntimeError" in caplog.text
    shown = caplog.text + " ".join(repr(record.args) for record in caplog.records)
    for secret in (PHONE, "one moment", "wamid.echo.unqueued"):
        assert secret not in shown


# --- the log


def test_the_log_names_no_customer_no_echo_and_no_words(conversations, told, caplog):
    caplog.set_level(logging.DEBUG, logger=echo.logger.name)

    echo.handle(_text("Mei here", message_id="wamid.echo.logged"), CHANNEL)
    echo.handle(_text("Mei here", message_id="wamid.echo.logged"), CHANNEL)
    echo.handle(_image(message_id="wamid.echo.media"), CHANNEL)
    echo.handle(_echo("revoke", message_id="wamid.echo.revoked"), CHANNEL)
    echo.handle(_text("#bot", message_id="wamid.echo.back"), CHANNEL)
    echo.handle({"id": "wamid.echo.bad", "to": "  "}, CHANNEL)

    ours = [record for record in caplog.records if record.name == echo.logger.name]
    assert ours
    for record in ours:
        line = record.getMessage()
        assert PHONE not in line
        assert "wamid.echo" not in line
        assert "Mei here" not in line
        assert CHANNEL.phone_number_id in line
