"""The webhook takes a channel's admin numbers' messages as management commands (CHAT-TASK-019).

DESIGN.md section 3, the management command channel: a message from one of the
channel's `admin_numbers` is carried out as a command before the allowlist is
asked -- never the bot's, no daily count, no typing indicator, no record, the
message itself not pushed to the CRM -- and a receipt for an answer sent to an
admin number is not forwarded. With no admin numbers the same number is a
customer like any other.

Every call goes through the app, signed as Meta signs, as test_webhook_allowlist.py
does it; the handover state is conftest's in-memory stand-in. Every credential
and number is a short example value.
"""
import hashlib
import hmac
import json
import logging
from types import SimpleNamespace
from unittest.mock import Mock, patch

import httpx
import pytest
from fastapi.testclient import TestClient

from app.channels import admin_commands
from app.main import app
from app.routers import whatsapp_webhook
from app.services import crm_events, llm, whatsapp
from app.services.user_store import user_store
from app.session_store import session_store
from app.tenancy import resolve

client = TestClient(app)

APP_ID = "1000000501"
SECRET = "demo-secret-admin"
ADMIN = "60100000555"
CUSTOMER = "60123450501"

USAGE_LINES = [
    "管理指令：",
    "#list — 最近 24 小时的会话",
    "#hold 编号或号码 — 挂起 30 天，AI 不回复",
    "#bot 编号或号码 — 立即交还给 AI",
    "编号来自最近一次 #list，10 分钟内有效。",
]


def _channel(phone_number_id: str, reply_scope: str, admin_numbers=()) -> resolve.ResolvedChannel:
    return resolve.ResolvedChannel(
        id=int(phone_number_id[-3:]),
        phone_number_id=phone_number_id,
        status="active",
        tenant_id=501,
        tenant_slug="tenant-501",
        tenant_status="active",
        app_id=APP_ID,
        business_token=f"demo-token-{phone_number_id[-3:]}",
        app_secret=SECRET,
        reply_scope=reply_scope,
        admin_numbers=tuple(admin_numbers),
    )


NOBODY = _channel("3000000511", "nobody", [ADMIN])
EVERYONE = _channel("3000000522", "everyone", [ADMIN])
NO_ADMINS = _channel("3000000533", "everyone")


@pytest.fixture
def channels():
    known = {channel.phone_number_id: channel for channel in (NOBODY, EVERYONE, NO_ADMINS)}
    admin_commands.forget_listings()
    try:
        with patch.object(resolve, "read_channel", Mock(side_effect=lambda number: known.get(number))):
            yield known
    finally:
        admin_commands.forget_listings()


@pytest.fixture
def seen():
    """Everything that would leave a trace: sends, the CRM, the duplicate mark, the daily count and the bot."""
    accepted = httpx.Response(200, json={"messages": [{"id": "wamid.out.1"}]})
    with patch.object(whatsapp.httpx, "post", return_value=accepted) as post, \
            patch.object(whatsapp, "send_typing_indicator", wraps=whatsapp.send_typing_indicator) as typing, \
            patch.object(crm_events, "enqueue") as enqueued, \
            patch.object(session_store, "is_duplicate_message", wraps=session_store.is_duplicate_message) as marked, \
            patch.object(
                session_store, "check_and_increment_daily_count", wraps=session_store.check_and_increment_daily_count
            ) as counted, \
            patch.object(llm, "get_reply", return_value="We have three.") as replied:
        yield SimpleNamespace(
            post=post, typing=typing, enqueued=enqueued, marked=marked, counted=counted, replied=replied
        )


def _sent(post: Mock) -> list[tuple[str, str]]:
    """Each text message sent, as (to whom, what); read marks and typing indicators left out."""
    payloads = [call.kwargs["json"] for call in post.call_args_list]
    return [
        (payload.get("to"), (payload.get("text") or {}).get("body", ""))
        for payload in payloads
        if "status" not in payload
    ]


def _message(seq: int, sender: str, text: str) -> dict:
    return {"id": f"wamid.in.{seq}", "from": sender, "timestamp": "1760000000", "type": "text", "text": {"body": text}}


def _status(recipient: str, seq: int = 1) -> dict:
    return {"id": f"wamid.out.{seq}", "status": "delivered", "timestamp": "1760000100", "recipient_id": recipient}


def _change(channel: resolve.ResolvedChannel, **value) -> dict:
    metadata = {"display_phone_number": "60100000000", "phone_number_id": channel.phone_number_id}
    return {"field": "messages", "value": {"messaging_product": "whatsapp", "metadata": metadata, **value}}


def _post(*changes: dict) -> httpx.Response:
    payload = {"object": "whatsapp_business_account", "entry": [{"id": "2000000001", "changes": list(changes)}]}
    body = json.dumps(payload).encode()
    digest = hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()
    headers = {"Content-Type": "application/json", "X-Hub-Signature-256": f"sha256={digest}"}
    return client.post("/webhook/whatsapp", content=body, headers=headers)


def _on_file(channel: resolve.ResolvedChannel, key: str):
    with resolve.serving(channel):
        return user_store.get(key)


def _a_customer_of_the_retail_bot(channel: resolve.ResolvedChannel, key: str = CUSTOMER) -> None:
    with resolve.serving(channel):
        profile = user_store.get_or_create(key)
        profile.bot_id = "retail"
        user_store.save(profile)


# --- an admin number's message


def test_an_admin_message_is_a_command_even_where_the_channel_answers_nobody(channels, seen):
    assert _post(_change(NOBODY, messages=[_message(1, ADMIN, "hello")], contacts=[{"wa_id": ADMIN}])).status_code == 200

    assert [(to, body.split("\n")) for to, body in _sent(seen.post)] == [(ADMIN, USAGE_LINES)]
    seen.replied.assert_not_called()
    seen.typing.assert_not_called()
    seen.counted.assert_not_called()
    seen.enqueued.assert_not_called()
    assert [call.args[0] for call in seen.marked.call_args_list] == ["wamid.in.1"]
    assert _on_file(NOBODY, ADMIN) is None
    assert not session_store._daily_counts


def test_an_admin_message_is_not_the_bots_on_a_channel_that_answers_everyone(channels, seen):
    _a_customer_of_the_retail_bot(EVERYONE, ADMIN)

    assert _post(_change(EVERYONE, messages=[_message(1, f"+{ADMIN}", "#list")])).status_code == 200

    seen.replied.assert_not_called()
    seen.enqueued.assert_not_called()
    [(to, body)] = _sent(seen.post)
    assert to == ADMIN
    assert body.startswith("1) …0555 ")


def test_with_no_admin_numbers_the_same_number_is_a_customer(channels, seen):
    _a_customer_of_the_retail_bot(NO_ADMINS, ADMIN)

    assert _post(_change(NO_ADMINS, messages=[_message(1, ADMIN, "#list")])).status_code == 200

    seen.replied.assert_called_once()
    assert _sent(seen.post) == [(ADMIN, "We have three.")]
    assert [call.args[0] for call in seen.counted.call_args_list] == [ADMIN]
    assert "customer_message" in [call.args[0] for call in seen.enqueued.call_args_list]


def test_the_same_admin_message_twice_is_carried_out_once(channels, seen):
    message = _message(1, ADMIN, f"#hold {CUSTOMER}")

    _post(_change(EVERYONE, messages=[message]))
    _post(_change(EVERYONE, messages=[message]))

    assert len(_sent(seen.post)) == 1


def test_an_admin_message_logs_neither_number_nor_message_id_nor_words(channels, seen, caplog):
    caplog.set_level(logging.DEBUG)
    message = _message(7, ADMIN, f"#hold {CUSTOMER}")

    _post(_change(EVERYONE, messages=[message]))
    _post(_change(EVERYONE, messages=[message]))

    logged = "\n".join(
        record.getMessage()
        for record in caplog.records
        if record.name in (whatsapp_webhook.logger.name, admin_commands.logger.name)
    )
    for secret in (ADMIN, CUSTOMER, "wamid.in.7", "#hold"):
        assert secret not in logged


# --- receipts


def test_a_receipt_for_an_answer_to_an_admin_number_is_not_forwarded(channels, seen):
    statuses = [_status(ADMIN, 1), _status(f"+{ADMIN}", 2), _status(CUSTOMER, 3)]

    assert _post(_change(EVERYONE, statuses=statuses)).status_code == 200

    forwarded = [call.kwargs["status"]["wa_message_id"] for call in seen.enqueued.call_args_list]
    assert forwarded == ["wamid.out.3"]


@pytest.mark.parametrize(
    ("errors", "says"),
    [
        ([{"code": 131042, "title": f"Payment issue for {ADMIN}"}], "(error 131042)"),
        (None, "(error unknown)"),
        ([{"code": f"about {ADMIN}"}, "not an object"], "(error unknown)"),
    ],
)
def test_a_message_to_an_admin_number_that_failed_is_said_without_the_number(channels, seen, caplog, errors, says):
    failed = {**_status(ADMIN, 41), "status": "failed", "errors": errors}

    with caplog.at_level(logging.INFO, logger=whatsapp_webhook.logger.name):
        assert _post(_change(EVERYONE, statuses=[failed, _status(ADMIN, 42)])).status_code == 200

    seen.enqueued.assert_not_called()
    [line] = [record for record in caplog.records if record.name == whatsapp_webhook.logger.name]
    assert line.levelno == logging.ERROR
    assert f"channel {EVERYONE.id} " in line.getMessage() and says in line.getMessage()
    assert ADMIN not in caplog.text and "wamid.out.41" not in caplog.text


def test_with_no_admin_numbers_every_receipt_is_forwarded(channels, seen):
    assert _post(_change(NO_ADMINS, statuses=[_status(ADMIN)])).status_code == 200

    assert [call.args[0] for call in seen.enqueued.call_args_list] == ["delivery_status"]


# --- holding and giving back, as the customer sees it


def test_a_held_customer_is_not_answered_and_one_given_back_is(channels, seen, conversations):
    _a_customer_of_the_retail_bot(EVERYONE)

    _post(_change(EVERYONE, messages=[_message(1, ADMIN, f"#hold {CUSTOMER}")]))
    row = conversations.row(EVERYONE.id, CUSTOMER)
    assert (row.state, row.via, row.hold) == ("human", "admin", True)
    assert [call.args[0] for call in seen.enqueued.call_args_list] == ["handover_changed"]

    _post(_change(EVERYONE, messages=[_message(2, CUSTOMER, "how much is it?")]))
    seen.replied.assert_not_called()

    _post(_change(EVERYONE, messages=[_message(3, ADMIN, "#list")]))
    _post(_change(EVERYONE, messages=[_message(4, ADMIN, "#bot 1")]))
    assert conversations.row(EVERYONE.id, CUSTOMER).state == "ai"

    _post(_change(EVERYONE, messages=[_message(5, CUSTOMER, "how much is it?")]))
    seen.replied.assert_called_once()
    assert _sent(seen.post)[-1] == (CUSTOMER, "We have three.")
    to_admin = [body for to, body in _sent(seen.post) if to == ADMIN]
    assert to_admin[0] == "已挂起 …0501：30 天内 AI 不会回复。发 #bot 可随时交还。"
    assert to_admin[1].startswith("1) …0501 「how much is it?」 刚刚 [挂起]")
    assert to_admin[2] == "已交还 …0501 给 AI：顾客下一条消息由 AI 回复。"
    kinds = [call.args[0] for call in seen.enqueued.call_args_list]
    assert kinds.count("handover_changed") == 2


def test_a_number_with_no_customer_record_can_be_held_and_given_back(channels, seen, conversations):
    _post(_change(EVERYONE, messages=[_message(1, ADMIN, f"#hold {CUSTOMER}")]))
    assert conversations.row(EVERYONE.id, CUSTOMER).hold is True

    _post(_change(EVERYONE, messages=[_message(2, ADMIN, f"#bot {CUSTOMER}")]))

    assert conversations.row(EVERYONE.id, CUSTOMER).state == "ai"
    assert _on_file(EVERYONE, CUSTOMER) is None
    assert [body for _, body in _sent(seen.post)][-1] == "已交还 …0501 给 AI：顾客下一条消息由 AI 回复。"


def test_a_command_the_database_did_not_take_says_so(channels, seen, conversations):
    conversations.fail_writes = True

    _post(_change(EVERYONE, messages=[_message(1, ADMIN, f"#hold {CUSTOMER}")]))

    assert _sent(seen.post) == [(ADMIN, "指令没有执行成功，请稍后再试。")]
    seen.enqueued.assert_not_called()


def test_a_customer_store_skipping_redis_says_so(channels, seen, conversations):
    with patch.object(user_store, "offline", return_value=True):
        _post(_change(EVERYONE, messages=[_message(1, ADMIN, "#list")]))

    assert _sent(seen.post) == [(ADMIN, "指令没有执行成功，请稍后再试。")]
