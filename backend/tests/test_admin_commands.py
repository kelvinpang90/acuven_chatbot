"""Management commands from a channel's admin numbers (CHAT-TASK-019): `app.channels.admin_commands`.

`#list`, `#hold` and `#bot` as acuven_aichat's app/admin.py has them, run as the
webhook runs them: in a turn on the channel. The handover state is conftest's
in-memory stand-in (`conversations`); the answers are the payloads handed to
`whatsapp.send_raw`, and the CRM is `crm_events.enqueue`. Every number is a
short example value.
"""
import logging
import time
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from app.channels import admin_commands
from app.services import crm_events, handover, whatsapp
from app.services import user_store as user_store_module
from app.services.user_store import user_store
from app.tenancy import resolve, service

ADMIN = "60100000777"
OTHER_ADMIN = "60100000778"
FIRST = "60123450011"
SECOND = "60123450022"
THIRD = "60123450033"
FOURTH = "60123450044"
BSUID = "MY.1000000009"

CHANNEL = resolve.ResolvedChannel(
    id=401,
    phone_number_id="3000000401",
    status="active",
    tenant_id=401,
    tenant_slug="tenant-401",
    tenant_status="active",
    app_id="1000000401",
    business_token="demo-token-401",
    app_secret="demo-secret-401",
    reply_scope="everyone",
    admin_numbers=(ADMIN, OTHER_ADMIN),
)

USAGE_LINES = [
    "管理指令：",
    "#list — 最近 24 小时的会话",
    "#hold 编号或号码 — 挂起 30 天，AI 不回复",
    "#bot 编号或号码 — 立即交还给 AI",
    "编号来自最近一次 #list，10 分钟内有效。",
]
FAILED = "指令没有执行成功，请稍后再试。"
EXPIRED = "编号已过期，请先发 #list。"


@pytest.fixture
def served():
    """A turn on CHANNEL, with what is sent and told to the CRM caught, and the clock in the test's hands."""
    admin_commands.forget_listings()
    clock = SimpleNamespace(now=float(int(time.time())))
    try:
        with resolve.serving(CHANNEL), \
                patch.object(whatsapp, "send_raw") as sent, \
                patch.object(crm_events, "enqueue") as told, \
                patch.object(admin_commands, "_now", lambda: clock.now):
            yield SimpleNamespace(sent=sent, told=told, clock=clock)
    finally:
        admin_commands.forget_listings()


_seq = iter(range(1, 1_000_000))


def _command(text: str, sender: str = ADMIN) -> None:
    admin_commands.handle(
        {"id": f"wamid.admin.{next(_seq)}", "from": sender, "type": "text", "text": {"body": text}}
    )


def _answers(served) -> list[str]:
    return [call.args[0]["text"]["body"] for call in served.sent.call_args_list]


def _answer(served) -> str:
    return _answers(served)[-1]


def _seen(key: str, at: float, said: str = ""):
    """A customer on file, last seen at `at`, whose last message on file is `said`."""
    with patch.object(user_store_module, "time", SimpleNamespace(time=lambda: at)):
        profile = user_store.get_or_create(key)
        if said:
            profile.add_message("user", said)
        user_store.save(profile)
    return profile


def _row(conversations, key: str):
    return conversations.row(CHANNEL.id, key)


# --- who is an admin


def test_an_admin_number_is_its_digits_exactly_one_of_the_channels():
    assert admin_commands.is_admin(CHANNEL, ADMIN) is True
    assert admin_commands.is_admin(CHANNEL, "+60 10-000 0777") is True
    assert admin_commands.is_admin(CHANNEL, ADMIN[:-1]) is False
    assert admin_commands.is_admin(CHANNEL, f"{ADMIN}1") is False
    assert admin_commands.is_admin(CHANNEL, FIRST) is False
    assert admin_commands.is_admin(CHANNEL, None) is False
    assert admin_commands.is_admin(CHANNEL, "") is False


def test_a_channel_without_admin_numbers_has_no_admin():
    channel = replace(CHANNEL, admin_numbers=())

    assert admin_commands.is_admin(channel, ADMIN) is False
    assert admin_commands.is_admin(channel, "") is False


# --- the usage


def test_a_number_is_as_long_as_one_registered_must_be():
    assert admin_commands.MIN_NUMBER_DIGITS == service.MIN_NUMBER_DIGITS


@pytest.mark.parametrize("text", ["hi", "#hold", "#bot", "#bot   ", "#hold abc", "#unknown 12", "list", "#hold 1234", "#bot …0001", "#hold 1234567"])
def test_anything_else_is_answered_with_the_usage_in_five_lines(served, text):
    _command(text)

    assert _answer(served).split("\n") == USAGE_LINES
    served.told.assert_not_called()


def test_a_message_that_is_not_text_is_answered_with_the_usage(served):
    admin_commands.handle({"id": "wamid.admin.image", "from": ADMIN, "type": "image", "image": {"id": "1"}})

    assert _answer(served).split("\n") == USAGE_LINES


def test_the_answer_goes_to_the_admin_number_that_sent_it(served):
    _command("hi", sender=f"+{OTHER_ADMIN}")

    assert served.sent.call_args.args[0]["to"] == OTHER_ADMIN


# --- #list


def test_a_list_with_nobody_recent_says_so(served):
    _seen(FIRST, served.clock.now - 25 * 60 * 60, "yesterday")

    _command("#list")

    assert _answer(served) == "最近 24 小时没有会话。"


def test_a_list_shows_the_last_day_newest_first_with_who_has_each(served):
    now = served.clock.now
    _seen(FIRST, now - 30, "hello\n  there\tfriend")
    second = _seen(SECOND, now - 5 * 60 - 59, "abcdefghijklmnopqrstuvwxyz")
    third = _seen(THIRD, now - 3 * 60 * 60 - 100)
    fourth = _seen(FOURTH, now - 23 * 60 * 60, "price?")
    _seen("60123450055", now - 24 * 60 * 60 - 1, "too old")
    handover.park(second)
    handover.begin(third)
    handover.hold(fourth, via=handover.VIA_CONSOLE)

    _command("  #LIST  ")

    assert _answer(served).split("\n") == [
        "1) …0011 「hello there friend」 刚刚 [AI]",
        "2) …0022 「abcdefghijklmnopqrst…」 5 分钟前 [挂起]",
        "3) …0033 「」 3 小时前 [等人工]",
        "4) …0044 「price?」 23 小时前 [人工]",
    ]


def test_a_list_shows_at_most_ten(served):
    for n in range(12):
        _seen(f"601234501{n:02d}", served.clock.now - 60 * n)

    _command("#list")

    lines = _answer(served).split("\n")
    assert len(lines) == 10
    assert lines[0].startswith("1) …0100 ")
    assert lines[-1].startswith("10) …0109 ")


def test_a_customer_known_by_their_bsuid_is_listed_by_it(served):
    _seen(BSUID, served.clock.now - 10)

    _command("#list")

    assert _answer(served) == "1) …0009 「」 刚刚 [AI]"


def test_a_list_writes_no_customer_record_and_tells_the_crm_nothing(served):
    profile = _seen(FIRST, served.clock.now - 10, "hi")

    _command("#list")

    assert user_store.get(FIRST).last_seen == profile.last_seen
    served.told.assert_not_called()


# --- #hold and #bot by number


def test_hold_by_number_holds_by_admin_and_tells_the_crm(served, conversations):
    _command("#hold +60 12-345 0011")

    row = _row(conversations, FIRST)
    assert (row.state, row.via, row.hold) == ("human", "admin", True)
    assert _answer(served) == "已挂起 …0011：30 天内 AI 不会回复。发 #bot 可随时交还。"
    assert [call.args[0] for call in served.told.call_args_list] == ["handover_changed"]
    # No customer record was written for a number never seen.
    assert user_store.get(FIRST) is None


def test_bot_by_number_gives_it_back(served, conversations):
    _command(f"#hold {FIRST}")
    served.told.reset_mock()

    _command(f"#bot {FIRST}")

    row = _row(conversations, FIRST)
    assert (row.state, row.hold) == ("ai", False)
    assert _answer(served) == "已交还 …0011 给 AI：顾客下一条消息由 AI 回复。"
    assert [call.args[0] for call in served.told.call_args_list] == ["handover_changed"]
    assert served.told.call_args.kwargs["handover"] == {"active": False, "expires_at": None}


def test_bot_for_a_conversation_the_ai_already_has_says_so_and_changes_nothing(served, conversations):
    _seen(FIRST, served.clock.now - 10)

    _command(f"#bot {FIRST}")

    assert _answer(served) == "…0011 本来就由 AI 回复。"
    assert _row(conversations, FIRST) is None
    served.told.assert_not_called()


def test_hold_on_a_round_in_progress_keeps_its_via(served, conversations):
    handover.begin(_seen(FIRST, served.clock.now - 10))

    _command(f"#hold {FIRST}")

    row = _row(conversations, FIRST)
    assert (row.state, row.via, row.hold) == ("human", "customer", True)


# --- #hold and #bot by index


def test_hold_and_bot_by_index_name_the_rows_of_the_latest_list(served, conversations):
    _seen(FIRST, served.clock.now - 10)
    _seen(SECOND, served.clock.now - 20)
    _command("#list")

    _command("#hold 2")
    assert _row(conversations, SECOND).hold is True
    assert _row(conversations, FIRST) is None
    assert _answer(served) == "已挂起 …0022：30 天内 AI 不会回复。发 #bot 可随时交还。"

    _command("#bot 02")
    assert _row(conversations, SECOND).state == "ai"
    assert _answer(served) == "已交还 …0022 给 AI：顾客下一条消息由 AI 回复。"


def test_an_index_out_of_range_says_so(served):
    _seen(FIRST, served.clock.now - 10)
    _command("#list")

    _command("#hold 3")
    assert _answer(served) == "没有 3 号会话，请先发 #list 看编号。"
    _command("#bot 0")
    assert _answer(served) == "没有 0 号会话，请先发 #list 看编号。"


def test_an_empty_list_is_kept_too(served):
    _command("#list")

    _command("#hold 1")

    assert _answer(served) == "没有 1 号会话，请先发 #list 看编号。"


def test_an_index_without_a_list_or_ten_minutes_after_it_has_expired(served, conversations):
    _seen(FIRST, served.clock.now - 10)
    _command("#hold 1")
    assert _answer(served) == EXPIRED

    _command("#list")
    served.clock.now += admin_commands.INDEX_SECONDS
    _command("#hold 1")
    assert _row(conversations, FIRST).hold is True

    served.clock.now += 1
    _command("#bot 1")
    assert _answer(served) == EXPIRED
    assert _row(conversations, FIRST).hold is True


def test_each_admin_number_has_its_own_list(served):
    _seen(FIRST, served.clock.now - 10)
    _command("#list", sender=ADMIN)

    _command("#hold 1", sender=OTHER_ADMIN)

    assert _answer(served) == EXPIRED


def test_each_channel_has_its_own_list(served):
    _seen(FIRST, served.clock.now - 10)
    _command("#list")
    other = replace(CHANNEL, id=402, phone_number_id="3000000402")

    with resolve.serving(other):
        _command("#hold 1")

    assert _answer(served) == EXPIRED


def test_hold_by_index_for_a_bsuid(served, conversations):
    _seen(BSUID, served.clock.now - 10)
    _command("#list")

    _command("#hold 1")

    assert _row(conversations, BSUID).hold is True
    assert _answer(served) == "已挂起 …0009：30 天内 AI 不会回复。发 #bot 可随时交还。"


# --- what fails


def test_a_list_whose_rows_cannot_be_read_did_not_succeed(served, conversations, caplog):
    caplog.set_level(logging.DEBUG, logger=admin_commands.logger.name)
    _seen(FIRST, served.clock.now - 10, "my address is 1 Example Road")
    conversations.fail_reads = True

    _command("#list")

    assert _answer(served) == FAILED
    assert "ConversationUnavailable" in caplog.text
    _command("#hold 1")
    assert _answer(served) == EXPIRED


@pytest.mark.parametrize("text", [f"#hold {FIRST}", f"#bot {FIRST}"])
def test_a_write_the_database_did_not_take_did_not_succeed(served, conversations, text):
    _command(f"#hold {FIRST}")
    before = _row(conversations, FIRST)
    served.told.reset_mock()
    conversations.fail_writes = True

    _command(text)

    assert _answer(served) == FAILED
    assert _row(conversations, FIRST) == before
    served.told.assert_not_called()


@pytest.mark.parametrize("text", ["#list", f"#hold {FIRST}", f"#bot {FIRST}"])
def test_a_customer_store_skipping_redis_did_not_succeed(served, conversations, text, caplog):
    caplog.set_level(logging.DEBUG, logger=admin_commands.logger.name)
    _seen(FIRST, served.clock.now - 10)

    with patch.object(user_store, "offline", return_value=True):
        _command(text)

    assert _answer(served) == FAILED
    assert _row(conversations, FIRST) is None
    served.told.assert_not_called()
    assert "skipping Redis" in caplog.text


def test_a_customer_store_that_falls_back_while_reading_did_not_succeed(served, conversations):
    """Checked again once the record is read: the read itself is what can knock Redis out."""
    answers = iter([False, True])

    with patch.object(user_store, "offline", side_effect=lambda: next(answers)):
        _command(f"#hold {FIRST}")

    assert _answer(served) == FAILED
    assert _row(conversations, FIRST) is None


def test_an_answer_that_cannot_be_sent_is_a_line_in_the_log(served, caplog):
    caplog.set_level(logging.DEBUG, logger=admin_commands.logger.name)
    served.sent.side_effect = whatsapp.WhatsAppSendError(f"refused for {ADMIN}", status_code=400)

    _command("#list")

    assert "WhatsAppSendError" in caplog.text
    assert ADMIN not in caplog.text


def test_the_same_message_id_is_carried_out_once(served, conversations):
    message = {"id": "wamid.admin.once", "from": ADMIN, "type": "text", "text": {"body": f"#hold {FIRST}"}}

    admin_commands.handle(message)
    conversations.rows.clear()
    admin_commands.handle(message)

    assert len(served.sent.call_args_list) == 1
    assert _row(conversations, FIRST) is None


def test_no_line_logged_names_a_number_a_message_id_or_what_was_said(served, conversations, caplog):
    caplog.set_level(logging.DEBUG, logger=admin_commands.logger.name)
    _seen(FIRST, served.clock.now - 10, "my secret words")
    message = {"id": "wamid.admin.logged", "from": ADMIN, "type": "text", "text": {"body": "#list"}}

    admin_commands.handle(message)
    admin_commands.handle(message)
    conversations.fail_writes = True
    _command(f"#hold {FIRST}")
    _command("#bot 1")

    logged = "\n".join(
        record.getMessage() for record in caplog.records if record.name == admin_commands.logger.name
    )
    assert logged
    for secret in (ADMIN, FIRST, "wamid.admin", "my secret words", "#hold"):
        assert secret not in logged
