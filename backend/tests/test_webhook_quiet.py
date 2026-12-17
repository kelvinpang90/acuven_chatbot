"""Every way into the webhook asks one function whether a person has the conversation (CHAT-TASK-021).

`whatsapp_webhook._person_has_it` is the one place the bot decides to say
nothing. It asks `answering.silent`, which on a channel that does not assign is
`handover.active` (CHAT-TASK-067; the channel that assigns is in
test_webhook_assignment.py). So these replace it
rather than take a conversation over: each path has to go quiet on its answer
alone, with no row behind it.
"""
import inspect
from unittest.mock import Mock, patch

from app.routers import whatsapp_webhook
from app.routers.whatsapp_webhook import dispatch_message
from app.services import llm
from app.services.language import Localized
from app.services.user_store import user_store
from app.session_store import session_store
from app.tools import realestate

PHONE = "60123450021"


def _customer(bot_id: str | None = "retail"):
    profile = user_store.get_or_create(PHONE)
    profile.bot_id = bot_id
    user_store.save(profile)
    return profile


def _message(kind: str, block: dict, seq: int = 1) -> dict:
    return {"id": f"wamid.quiet.{PHONE}.{seq}", "from": PHONE, "type": kind, kind: block}


def _a_person_has_it():
    return patch.object(whatsapp_webhook, "_person_has_it", return_value=True)


def test_the_webhook_asks_handover_in_one_place_only():
    source = inspect.getsource(whatsapp_webhook)

    assert source.count("answering.silent(") == 1
    assert "return answering.silent(key, profile)" in inspect.getsource(whatsapp_webhook._person_has_it)


def test_phase_0_a_person_has_it_while_a_round_is_in_progress():
    profile = _customer()
    with patch.object(whatsapp_webhook.handover, "active", return_value=True) as active:
        assert whatsapp_webhook._person_has_it(profile) is True
    active.assert_called_once_with(profile)


def test_an_unsupported_message_says_nothing():
    _customer()
    with _a_person_has_it():
        sent = dispatch_message(_message("sticker", {"id": "media-stk-1"}))

    assert sent == []


def test_a_canned_apology_says_nothing():
    _customer()
    with _a_person_has_it(), \
            patch.object(session_store, "check_and_increment_daily_count", return_value=False):
        sent = dispatch_message(_message("text", {"body": "hello?"}))

    assert sent == []


def test_a_text_message_says_nothing_and_the_model_is_not_asked():
    _customer()
    with _a_person_has_it(), patch.object(llm, "get_reply", return_value="(the bot should not answer)") as get_reply:
        sent = dispatch_message(_message("text", {"body": "how much are they?"}))

    assert sent == []
    get_reply.assert_not_called()


def test_a_tapped_list_row_says_nothing():
    _customer(bot_id=None)
    with _a_person_has_it():
        sent = dispatch_message(
            _message("interactive", {"type": "list_reply", "list_reply": {"id": "retail", "title": "Retail"}})
        )

    assert sent == []


def test_a_tapped_button_says_nothing():
    _customer()
    with _a_person_has_it():
        sent = dispatch_message(
            _message("interactive", {"type": "button_reply", "button_reply": {"id": "qq:0", "title": "Do you deliver?"}})
        )

    assert sent == []


def test_a_submitted_form_says_nothing_and_is_still_booked():
    _customer()
    reply = {"response_json": "{}"}
    with _a_person_has_it(), \
            patch.object(realestate, "book_from_form", Mock(return_value="booked")) as booked, \
            patch.object(llm, "get_reply", return_value="(the bot should not answer)") as get_reply:
        sent = dispatch_message(_message("interactive", {"type": "nfm_reply", "nfm_reply": reply}))

    assert sent == []
    booked.assert_called_once()
    assert booked.call_args.args[0] == reply
    get_reply.assert_not_called()


def test_the_answer_is_dropped_when_a_person_has_it_by_the_time_the_model_is_done():
    """The check after the model answers goes through the same function: free
    before the model was asked, taken by the time it answered."""
    _customer()
    with patch.object(whatsapp_webhook, "_person_has_it", side_effect=[False, True]) as asked, \
            patch.object(llm, "get_reply", return_value="Sorry, I'm not sure.") as get_reply:
        sent = dispatch_message(_message("text", {"body": "can you do it or not"}))

    assert sent == []
    get_reply.assert_called_once()
    assert asked.call_count == 2
    history = [m.content for m in user_store.get(PHONE).history]
    assert "can you do it or not" in history
    assert "Sorry, I'm not sure." not in history


def test_a_refused_form_is_not_asked_for_in_the_chat():
    _customer()
    fallback = Localized(zh="请告诉我时间。", en="Which day suits you?", ms="Hari apa sesuai?")
    with _a_person_has_it(), patch.object(whatsapp_webhook.whatsapp, "send_raw") as send:
        whatsapp_webhook._say_instead_of_the_form({"to": PHONE}, fallback, RuntimeError("blocked"))

    send.assert_not_called()
    assert user_store.get(PHONE).history == []
