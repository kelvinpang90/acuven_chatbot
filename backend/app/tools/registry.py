from __future__ import annotations

from anthropic.lib.tools import BetaFunctionTool

from app.bots.registry import BotConfig
from app.config import settings
from app.tools import crm, erp, food, human, local, realestate

# Every tool that exists, keyed by the name the model calls it by. That same name
# is what a bot's JSON lists, so one tool has one identity across the catalogue,
# the bot config and the console screen.
CATALOGUE: dict[str, BetaFunctionTool] = {
    tool.name: tool
    for tool in (*erp.TOOLS, *crm.TOOLS, *local.TOOLS, *realestate.TOOLS, *food.TOOLS, *human.TOOLS)
}

# What production has of it (DESIGN.md sections 4 and 8.1): only the hand-over to
# a person, which a customer reaches on both instances. Every other tool stands
# in front of the Demo's back offices, and exists on the Demo alone.
PRODUCTION_CATALOGUE: dict[str, BetaFunctionTool] = {tool.name: tool for tool in human.TOOLS}

_CATALOGUES = {"demo": CATALOGUE, "production": PRODUCTION_CATALOGUE}


def catalogue_for(env: str) -> dict[str, BetaFunctionTool]:
    """The tools the instance `env` has, by name."""
    try:
        return _CATALOGUES[env]
    except KeyError:
        raise ValueError(f"no such instance {env!r}; one of {', '.join(_CATALOGUES)}") from None


def check_tools(bot: BotConfig, env: str) -> None:
    """Nothing, if every tool `bot` declares is in `env`'s catalogue; else ValueError.

    A typo in a bot's `tools` list is not a small mistake: it yields a bot that
    starts, answers, and quietly makes things up because the tool it needed was
    never attached. So the app refuses to start on one (app.main), and a call
    for such a bot fails rather than answering without it. The message names
    the unknown names and the known ones, or whoever hits it is left guessing
    which of eight names is wrong.
    """
    catalogue = catalogue_for(env)
    unknown = [name for name in bot.tools if name not in catalogue]
    if unknown:
        raise ValueError(
            f"bot {bot.id!r} declares tools the {env} instance does not have: {', '.join(unknown)}. "
            f"Known tools: {', '.join(sorted(catalogue))}."
        )


# The control arm (task 12.2). Thrown from the director's console, it detaches
# every tool from every bot at once, so the same bot answering the same question
# has nothing but the JSON in its prompt to answer from -- which is the whole
# claim of this demo, made checkable in front of the customer instead of
# explained to them. Emptying the list here rather than anywhere further in is
# deliberate: a bot with no tools already has a code path of its own, tested
# since task 2, and this switch simply walks every bot down it.
#
# Process-global, and deliberately not persisted: it is the same screen, the same
# minute, the same operator. A restart mid-demo comes back with the tools on,
# which is the safe way round -- the failure it rules out is a demo that quietly
# stays crippled after a redeploy nobody noticed.
_tools_enabled = True


def tools_enabled() -> bool:
    return _tools_enabled


def set_tools_enabled(enabled: bool) -> bool:
    global _tools_enabled
    _tools_enabled = enabled
    return _tools_enabled


def get_tools(bot: BotConfig) -> list[BetaFunctionTool]:
    """The tools `bot` declares, from this instance's catalogue, in its order.

    A bot that lists none is not waiting for something: it takes the plain
    single-turn path in app.services.llm and behaves exactly as it did before the
    tool runner existed. The instance is the one the process started as, which
    does not change while it runs.
    """
    if not _tools_enabled:
        return []
    env = settings.chatbot_env
    check_tools(bot, env)
    catalogue = catalogue_for(env)
    return [catalogue[name] for name in bot.tools]
