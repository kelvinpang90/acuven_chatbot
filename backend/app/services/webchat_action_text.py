"""The fixed words of a write's card, and which of them a state is filed with (CHAT-TASK-196).

DESIGN_INTEGRATION.md 15.6 and 15.14; the lines are docs/design/web-chat/COPY.md's
"确认卡与会员身份" section, word for word, in its three languages. Only the
lines the backend gives are here: what is filed in the conversation once a
card's state is known, and the four a sentence is answered with when it makes
a card or is held back (`ask`, `one`, `wait`, `first`), which the answering
flow files as it files any answer.

What is filed is the top line and, below it after a line break, its
explanation; nothing the business system wrote. Each state is filed at one
moment only (15.14's table), so never twice:

- after "confirm" or "check again", the status having changed: `pending`
  with `pending2` (a member) or `pending3` (anonymous); `done`; `failed` with
  `CONFLICT` `changed`, any other `refused`; `unknown` `unsure` with
  `unsure2`, or `late` when it cannot be checked again; a card the press
  cancelled, `changed` for `RISK_CHANGED`, `shut` for `CLOSED`, `cancelled`
  for none (`after_confirm`, CHAT-TASK-197's);
- the customer pressing "cancel": `cancelled` (`after_cancel`);
- "seen" written: `approved`, `rejected`, and `lapsed` and `expired` with
  `again`; `done` and `failed` none (`after_seen`).

A language not one of the three is English, as the window's is.
"""
from __future__ import annotations

from app.services.language import EN, MS, ZH, Localized

# docs/design/web-chat/COPY.md, "确认卡与会员身份": the keys the backend gives.
LINES: dict[str, Localized] = {
    "pending": Localized(
        zh="已提交，等工作人员确认",
        en="Submitted, waiting for our team",
        ms="Dihantar, menunggu staf kami",
    ),
    "pending2": Localized(
        zh="有结果会显示在这里。关掉窗口也没关系，之后登录网站再打开就看得到。",
        en="The result will show here. If you close the chat, sign in and open it again later to see it.",
        ms="Keputusan akan dipaparkan di sini. Jika anda tutup sembang, log masuk dan buka semula nanti untuk melihatnya.",
    ),
    "pending3": Localized(
        zh="有结果会显示在这段对话里。",
        en="The result will show here, in this chat.",
        ms="Keputusan akan dipaparkan di sini, dalam sembang ini.",
    ),
    "done": Localized(zh="已办好", en="Done", ms="Selesai"),
    "refused": Localized(zh="没有办成", en="This couldn’t be done", ms="Tidak dapat dilakukan"),
    "refused2": Localized(
        zh="什么都没有改动。想再办，请再说一次。",
        en="Nothing was changed. To try again, just ask again.",
        ms="Tiada apa-apa diubah. Untuk cuba lagi, minta sekali lagi.",
    ),
    "changed": Localized(
        zh="内容有变，没有提交",
        en="Details changed, nothing was submitted",
        ms="Butiran berubah, tiada apa-apa dihantar",
    ),
    "changed2": Localized(
        zh="请再说一次，我们会照最新的内容重新核对。",
        en="Please ask again and we’ll check the latest details.",
        ms="Sila minta sekali lagi dan kami akan semak butiran terkini.",
    ),
    "shut": Localized(
        zh="现在办不了，没有提交",
        en="Not available now, nothing was submitted",
        ms="Tidak tersedia sekarang, tiada apa-apa dihantar",
    ),
    "shut2": Localized(
        zh="请稍后再试，或到 WhatsApp 找真人。",
        en="Please try again later, or talk to a person on WhatsApp.",
        ms="Sila cuba lagi nanti, atau hubungi staf kami di WhatsApp.",
    ),
    "expired": Localized(
        zh="已过期，没有提交",
        en="Expired, nothing was submitted",
        ms="Tamat tempoh, tiada apa-apa dihantar",
    ),
    "again": Localized(
        zh="还想办的话，请再说一次。",
        en="If you still want this, just ask again.",
        ms="Jika masih mahu, minta sekali lagi.",
    ),
    "cancelled": Localized(
        zh="已取消，没有提交",
        en="Cancelled, nothing was submitted",
        ms="Dibatalkan, tiada apa-apa dihantar",
    ),
    "unsure": Localized(
        zh="不确定有没有提交成功",
        en="We’re not sure this was submitted",
        ms="Kami tidak pasti ini telah dihantar",
    ),
    "unsure2": Localized(
        zh="请先不要重新申请，按「再查一次」。",
        en="Please don’t ask for it again yet. Check again first.",
        ms="Jangan minta semula dahulu. Semak semula dulu.",
    ),
    "late": Localized(
        zh="请到 WhatsApp 问我们的同事，有没有提交成功。",
        en="Please ask our team on WhatsApp whether it went through.",
        ms="Sila tanya staf kami di WhatsApp sama ada ia berjaya dihantar.",
    ),
    "approved": Localized(zh="已批准", en="Approved", ms="Diluluskan"),
    "rejected": Localized(zh="没有批准", en="Not approved", ms="Tidak diluluskan"),
    "lapsed": Localized(
        zh="申请过期了，没有办理",
        en="The request expired before it was approved",
        ms="Permohonan tamat tempoh sebelum diluluskan",
    ),
    "ask": Localized(
        zh="请核对下面的内容，按「确认」才会提交。",
        en="Please check the details below. Nothing is submitted until you press Confirm.",
        ms="Sila semak butiran di bawah. Tiada apa-apa dihantar sehingga anda tekan Sahkan.",
    ),
    "one": Localized(
        zh="一次只能办一件，其余的请办完这件再说。",
        en="I can only do one at a time. Ask me for the rest after this one.",
        ms="Saya hanya boleh buat satu pada satu masa. Minta yang lain selepas ini.",
    ),
    "wait": Localized(
        zh="上一次的申请还在提交，请稍等。",
        en="Your last request is still being submitted. Please wait a moment.",
        ms="Permohonan terakhir anda masih dihantar. Sila tunggu sebentar.",
    ),
    "first": Localized(
        zh="上一次的申请还不确定有没有提交成功，请先按下面的「再查一次」。",
        en="We’re still not sure your last request went through. Please press Check again below first.",
        ms="Kami masih tidak pasti permohonan terakhir anda telah dihantar. Sila tekan Semak semula di bawah dahulu.",
    ),
}

# The codes that pick a line (15.6): the business system's for "the details changed", and our own two.
CONFLICT = "CONFLICT"
RISK_CHANGED = "RISK_CHANGED"
CLOSED = "CLOSED"


def language_of(value: object) -> str:
    """The record's language, or English for anything but the window's three."""
    return value if value in (EN, ZH, MS) else EN


def line(key: str, language: object) -> str:
    """One line in the record's language."""
    return LINES[key].pick(language_of(language))


def words(keys: tuple[str, ...], language: object) -> str:
    """The top line and its explanation, a line break between them."""
    return "\n".join(line(key, language) for key in keys)


# --- which lines a state is filed with


def confirm_keys(status: str, error_code: str | None, *, member: bool, can_recheck: bool) -> tuple[str, ...] | None:
    """The lines a card is filed with once "confirm" or "check again" changed its status; None for none.

    `can_recheck` is the card's own (15.13): an `unknown` that cannot be
    checked again, late or with its capability closed, has `late` below
    `unsure` instead of `unsure2`.
    """
    if status == "pending":
        return ("pending", "pending2" if member else "pending3")
    if status == "done":
        return ("done",)
    if status == "failed":
        return ("changed", "changed2") if error_code == CONFLICT else ("refused", "refused2")
    if status == "unknown":
        return ("unsure", "unsure2" if can_recheck else "late")
    if status == "cancelled":
        if error_code == RISK_CHANGED:
            return ("changed", "changed2")
        if error_code == CLOSED:
            return ("shut", "shut2")
        return ("cancelled",)
    return None


def cancel_keys(status: str) -> tuple[str, ...] | None:
    """The lines a card the customer cancelled is filed with; None for one that was not (an expired one)."""
    return ("cancelled",) if status == "cancelled" else None


def seen_keys(status: str) -> tuple[str, ...] | None:
    """The lines a result is filed with when "seen" is written for it; `done` and `failed` have none."""
    if status in ("approved", "rejected"):
        return (status,)
    if status in ("lapsed", "expired"):
        return (status, "again")
    return None


def after_confirm(
    status: str, error_code: str | None, *, member: bool, can_recheck: bool, language: object
) -> str | None:
    keys = confirm_keys(status, error_code, member=member, can_recheck=can_recheck)
    return None if keys is None else words(keys, language)


def after_cancel(status: str, language: object) -> str | None:
    keys = cancel_keys(status)
    return None if keys is None else words(keys, language)


def after_seen(status: str, language: object) -> str | None:
    keys = seen_keys(status)
    return None if keys is None else words(keys, language)


# --- the four a sentence making a card is answered with (CHAT-TASK-197's)


def ask(language: object, *, more: bool = False) -> str:
    """A card made: `ask`, and `one` after it when the model asked for more than one write."""
    return words(("ask", "one") if more else ("ask",), language)


def wait(language: object) -> str:
    """Held back by a card still `sending` (C-3)."""
    return line("wait", language)


def first(language: object) -> str:
    """Held back by a card still `unknown` that can be checked again (C-3)."""
    return line("first", language)
