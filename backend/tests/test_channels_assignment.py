"""The phone's echo, the management commands and the timed push on a channel that assigns, without a database (CHAT-TASK-070).

DESIGN_WORKBENCH.md 0.4 sections 6.3 (手机回音、#hold, 结束一轮), 7.4, R-9.16,
R-9.29 and W-11: on a channel the cached channel says assigns, the echo and
`#hold` are CHAT-TASK-051's `inbound.from_phone` and `#bot` its
`inbound.end_round`, stood in for here; the timed push asks
`answering.silent`, whose read is stood in for. A channel switched off since it
was read (`NOT_ASSIGNING`), or one the cache still says does not assign, goes
to the handover service, conftest's in-memory stand-in (`conversations`). The
last message's moment is `conversation_store.message_at`, caught. Every number
and id is a short example value.
"""
import dataclasses
import logging
import time
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from app.channels import admin_commands, echo
from app.conversations import store as conversation_store
from app.services import crm_events, handover, notify, whatsapp, whatsapp_media
from app.services.user_store import user_store
from app.session_store import session_store
from app.tenancy import db as tenancy_db
from app.tenancy import resolve
from app.workbench import answering, inbound

PHONE = "60123450070"
ADMIN = "60100000770"
BUSINESS = "60100000000"

CHANNEL = resolve.ResolvedChannel(
    id=470,
    phone_number_id="3000000470",
    status="active",
    tenant_id=470,
    tenant_slug="tenant-470",
    tenant_status="active",
    app_id="1000000470",
    business_token="demo-token-470",
    app_secret="demo-secret-470",
    handover="workbench",
    reply_scope="everyone",
    coexistence=True,
    admin_numbers=(ADMIN,),
    assignment_enabled=True,
)
# The same channel as the cache had it before the switch went on.
NOT_YET = dataclasses.replace(CHANNEL, assignment_enabled=False)

ENGINE = object()

_seq = iter(range(1, 1_000_000))


def _done(outcome: str = inbound.CHANGED) -> inbound.Result:
    return inbound.Result(outcome)


@pytest.fixture
def workbench():
    """CHAT-TASK-051's operations, the runtime engine and the last message's moment, caught."""
    with patch.object(tenancy_db, "runtime_engine", return_value=ENGINE), \
            patch.object(inbound, "from_phone", return_value=_done()) as from_phone, \
            patch.object(inbound, "end_round", return_value=_done()) as end_round, \
            patch.object(conversation_store, "message_at") as message_at, \
            patch.object(crm_events, "enqueue") as told:
        yield SimpleNamespace(from_phone=from_phone, end_round=end_round, message_at=message_at, told=told)


# --- the echo


def _echo(kind: str = "text", message_id: str | None = None, **block) -> dict:
    return {
        "from": BUSINESS,
        "to": PHONE,
        "id": message_id or f"wamid.echo.{next(_seq)}",
        "timestamp": "1760000200",
        "type": kind,
        **block,
    }


def _text(body: str, **kwargs) -> dict:
    return _echo("text", text={"body": body}, **kwargs)


def _edit(body: str) -> dict:
    return _echo("edit", edit={"original_message_id": "wamid.echo.0", "message": {"type": "text", "text": {"body": body}}})


def _image() -> dict:
    return _echo("image", image={"id": "1000000000000001", "mime_type": "image/jpeg"})


def _record():
    with resolve.serving(CHANNEL):
        return user_store.get(PHONE)


def test_a_reply_from_the_phone_is_051s_and_the_handover_service_is_not_asked(workbench, conversations):
    with patch.object(handover, "hold") as held:
        echo.handle(_text("Mei here"), CHANNEL)

    held.assert_not_called()
    workbench.from_phone.assert_called_once()
    call = workbench.from_phone.call_args
    assert call.args == (ENGINE,)
    assert call.kwargs["tenant_id"] == CHANNEL.tenant_id
    assert call.kwargs["channel_id"] == CHANNEL.id
    assert call.kwargs["customer_ref"] == PHONE
    assert call.kwargs.get("hold", False) is False
    # What they wrote is filed all the same, and the handover's row is not written.
    assert [m.content for m in _record().history] == ["Mei here"]
    assert conversations.row(CHANNEL.id, PHONE) is None


def test_bot_in_the_conversation_ends_the_round_as_the_system_for_a_bot_command(workbench, conversations):
    with patch.object(handover, "end") as ended:
        echo.handle(_text("#bot"), CHANNEL)

    ended.assert_not_called()
    workbench.end_round.assert_called_once()
    call = workbench.end_round.call_args
    assert call.kwargs["actor_kind"] == "system"
    assert call.kwargs["reason"] == "bot_command"
    assert call.kwargs["customer_ref"] == PHONE
    workbench.from_phone.assert_not_called()


def test_bot_with_no_round_to_end_is_not_an_error(workbench):
    workbench.end_round.return_value = _done(inbound.UNCHANGED)

    echo.handle(_text("#bot"), CHANNEL)


def test_switched_off_since_the_channel_was_read_the_echo_is_the_handover_services(workbench, conversations):
    workbench.from_phone.return_value = _done(inbound.NOT_ASSIGNING)
    workbench.end_round.return_value = _done(inbound.NOT_ASSIGNING)

    echo.handle(_text("one moment"), CHANNEL)
    assert conversations.row(CHANNEL.id, PHONE).state == handover.MODE_HUMAN
    assert conversations.row(CHANNEL.id, PHONE).via == "phone_app"

    echo.handle(_text("#bot"), CHANNEL)
    assert conversations.row(CHANNEL.id, PHONE).state == handover.MODE_AI


def test_just_switched_on_the_cached_channel_sends_the_echo_to_the_handover_service(workbench, conversations):
    echo.handle(_text("one moment"), NOT_YET)

    workbench.from_phone.assert_not_called()
    assert conversations.row(CHANNEL.id, PHONE).state == handover.MODE_HUMAN

    echo.handle(_text("#bot"), NOT_YET)

    workbench.end_round.assert_not_called()
    assert conversations.row(CHANNEL.id, PHONE).state == handover.MODE_AI


@pytest.mark.parametrize(
    "failure", [inbound.InboundUnavailable("cannot record the phone's reply"), tenancy_db.InstanceError("no database")]
)
def test_a_reply_not_written_is_raised_and_meta_can_send_it_again(workbench, caplog, failure):
    caplog.set_level(logging.DEBUG, logger=echo.logger.name)
    workbench.from_phone.side_effect = failure
    repeated = _text("one moment", message_id="wamid.echo.again")

    with pytest.raises(echo.EchoNotHandled):
        echo.handle(repeated, CHANNEL)
    assert _record() is None
    workbench.message_at.assert_not_called()

    workbench.from_phone.side_effect = None
    echo.handle(repeated, CHANNEL)

    assert workbench.from_phone.call_count == 2
    assert [m.content for m in _record().history] == ["one moment"]
    workbench.message_at.assert_called_once()
    ours = [record.getMessage() for record in caplog.records if record.name == echo.logger.name]
    assert ours and all(PHONE not in line for line in ours)


def test_a_hand_back_not_written_is_raised_and_its_mark_taken_back(workbench):
    workbench.end_round.side_effect = inbound.InboundUnavailable("cannot end the round")
    repeated = _text("#bot", message_id="wamid.echo.bot-again")

    with pytest.raises(echo.EchoNotHandled):
        echo.handle(repeated, CHANNEL)
    assert not session_store.is_duplicate_message("wamid.echo.bot-again")


# --- the echo's last message


def test_a_text_moves_the_last_message_on_once_it_was_filed(workbench):
    order = []
    workbench.message_at.side_effect = lambda *args: order.append("moment")
    real_save = user_store.save

    def save(profile):
        order.append("saved")
        return real_save(profile)

    with patch.object(user_store, "save", side_effect=save):
        echo.handle(_text("Mei here"), CHANNEL)

    assert order == ["saved", "moment"]
    channel, customer_ref, at = workbench.message_at.call_args.args
    assert (channel, customer_ref) == (CHANNEL, PHONE)
    assert at.tzinfo is None


@pytest.mark.parametrize("made", [_image, lambda: _text("   ")], ids=["media", "blank text"])
def test_media_and_a_blank_text_move_the_last_message_on_too(workbench, made):
    echo.handle(made(), CHANNEL)

    workbench.message_at.assert_called_once()


@pytest.mark.parametrize("made", [lambda: _edit("RM 110"), lambda: _text("#bot")], ids=["edit", "bot"])
def test_an_edit_and_bot_are_no_new_message(workbench, made):
    echo.handle(made(), CHANNEL)

    workbench.message_at.assert_not_called()


def test_a_save_that_failed_moves_nothing_on(workbench):
    with patch.object(user_store, "save", return_value=False), pytest.raises(echo.EchoNotHandled):
        echo.handle(_text("one moment"), CHANNEL)

    workbench.message_at.assert_not_called()


def test_a_workbench_channel_that_does_not_assign_moves_the_last_message_on_too(workbench, conversations):
    echo.handle(_text("one moment"), NOT_YET)

    workbench.message_at.assert_called_once()


def test_a_channel_not_on_the_workbench_moves_nothing_on(workbench, conversations):
    echo.handle(_text("one moment"), dataclasses.replace(NOT_YET, handover="phone_app"))

    workbench.message_at.assert_not_called()


# --- the management commands


@pytest.fixture
def admin(workbench):
    """A turn on CHANNEL, the answers caught."""
    admin_commands.forget_listings()
    try:
        with resolve.serving(CHANNEL), patch.object(whatsapp, "send_raw") as sent:
            yield SimpleNamespace(sent=sent, **vars(workbench))
    finally:
        admin_commands.forget_listings()


def _command(text: str) -> None:
    admin_commands.handle({"id": f"wamid.admin.{next(_seq)}", "from": ADMIN, "type": "text", "text": {"body": text}})


def _answer(admin) -> str:
    return admin.sent.call_args.args[0]["text"]["body"]


def test_hold_is_051s_hold_and_answered_as_before(admin, conversations):
    with patch.object(handover, "park") as parked:
        _command(f"#hold {PHONE}")

    parked.assert_not_called()
    call = admin.from_phone.call_args
    assert call.kwargs["hold"] is True
    assert call.kwargs["customer_ref"] == PHONE
    assert call.kwargs["channel_id"] == CHANNEL.id
    assert _answer(admin) == admin_commands.HELD.format(tail=PHONE[-4:])


def test_bot_ends_the_round_as_the_admin_number_and_answers_given_back(admin):
    with patch.object(handover, "end") as ended, patch.object(handover, "mode") as mode:
        _command(f"#bot {PHONE}")

    ended.assert_not_called()
    mode.assert_not_called()
    call = admin.end_round.call_args
    assert call.kwargs["actor_kind"] == "admin_number"
    assert call.kwargs["reason"] == "bot_command"
    assert _answer(admin) == admin_commands.GIVEN_BACK.format(tail=PHONE[-4:])


def test_bot_with_no_round_to_end_is_answered_already_the_ais(admin):
    admin.end_round.return_value = _done(inbound.UNCHANGED)

    _command(f"#bot {PHONE}")

    assert _answer(admin) == admin_commands.ALREADY_AI.format(tail=PHONE[-4:])


@pytest.mark.parametrize("command", ["#hold", "#bot"])
def test_a_command_not_written_is_answered_failed_and_logs_no_number(admin, caplog, command):
    caplog.set_level(logging.DEBUG, logger=admin_commands.logger.name)
    admin.from_phone.side_effect = inbound.InboundUnavailable("cannot hold the conversation (OperationalError)")
    admin.end_round.side_effect = inbound.InboundUnavailable("cannot end the round (OperationalError)")

    _command(f"{command} {PHONE}")

    assert _answer(admin) == admin_commands.FAILED
    assert "InboundUnavailable" in caplog.text
    assert PHONE not in caplog.text
    assert ADMIN not in caplog.text


@pytest.mark.parametrize("command", ["#hold", "#bot"])
def test_switched_off_since_the_channel_was_read_the_command_is_the_handover_services(admin, conversations, command):
    admin.from_phone.return_value = _done(inbound.NOT_ASSIGNING)
    admin.end_round.return_value = _done(inbound.NOT_ASSIGNING)
    with resolve.serving(CHANNEL):
        handover.begin(user_store.get_or_create(PHONE))

    _command(f"{command} {PHONE}")

    row = conversations.row(CHANNEL.id, PHONE)
    if command == "#hold":
        assert row.hold is True
        assert _answer(admin) == admin_commands.HELD.format(tail=PHONE[-4:])
    else:
        assert row.state == handover.MODE_AI
        assert _answer(admin) == admin_commands.GIVEN_BACK.format(tail=PHONE[-4:])


def test_just_switched_on_the_cached_channel_sends_the_command_to_the_handover_service(admin, conversations):
    with resolve.serving(NOT_YET):
        _command(f"#hold {PHONE}")
        _command(f"#bot {PHONE}")

    admin.from_phone.assert_not_called()
    admin.end_round.assert_not_called()
    assert conversations.row(CHANNEL.id, PHONE).state == handover.MODE_AI


def test_the_list_and_its_labels_are_unchanged(admin, conversations):
    with resolve.serving(CHANNEL):
        profile = user_store.get_or_create(PHONE)
        profile.add_message("user", "hello")
        user_store.save(profile)

    _command("#list")

    assert _answer(admin).endswith(admin_commands.MODE_LABELS[handover.MODE_AI])
    admin.from_phone.assert_not_called()
    admin.end_round.assert_not_called()


# --- the timed push


@pytest.fixture
def pushed():
    """What is sent caught, the conversation read as `situation` says, and the last message's moment caught."""
    state = SimpleNamespace(situation=answering.NO_ROUND)
    with resolve.serving(CHANNEL), \
            patch.object(whatsapp_media, "send_message", return_value={"messages": [{"id": "wamid.push"}]}) as sent, \
            patch.object(answering, "read", side_effect=lambda *a, **k: answering.Reading(state.situation)) as read, \
            patch.object(conversation_store, "message_at") as message_at, \
            patch.object(crm_events, "outbound"):
        yield SimpleNamespace(state=state, sent=sent, read=read, message_at=message_at)


def _push() -> notify.Push:
    return notify.Push(delay_seconds=30, text="Your order is on its way.")


@pytest.mark.parametrize("situation", [answering.QUEUED, answering.NO_ROUND])
def test_a_timed_push_goes_out_while_the_bot_answers(pushed, situation):
    pushed.state.situation = situation

    notify._send(PHONE, _push(), window_opened_at=time.time())

    pushed.sent.assert_called_once()
    assert pushed.read.call_args.args[:2] == (CHANNEL.id, PHONE)


@pytest.mark.parametrize(
    "situation",
    [answering.ASSIGNED, answering.MENU_OUT, answering.JUDGING, answering.HELD, answering.UNREADABLE],
)
def test_a_timed_push_is_dropped_while_the_bot_does_not_answer(pushed, situation):
    pushed.state.situation = situation

    notify._send(PHONE, _push(), window_opened_at=time.time())

    pushed.sent.assert_not_called()
    pushed.message_at.assert_not_called()


def test_a_push_somebody_pressed_goes_out_whoever_has_it(pushed):
    pushed.state.situation = answering.ASSIGNED

    notify.send_now(PHONE, "Thanks for trying the demo.")

    pushed.sent.assert_called_once()
    pushed.message_at.assert_called_once()


def test_a_push_sent_moves_the_last_message_on_after_the_send(pushed):
    order = []
    pushed.sent.side_effect = lambda payload: order.append("sent") or {"messages": [{"id": "wamid.push"}]}
    pushed.message_at.side_effect = lambda *args: order.append("moment")

    notify._send(PHONE, _push(), window_opened_at=time.time())

    assert order == ["sent", "moment"]
    channel, customer_ref, at = pushed.message_at.call_args.args
    assert (channel, customer_ref) == (CHANNEL, PHONE)
    assert at.tzinfo is None


def test_a_push_that_failed_moves_nothing_on(pushed):
    pushed.sent.side_effect = whatsapp.WhatsAppSendError("131047")

    notify._send(PHONE, _push(), window_opened_at=time.time())

    pushed.message_at.assert_not_called()


def test_a_push_on_a_workbench_channel_that_does_not_assign_asks_the_handover_service(pushed, conversations):
    with resolve.serving(NOT_YET):
        profile = user_store.get_or_create(PHONE)
        user_store.save(profile)
        handover.hold(profile, via="console")
        notify._send(PHONE, _push(), window_opened_at=time.time())
        notify.send_now(PHONE, "Thanks for trying the demo.")

    pushed.read.assert_not_called()
    # The timed one dropped, the pressed one sent and its moment written.
    pushed.sent.assert_called_once()
    pushed.message_at.assert_called_once()


def test_a_push_on_a_channel_not_on_the_workbench_moves_nothing_on(pushed):
    with resolve.serving(dataclasses.replace(NOT_YET, handover="crm_inbox")):
        notify._send(PHONE, _push(), window_opened_at=time.time())

    pushed.sent.assert_called_once()
    pushed.message_at.assert_not_called()


def test_a_moment_that_cannot_be_written_is_a_line_of_log_without_the_customer(pushed, caplog):
    caplog.set_level(logging.DEBUG, logger=notify.logger.name)
    pushed.message_at.side_effect = RuntimeError(PHONE)

    notify._send(PHONE, _push(), window_opened_at=time.time())

    pushed.sent.assert_called_once()
    lines = [r.getMessage() for r in caplog.records if "last message" in r.getMessage()]
    assert lines and all(PHONE not in line for line in lines)
