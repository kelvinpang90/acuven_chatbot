from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8")

    # The commit this image was built from, baked in by backend/Dockerfile's
    # GIT_SHA build arg. /health reports it so the deploy workflow can tell the
    # new version is the one answering.
    git_sha: str = "unknown"

    # `demo` or `production` (DESIGN.md section 4, CHAT-TASK-005). The empty
    # default is not a third instance: `instance.check` refuses it at startup,
    # so a production box that forgot this line cannot come up as a demo. It is
    # not validated here because that would make importing the app fail too.
    chatbot_env: str = ""

    anthropic_api_key: str = ""
    # The model every bot answers with, unless a bot's JSON names one of its own.
    # Haiku by default (2026-09-14, the owner's call on cost), 5.5 in place of 4.5
    # since 2026-12-20: a tenth of its price per token. Until 2026-09-14 each bot
    # hard-coded its model and this setting was dead weight -- see
    # test_no_bot_names_a_model_so_the_setting_decides_them_all.
    anthropic_model: str = "claude-haiku-5-5"

    # Transcription (task 36). Declared ahead of the code that reads it because
    # an undeclared key with a value in `.env` is not ignored -- it fails
    # validation and the process does not start. (An undeclared key with an
    # empty value is dropped, which is why the leftover DEMO_ACCESS_PASSWORD on
    # the VPS is harmless and this one would not have been.)
    openai_api_key: str = ""
    # Which model listens to the voice notes. Settable because the one thing that
    # cannot be tested from here is how well it handles a Malaysian customer
    # switching between three languages in one sentence -- if the real-phone run
    # says badly, the answer should be an env var rather than a code change.
    # `gpt-transcribe` since 2026-12: OpenAI shuts `whisper-1` down on
    # 2027-02-26, and the `gpt-4o-transcribe` family with it.
    transcription_model: str = "gpt-transcribe"

    whatsapp_access_token: str = ""
    whatsapp_phone_number_id: str = ""
    whatsapp_verify_token: str = ""
    whatsapp_app_secret: str = ""
    whatsapp_daily_msg_limit: int = 100
    # The published Flow that asks for a name, a date and a property (task 24).
    # Empty is a supported state, not a broken one: the bot then walks the same
    # three questions in chat instead of opening a form. That is the degrade path
    # the plan asks for, and it is also what every test and the web chat line
    # get, since neither has a Flow to open.
    whatsapp_flow_id: str = ""
    # "draft" lets a Flow that has not been published yet be opened by whoever
    # owns the Meta app, which is the only way to try one before committing to
    # it. Anything else is sent as a normal published Flow. Meta rejects `draft`
    # for a Flow that IS published, so this has to go back to "published" after
    # the Flow goes live -- hence a setting rather than a constant.
    whatsapp_flow_mode: str = "published"
    # Meta will hand us documents up to 100MB; anything past this is bigger than we
    # can put in front of the model, so refuse it before pulling it into memory.
    # Five is Anthropic's own ceiling for a single image, which is what this cap
    # was sized against.
    whatsapp_media_max_bytes: int = 5 * 1024 * 1024
    # A PDF is not an image and does not belong under the same number: scene 2b
    # asks the customer to pull out a file of their own on the spot, and a scanned
    # brochure is comfortably past five megabytes. Anthropic takes 32MB per
    # request, base64 costs a third on top, so sixteen raw lands safely inside it.
    whatsapp_document_max_bytes: int = 16 * 1024 * 1024
    # How long after an order the customer's phone buzzes (task 19). A setting
    # rather than a constant because it is a piece of stagecraft: too short and
    # it looks like part of the reply, too long and the room has moved on. The
    # number that reads as "it did that by itself" is found in front of an
    # audience, not here.
    push_delay_seconds: float = 30.0
    # How long a handover survives without the person doing anything (task 20).
    # A setting for the same reason the push delay is one: it is a judgement
    # about how a room behaves, not a technical constant. It was two hours, for
    # a demo watched continuously. From task 42.2 it is a day: colleagues answer
    # these visitors from the workbench, and a reply there keeps the bot quiet
    # for 24 hours after it. There is one takeover for the console and the
    # workbench, so the console's is a day too.
    # A rehearsal where you want to watch it lapse still wants about a minute.
    handover_idle_seconds: float = 24 * 60 * 60
    # The number autoplay (task 29) talks as. Nobody's phone: it only ever goes
    # down the web chat, which sends nothing to a handset. The first run opens an
    # ERP account under it and every later run finds that account again, which
    # is why it is fixed rather than fresh each time -- a new number per run
    # would leave a new trade account behind per run.
    autoplay_phone: str = "60100000029"

    # 微信客服 (WeCom customer service). All four are secrets and all four default
    # to empty for the same reason the back-office passwords do -- this repository
    # is public. Empty is also what the callback route checks to decide the
    # channel is simply not configured, which is the state every deployment but
    # the demo one is in.
    #
    # Nothing has ever filled these in, and on this account nothing can: calling
    # any 微信客服 API needs a trusted-IP allowlist, which cannot be configured
    # without a domain filed to the enterprise, which a Malaysian domain on an
    # overseas VPS cannot be. tasks/wecom-kf-plan.md has the whole chain and what
    # a filing would cost. Until then the callback route answers 503 and this
    # channel is inert.
    wecom_corpid: str = ""
    wecom_secret: str = ""
    wecom_token: str = ""
    wecom_encoding_aes_key: str = ""

    # The two back offices the retail demo reads and writes. Neither offers an API
    # key, only an email and a password, so those come from the environment and have
    # no default: this repository is public, and a default here is a published
    # password. The base URLs are not secrets and stay.
    erp_base_url: str = "https://erp.acuventech.com"
    erp_email: str = ""
    erp_password: str = ""

    crm_base_url: str = "https://crm.acuventech.com"
    crm_email: str = ""
    crm_password: str = ""

    # Every WhatsApp visitor's conversation, pushed to the CRM's inbox (task
    # 40.1, `services/crm_events.py`). Off by default: switched off, nothing is
    # queued and no thread starts, so deploying this changes nothing until the
    # CRM side is live and both ends hold the same secret. Switched on without
    # REDIS_URL or the secret, it says so once at startup and stays off.
    crm_events_enabled: bool = False
    # Not a secret, and only reachable inside the Docker networks the two
    # containers share -- the container name is the one infra_nginx proxies to.
    crm_events_url: str = "http://crm_os-backend-1:8000/internal/chatbot/events"
    # The HMAC key, the same value as the CRM's CHATBOT_EVENTS_SECRET. This
    # repository is public: never give it a default.
    crm_events_secret: str = ""
    # The other direction (CHAT-TASK-103): the CRM telling us that a visitor's
    # owner changed, POST /internal/crm/owner in `routers/internal_crm.py`, and
    # nothing else. Checks the CRM's CHATBOT_SEND_SECRET, which must be a
    # different value from the one above. Empty means that notice is refused
    # with 503 -- there is no separate switch.
    # The previous key is only for rotating: either one passes while both are set.
    crm_send_secret: str = ""
    crm_send_secret_previous: str = ""

    # Each model call's tokens, reported to ai_billing_hub
    # (DESIGN_BILLING_USAGE.md B-6 and 4.4, `services/usage_report.py`). Text on
    # purpose, not a bool: a bool setting written wrong stops the whole process,
    # and billing must never take the customer service down (B-7). The module
    # reads it: `true` is on, empty or `false` off, anything else a mistake that
    # leaves it off and fails the switch check. The client's own seven
    # ACUVEN_BILLING_* variables are read from the environment by the package,
    # not here.
    billing_report_enabled: str = ""
    # On the production instance, the one tenant whose usage is reported: one
    # set of credentials is one billing project (4.3). Not read on the demo one.
    billing_tenant_slug: str = ""
    # The model called through ai_billing_hub's standard interface instead of
    # Anthropic directly (DESIGN_AI_INTERFACE.md 3.1, `services/ai_client.py`).
    # The switch is text for the same reason as BILLING_REPORT_ENABLED's, and
    # read by that module: `true` is on, empty or `false` off, anything else a
    # mistake that reads as off and refuses to start (K-2). The address ends at
    # /anthropic; the client id and the key are the hub project's. The tenant
    # is read on the production instance only: the one whose channels may use
    # the key. This repository is public: never give the key a default.
    ai_hub_enabled: str = ""
    ai_hub_base_url: str = ""
    ai_hub_client_id: str = ""
    ai_hub_api_key: str = ""
    ai_hub_tenant_slug: str = ""
    # The key the CRM signs its one-time workbench login tokens with
    # (DESIGN_CRM_LINK.md section 6.2, `routers/workbench.py`'s
    # POST /api/workbench/session/crm), the same value as the CRM's
    # CHATBOT_LOGIN_SECRET. Empty means no CRM token is ever accepted. The
    # previous key is only for rotating, as with crm_send_secret: either one
    # passes while both are set, and the previous one alone counts for nothing.
    # This repository is public: never give either a default.
    crm_login_secret: str = ""
    crm_login_secret_previous: str = ""

    # The shared infra_redis, where customer profiles live. Empty on purpose:
    # unset means "keep everything in memory", which is how this service ran
    # before there was a Redis and how it has to keep running if there is not
    # one. Both compose files set it.
    redis_url: str = ""

    # The shared infra_mysql, where the audit log lives: every message, every
    # tool call, every token bill, kept past the seven days Redis gives a profile
    # and past the 200 events the console holds in memory. Since CHAT-007 it is
    # also the instance's own database, holding the tenant tables and the record
    # of which instance it belongs to, and a served app needs it: the lifespan
    # refuses to start without it (`tenancy.db.check_database`). The default
    # stays empty so that importing the app, and the test suite, need no
    # database; there the audit log is simply off.
    # Shape: mysql://user:password@infra_mysql:3306/ai_chatbot
    mysql_url: str = ""

    # A second database on the same infra_mysql, where the property and food
    # demos keep their own back office (task 22). Separate from the audit log's
    # because the two have opposite lifecycles: the audit log is a record kept on
    # purpose, and this is demo state that wants truncating between showings.
    # Unset means those verticals have no back office -- but unlike the audit
    # log, which goes quietly dark, the first call says so out loud, because a
    # booking that silently went nowhere is worse than one that failed.
    # Shape: mysql://user:password@infra_mysql:3306/ai_chatbot_verticals
    verticals_mysql_url: str = ""

    # The key the tenant credentials are encrypted with in the database
    # (CHAT-TASK-008, `tenancy/vault.py`): 32 random bytes, base64. This
    # repository is public: never give it a default. Empty is not checked at
    # startup -- the demo deployment has none yet -- only encrypting or
    # decrypting refuses. The previous key is only for rotating, as with
    # crm_send_secret: values it opens are still read, and `vault.reencrypt`
    # moves them onto the current one.
    chatbot_secrets_key: str = ""
    chatbot_secrets_key_previous: str = ""

    # Where a coexistence number's sync -- chat history and contacts, as Meta
    # sent them -- is kept (CHAT-TASK-022, `channels/coexistence.py`), under
    # {instance}/{channel id}/. The same default as aichat's setting of this
    # name. Nothing creates or checks it at import or at startup: the first
    # record does, and a deployment without coexistence numbers never needs it.
    # Meta sends the first sync once, so where it is used it has to be a
    # mounted volume.
    coexistence_dir: str = "/data/coexistence"

    # The originals of the photos, voice notes, videos, stickers and files in a
    # conversation (DESIGN_FULL_RECORD.md 4.1, M-7; `services/message_media.py`).
    # Off by default: the privacy page still says nothing is written to disk,
    # and it is changed first. Off, nothing is registered or fetched.
    media_store_enabled: bool = False
    # Where they are kept, under {instance}/{channel id}/{month}/. It has to be a
    # mounted volume, and is never created: a directory that is not there is
    # the volume not mounted, and writing on would fill the container's own disk.
    media_dir: str = "/data/media"

    # The staff workbench's sign-in under /api/workbench/ (CHAT-TASK-045,
    # DESIGN_WORKBENCH.md section 4.2): logging in, the session, logging out
    # and changing one's password. Off by default on both instances; off, none
    # of its routes is mounted. Before turning it on, the source address the
    # backend sees must be each visitor's own: lockouts are keyed on it
    # (section 4.4, W-17).
    workbench_enabled: bool = False
    # The model that sorts a conversation asking for a person into one of the
    # tenant's categories (CHAT-TASK-054, DESIGN_WORKBENCH.md 7.1 step 2, D-12):
    # `workbench/classify.py`. Empty means the same model the bots answer with.
    assignment_classify_model: str = ""

    # The web chat window's endpoints under /api/widget/ (CHAT-TASK-168,
    # DESIGN_WEB_CHAT.md W-6): `routers/widget.py`. Off by default on both
    # instances; off, none of its routes is mounted and every path is a 404.
    web_chat_enabled: bool = False

    # The business systems a tenant is connected to (DESIGN_INTEGRATION.md
    # I-10 and 15.11, `integrations/refresh.py`). Off by default on both
    # instances; off, no thread fetches a manifest and nothing more is checked
    # at startup or before a deploy. On, it needs WEB_CHAT_ENABLED,
    # CHATBOT_SECRETS_KEY and REDIS_URL, or the app refuses to start.
    business_systems_enabled: bool = False

    # Guards everything under /console: the live tool feed, and from task 37.1
    # the audit log behind it. Empty means the console is closed rather than
    # open -- the opposite of how the chat routes read an empty password, and
    # deliberately so. The chat side shows a stranger a demo; this side shows
    # them every customer's transcript, real ERP order data included. A
    # deployment that forgets to set this should lose a feature, not leak.
    console_token: str = ""

    # The director's console. Until task 12 nothing forwarded /console/, so the
    # tool feed was protected by being unreachable; now that nginx forwards it,
    # that accident is gone and this is the only thing between the public and a
    # live stream of ERP orders and customer records. Empty means the stream
    # refuses everyone -- an unset secret must never read as "no gate needed".
    # This is deliberately not a revival of the site-wide password removed on
    # 2026-09-05: the customer's chat stays open, only this stream is closed.
    console_token: str = ""


settings = Settings()
