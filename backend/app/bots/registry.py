"""The bots, read per tenant from the instance's database (CHAT-TASK-028).

DESIGN.md sections 5.1 and 5.3: a bot is a row of the `bot` table, its whole
`BotConfig` in the `config` column, and a tenant's bots are the ones that are
`active`. Nothing is read at import; a tenant's bots are read when asked for and
kept for at most `CACHE_SECONDS`, so a bot imported or disabled through the
tenant services is in effect within that long without a restart.

Every read goes through `read_bots`, and that through the runtime engine of
app.tenancy.db. A read that fails is raised to the caller: a database that
cannot be read is not a tenant with no bots.

`get_bot` and `list_bots` keep their signatures for the callers that predate
tenants, and mean the Demo's industry demo tenant (CHAT-TASK-011). The webhook
asks `tenant_bot` for the bot of a channel that has one, and these two only
where the customer picks from the menu.
"""
from __future__ import annotations

import time
from pathlib import Path

import sqlalchemy as sa
from pydantic import BaseModel

from app.config import settings
from app.tenancy import db as tenancy_db
from app.tenancy.models import Bot, Tenant

DATA_DIR = Path(__file__).parent / "data"

ACTIVE = "active"
# The instance that has no industry demo tenant (DESIGN.md section 5.5).
PRODUCTION = "production"
# How long one tenant's bots, once read, are answered from memory.
CACHE_SECONDS = 5.0


class LocalizedText(BaseModel):
    zh: str
    en: str
    ms: str


class BotConfig(BaseModel):
    id: str
    name: LocalizedText
    # The row title on the WhatsApp demo menu: Chinese and English side by side,
    # written to fit WhatsApp's 24-character cap. Its own field rather than the
    # two names joined, because "Food Delivery Assistant 餐饮外卖点餐助手" is 32
    # and the list would clip it mid-word without saying so.
    menu_title: str
    description: LocalizedText
    icon: str
    disclaimer: LocalizedText
    persona_prompt: str
    # Which Claude model answers for this bot. Unset falls back to settings.anthropic_model.
    model: str | None = None
    context_data: dict = {}
    # The tools this bot may call, by name, resolved in app.tools.registry. Empty
    # means it answers from its context data alone, as every bot did before.
    tools: list[str] = []
    # Make the model call one tool, read its answer, and only then decide on the
    # next. Off by default: retail checks three warehouses at once and that speed
    # is worth having. On for a bot whose tools depend on each other's outcome --
    # the property agent filed a CRM lead for a viewing in the same breath as the
    # booking that was then refused (2026-09-14).
    sequential_tools: bool = False
    quick_questions: list[LocalizedText] = []


def read_bots(
    slug: str | None = None, *, env: str | None = None
) -> list[BotConfig] | dict[str, list[BotConfig]]:
    """The active bots in the database, by bot_key: one tenant's, or every tenant's.

    With `slug`, that tenant's bots as a list. With `env` instead, every
    tenant's, as a dict from slug to list, for the instance `env` names; a
    tenant without an active bot is not in it. The database is the instance's
    own (the startup check saw to that), so `env` does not narrow the query.

    Only a bot's own status counts here, not its tenant's: how a suspended
    tenant or a disabled channel takes effect is CHAT-TASK-013's.
    """
    if (slug is None) == (env is None):
        raise TypeError("read_bots takes a tenant's slug or an instance, not both or neither")
    query = (
        sa.select(Tenant.slug, Bot.config)
        .join(Tenant, Bot.tenant_id == Tenant.id)
        .where(Bot.status == ACTIVE)
        .order_by(Tenant.slug, Bot.bot_key)
    )
    if slug is not None:
        query = query.where(Tenant.slug == slug)
    with tenancy_db.runtime_engine().connect() as connection:
        rows = connection.execute(query).all()
    found: dict[str, list[BotConfig]] = {}
    for tenant, config in rows:
        found.setdefault(tenant, []).append(BotConfig(**config))
    if slug is not None:
        return found.get(slug, [])
    return found


# A tenant's slug -> when its bots were read (time.monotonic) and what they were.
_cache: dict[str, tuple[float, list[BotConfig]]] = {}


def clear_cache() -> None:
    """Forget every tenant's bots, so the next lookup reads them again (for tests)."""
    _cache.clear()


def tenant_bots(slug: str) -> list[BotConfig]:
    """The tenant's active bots, by bot_key, read at most `CACHE_SECONDS` ago."""
    now = time.monotonic()
    cached = _cache.get(slug)
    if cached is None or now - cached[0] >= CACHE_SECONDS:
        cached = (now, read_bots(slug))
        _cache[slug] = cached
    return list(cached[1])


def tenant_bot(slug: str, bot_key: str) -> BotConfig | None:
    """The tenant's active bot `bot_key`; None when it has none such, or it is disabled."""
    return next((bot for bot in tenant_bots(slug) if bot.id == bot_key), None)


def all_tenant_bots(env: str) -> dict[str, list[BotConfig]]:
    """Every tenant's active bots, read now rather than from the cache: the startup check's."""
    return read_bots(env=env)


def demo_tenant() -> str:
    """The slug of the Demo's industry demo tenant.

    Imported here, not at the top: the seed imports the tenant services, which
    import this module.
    """
    from app.tenancy.seed_demo import SLUG

    return SLUG


def list_bots() -> list[BotConfig]:
    """The industry demo tenant's bots; none on production, which has no such tenant."""
    if settings.chatbot_env == PRODUCTION:
        return []
    return tenant_bots(demo_tenant())


def get_bot(bot_id: str) -> BotConfig | None:
    """The industry demo tenant's bot `bot_id`; None on production, which has no such tenant."""
    if settings.chatbot_env == PRODUCTION:
        return None
    return tenant_bot(demo_tenant(), bot_id)
