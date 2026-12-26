"""Whether a customer is asking for a person, and what the web chat answers when they are.

Moved out of the WhatsApp webhook unchanged (CHAT-TASK-166): the web chat asks
the same question of a visitor's words before it asks the model anything
(DESIGN_WEB_CHAT.md 5.1 step 7), and a second copy of these rules would be one
that missed the next round of review.
"""
from __future__ import annotations

import re

from app.services.language import Localized

# Asking for a person, in the words a customer actually uses -- and only when
# they are actually asking. A floor under the `request_human_help` tool, never a
# replacement for it: the tool is where judgement lives, and the model reads
# "能不能帮我转接一下人工" the way a person does. This only has to catch the
# unambiguous cases without catching anything else.
#
# It has now been wrong in both directions, which is the argument for keeping it
# narrow and giving every bot the tool:
#
#   round 1, bare words as substrings -- 人工智能 ("artificial intelligence")
#            contains 人工, so "is this an AI?" muted the bot for seven days
#   round 2, fixed phrases -- 23 of 25 realistic phrasings missed, 转接人工
#            among them, which is how every Malaysian bank chat words it
#
#   round 3, the nouns near a verb -- "I want an AI agent for my shop" and
#            "你是真人吗？" silenced the bot for a day, and Acuven sells AI
#            agents: its own customers ask about bots, agents and people
#
# So: the words of asking right beside the noun, or a message that is little but
# the noun. And a message that may be about the product, or says no to a person,
# is left to the model (`NOT_OURS_TO_JUDGE`), which can tell "AI 答不了能转人工吗"
# from the same words meant for us; "no more bot, get me a person" it hands over
# by the tool.
HUMAN_REQUEST = re.compile(
    r"""
    (?:[转轉]\s*接?|接|找|[换換]|叫|[联聯][系繫]|我(?:现在|現在)?(?:想|需)?要|(?:^|[\s，,。！!])要|有(?:没有|沒有)?)
      \s*(?:到|给|給|个|個|一个|一個|一下|一位|位|你们的?|您们的?)*\s*
      (?:人工|真人)(?:客服|服务|服務|同事)?          # 转人工 / 找真人 / 有真人客服吗
      (?=\s*(?:$|[，。！？、,.!?~]|吗|嗎|吧|呢|啊|了|谢|謝|可以|行|好|帮|幫|来|來|跟|和|聊|谈|談|说|說|处理|處理))
  | (?:跟|和|与|與)\s*(?:人工|真人)(?:客服)?\s*(?:聊|谈|談|说|說|讲|講|沟通|溝通|对话|對話)
  | (?:人工|真人)(?:客服|服务|服務)?\s*(?:在吗|在嗎|在不在|在么)
  | ^\W*(?:(?:你好|您好|在吗|在嗎|hi|hello)\W*)?(?:人工|真人)(?:客服|服务|服務)?\W*(?:谢谢|謝謝)?\W*$
  | [转轉]\s*接?\s*(?:客服|专员|專員)               # 转接客服
  | (?:\b(?:speak|talk)|(?<!\ba\s)(?<!\bthe\s)(?<!\bthis\s)\bchat)\s+(?:directly\s+)?(?:to|with)\s+
      (?:(?:a|an|the|your|any|some|real|live|actual|human|customer\s+service)\s+){0,4}
      (?:human|agent|person)\b(?!\s+(?:resources?|in\s+charge))
  | (?:\b(?:connect|transfer|escalate|put)\s+(?:me|us|this)\s+(?:through\s+)?(?:to|with)\s+
        | ^\W*(?:please\s+|pls\s+)?transfer\s+to\s+
        | \b(?:get|give)\s+(?:me|us)\s+)
      (?:(?:a|an|the|your|any|some|real|live|actual|human|customer\s+service)\s+){0,4}
      (?:human|agent|person)\b
      (?=\s*(?:$|[,.!?]|please|pls|now|right\s+now|asap|instead|who\s+can|to\s+(?:help|talk|speak)))
  | \b(?:need|want)\s+(?:a\s+|an\s+)?(?:human|(?:real|live|actual)\s+(?:person|agent|human))\b
      (?=\s*(?:$|[,.!?]|please|pls|now|agent|help|to\s+(?:help|talk|speak)))
  | ^\W*(?:(?:a|real|live|human|customer\s+service)\s+)*(?:human|agent|person)\W*(?:please|pls|now)?\W*$
  | \b(?:cakap|bercakap|berbual|chat|hubungkan|sambungkan)\b[\s\w]{0,20}
      \b(?:manusia|orang\s+sebenar|wakil)\b         # Malay: a human being, a real person, a representative
    """,
    re.IGNORECASE | re.VERBOSE,
)
# What marks a message as one the keywords do not judge: it speaks of bots, of a
# system or its customers ("顾客可以转客服吗"), or says it does not want a person.
NOT_OURS_TO_JUDGE = re.compile(
    r"""
    (?<![a-z])(?:ai|(?:chat)?bots?)(?![a-z]) | [机機]器人 | 人工智能 | 人工智慧 | 智能客服
  | (?:系统|系統).{0,6}(?:能|可以|会|會|支持) | [顾顧]客 | 客[户戶人] | 用[户戶] | [买買]家 | [访訪]客
  | (?:[软軟]件|平[台臺]|[设設]置|功能|whatsapp)[^，。！？,.!?\s]{0,6}[转轉]
  | 不用 | 不要 | 不想 | 不需要 | 无需 | 無需 | (?:怎么|怎麼|怎样|怎樣|如何)[转轉]
  | \b(?:users|clients|visitors|feature)\b | \bcustomers?\b(?!\s+(?:service|support|care)) | \b(?:it|your\s+system|the\s+system)\s+(?:can|will|transfers?)\b
  | \b(?:can|does|will|could)\s+(?:it|(?:your|the|this)\s+(?:system|app|software))\b
  | \b(?:don['’]?t|do\s+not|no\s+need|not)\s+(?:need\s+|want\s+|have\s+)?(?:to\s+)?(?:speak|talk|chat|human|a\s+human|an\s+agent|transfer|connect)
  | (?<!khidmat\s)\bpelanggan\b | \b(?:tak|tidak)\s+(?:nak|mahu|perlu)\b
    """,
    re.IGNORECASE | re.VERBOSE,
)

# What the web chat says, instead of asking the model, to a visitor who asked
# for a person (DESIGN_WEB_CHAT.md 5.1 step 7). Word for word the `human` line
# of docs/design/web-chat/COPY.md: nobody is watching the web chat, so the only
# way to a person is the WhatsApp button the window puts under this line -- and
# the team there starts from nothing, which is why it asks them to say it again.
WEB_CHAT_REPLY = Localized(
    zh="您可以到 WhatsApp 找我们的同事。那边看不到这里的对话，请在那边再说一下您的需求。",
    en="You can talk to our team on WhatsApp. They won’t see this chat there, so please tell them what you need.",
    ms="Anda boleh hubungi pasukan kami di WhatsApp. Mereka tidak nampak sembang ini, jadi sila beritahu mereka apa yang anda perlukan.",
)


def asked_for_a_person(text: str) -> bool:
    """Whether the customer has asked to stop talking to a machine.

    Matched inside the message rather than against the whole of it, unlike
    `menu`: nobody types this on its own, they type "can I speak to a human
    please". See `HUMAN_REQUEST` for what three rounds of review taught this about
    being wrong in each direction.
    """
    said = " ".join(text.split())
    return HUMAN_REQUEST.search(said) is not None and NOT_OURS_TO_JUDGE.search(said) is None
