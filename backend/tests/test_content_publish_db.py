"""Publishing, the difference, the versions and restoring, against a database (CHAT-TASK-227).

DESIGN_SELF_SERVICE_CONTENT.md section 15.7. Every test here is marked
`integration` and starts from a database migrated to head, as
test_content_service_db.py's do, with the same rows written straight in; the
bot `retail` has a model, a tool besides `request_human_help` and two business
system capabilities of its own, which publishing must keep. Alcohol's switch is
opened and closed by writing `restricted_sales` straight in: nothing in this
batch opens it.

Company and product names are plainly examples.
"""
import json
import logging
import threading
from datetime import datetime
from unittest.mock import patch

import pytest

from app.bots import registry
from app.config import settings
from app.content import build
from app.content import publish
from app.content import service
from app.tenancy import db as tenancy_db
from app.workbench import manage
from tests.test_content_service_db import (
    ACTOR,
    NOW,
    NOW_MS,
    WAIT,
    World,
    _config,
    _content,
    _everything,
    _execute,
    _insert,
    _run,
    _table,
    _versions,
    _viewer,
)
from tests.test_migrations import (
    account_row,
    at_head,
    bot_row,
    channel_row,
    meta_app_row,
    raw,
    settings_row,
    tenant_row,
)
from tests.test_tenancy_web_channels import web_row

pytestmark = pytest.mark.integration

MODEL = "claude-haiku-4-5-20251001"
TOOLS = ["request_human_help", "erp_get_inventory"]
CAPABLE = ["shop_search_products", "shop_get_order"]
COMPANY_NAME = "Lotus Pond Kitchen"
SAMBAL = "House Sambal Jar"
WINE = "Red Wine"
OPEN_ALCOHOL = {"alcohol": {"open": True, "blocked": False, "by": "ding", "at": "2026-12-15 10:00:00.000",
                            "licence": "Example licence 123", "statement": 1}}


def _bot_config(bot_key="retail", **overrides) -> dict:
    return _config(bot_key, model=MODEL, tools=TOOLS, capabilities=CAPABLE, **overrides)


@pytest.fixture
def database(mysql_url, monkeypatch):
    at_head(monkeypatch, mysql_url, "demo")
    monkeypatch.setenv("CHATBOT_ENV", "demo")
    tenancy_db.drop_runtime_engine()
    with patch.object(settings, "mysql_url", mysql_url):
        yield mysql_url
    tenancy_db.drop_runtime_engine()


@pytest.fixture
def engine(database):
    engine = tenancy_db.engine_from_url(database, feature="the content publishing tests")
    yield engine
    engine.dispose()


@pytest.fixture
def world(database) -> World:
    url = database
    tenant = _insert(url, "tenant", tenant_row("acuven"))
    _insert(url, "assignment_settings", settings_row(tenant))
    ding = _insert(url, "workbench_account", account_row(tenant, "ding", role="supervisor"))
    jia = _insert(url, "workbench_account", account_row(tenant, "jia"))
    staff = _insert(
        url, "workbench_account",
        account_row(tenant, "acuven-kelvin", role="supervisor", platform_staff=1, expires_at=datetime(2027, 6, 1)),
    )
    bot = _insert(url, "bot", bot_row(tenant, "retail", config=json.dumps(_bot_config()), status="active"))
    beta = _insert(url, "tenant", tenant_row("beta"))
    _insert(url, "assignment_settings", settings_row(beta))
    beta_supervisor = _insert(url, "workbench_account", account_row(beta, "ding", role="supervisor"))
    return World(url, tenant, bot, ding, jia, staff, beta, beta_supervisor)


@pytest.fixture
def on_page(engine, world) -> World:
    """The bot handed over: its configuration is version 1, a handover's."""
    _run(engine, service.enable, actor=ACTOR, slug="acuven", bot_key="retail")
    return world


def _save(world, section, content, account=None) -> int:
    saved = service.save_section(_viewer(world, account), revision=_content(world)["revision"], section=section,
                                 content=content, now=NOW)
    assert isinstance(saved, service.Saved), saved
    return saved.revision


def _products(world) -> list[dict]:
    """The draft's products as the page sends them back, ids and all."""
    keys = ("id", "name", "category", "price", "description", "restricted")
    return [{key: product[key] for key in keys} for product in _content(world)["draft"]["products"]]


def _fill(world, products=None) -> None:
    _save(world, "company", {"name": COMPANY_NAME, "about": "Nyonya food since 1988.", "phone": "03-1234 5678"})
    _save(world, "hours", {"regular": "10am to 10pm"})
    _save(world, "products", products or [{"name": SAMBAL, "price": "RM 18", "restricted": None}])


def _reprice(world, name, price) -> None:
    _save(world, "products", [{**item, "price": price} if item["name"] == name else item for item in _products(world)])


def _publish(world, account=None, **overrides):
    content = _content(world)
    arguments = {"revision": content["revision"], "live_version": content["live_version"], "unchecked_ok": True,
                 **overrides}
    return publish.publish(_viewer(world, account), now=NOW, **arguments)


def _restore(world, version, account=None, **overrides):
    arguments = {"version": version, "live_version": _content(world)["live_version"], **overrides}
    return publish.restore(_viewer(world, account), now=NOW, **arguments)


def _bot(world) -> dict:
    [row] = [row for row in _table(world.url, "bot") if row["tenant_id"] == world.tenant and row["bot_key"] == "retail"]
    return row


def _served(slug="acuven", bot_key="retail") -> registry.BotConfig:
    """The bot as the app reads it to answer."""
    [bot] = [bot for bot in registry.read_bots(slug) if bot.id == bot_key]
    return bot


def _names(config) -> list[str]:
    data = config.context_data if isinstance(config, registry.BotConfig) else config["context_data"]
    return [product["name"] for product in data.get("products", [])]


def _prices(config) -> list[str]:
    return [product["price"] for product in config.context_data.get("products", [])]


# --- publishing


def test_a_publish_writes_the_version_the_bot_and_the_record_together(on_page):
    world = on_page
    _fill(world)
    draft = _content(world)

    done = _publish(world)

    assert done == publish.Live(2, True)
    served = _served()
    # What the page never changes is the bot's own.
    assert (served.model, served.tools, served.capabilities, served.icon) == (MODEL, TOOLS, CAPABLE, "shop")
    assert served.persona_prompt == build.persona_prompt(COMPANY_NAME, "warm")
    assert _names(served) == [SAMBAL] and _prices(served) == ["RM 18"]
    assert served.name.en == COMPANY_NAME and served.quick_questions == []
    version = _versions(world)[-1]
    assert (version["version"], version["source"], version["source_version"], version["template_version"]) == (
        2, "publish", None, build.TEMPLATE_VERSION
    )
    assert version["content"] == draft["draft"]
    assert version["config"] == _bot(world)["config"] == served.model_dump(mode="json")
    assert (version["username"], version["platform_staff"], version["conflicts_checked"], version["opened"]) == (
        "ding", 0, 0, []
    )
    assert version["created_at"] == NOW_MS
    content = _content(world)
    assert (content["live_version"], content["revision"], content["draft"]) == (2, draft["revision"], draft["draft"])
    record = _table(world.url, "config_change")[-1]
    assert {key: record[key] for key in ("tenant_id", "actor", "action", "target_type", "target_id", "changes")} == {
        "tenant_id": world.tenant,
        "actor": "workbench:ding",
        "action": "bot_content.publish",
        "target_type": "bot_content",
        "target_id": content["id"],
        "changes": {"live_version": {"from": 1, "to": 2}},
    }


def test_acuven_staff_publishing_is_marked_so_and_the_notices_are_told(on_page):
    world = on_page
    _save(world, "company", {"name": COMPANY_NAME})
    _save(world, "products", [{"name": SAMBAL, "restricted": None}])

    done = _publish(world, world.staff)

    assert done.changed and done.version == 2
    product_id = _content(world)["draft"]["products"][0]["id"]
    assert done.notices == (
        {"code": "no_hours", "items": []}, {"code": "no_contact", "items": []},
        {"code": "no_price", "items": [product_id]},
    )
    version = _versions(world)[-1]
    assert (version["username"], version["platform_staff"]) == ("acuven-kelvin", 1)


def test_a_bot_not_there_yet_is_made_at_the_first_publish(engine, world):
    _run(engine, service.enable, actor=ACTOR, slug="acuven", bot_key="newshop")
    _fill(world)

    done = _publish(world, live_version=None)

    assert done == publish.Live(1, True)
    served = _served(bot_key="newshop")
    assert (served.model, served.tools, served.capabilities, served.icon) == (None, ["request_human_help"], [], "💬")
    assert served.menu_title == COMPANY_NAME and _names(served) == [SAMBAL]
    [made] = [row for row in _table(world.url, "bot") if row["bot_key"] == "newshop"]
    assert (made["tenant_id"], made["status"], made["config"]) == (world.tenant, "active", _versions(world)[0]["config"])
    assert _table(world.url, "config_change")[-1]["changes"] == {"live_version": {"from": None, "to": 1}}


def test_not_checkable_is_refused_without_the_confirmation_and_published_with_it_as_not_checked(on_page):
    world = on_page
    _fill(world)
    before = _everything(world.url)

    refused = _publish(world, unchecked_ok=False)

    assert refused == publish.NotPublishable(reasons=({"code": "conflicts_unchecked", "items": []},))
    assert _everything(world.url) == before
    assert _publish(world, unchecked_ok=True) == publish.Live(2, True)
    assert _versions(world)[-1]["conflicts_checked"] == 0


def test_a_checked_revision_is_published_as_checked(on_page):
    world = on_page
    _fill(world)
    _execute(world.url, "UPDATE bot_content SET check_state = 'done', check_reason = NULL WHERE tenant_id = %s",
             (world.tenant,))

    assert _publish(world, unchecked_ok=False) == publish.Live(2, True)
    assert _versions(world)[-1]["conflicts_checked"] == 1


def test_an_open_conflict_is_refused_even_with_the_confirmation(on_page):
    world = on_page
    _fill(world)
    _save(world, "faq", [{"question": "Delivery fee?", "answer": "RM 10"}, {"question": "Delivery?", "answer": "RM 20"}])
    ids = [item["id"] for item in _content(world)["draft"]["faq"]]
    _execute(world.url, "UPDATE bot_content SET conflicts = %s WHERE tenant_id = %s",
             (json.dumps([{"a": ids[0], "b": ids[1]}]), world.tenant))
    before = _everything(world.url)

    refused = _publish(world, unchecked_ok=True)

    assert refused == publish.NotPublishable(reasons=({"code": "conflicts_open", "items": []},))
    assert _everything(world.url) == before


def test_every_reason_is_answered_at_once(on_page):
    world = on_page
    _save(world, "products", [{"name": SAMBAL, "restricted": "unset"}, {"name": WINE, "restricted": None}])
    ids = [item["id"] for item in _content(world)["draft"]["products"]]
    before = _everything(world.url)

    refused = _publish(world, unchecked_ok=False)

    assert refused == publish.NotPublishable(reasons=(
        {"code": "no_company_name", "items": []},
        {"code": "restriction_unset", "items": [ids[0]]},
        {"code": "restriction_unseen", "items": [ids[1]]},
        {"code": "conflicts_unchecked", "items": []},
    ))
    assert _everything(world.url) == before


def test_the_same_as_the_version_in_use_writes_nothing_though_the_revision_moved(on_page):
    world = on_page
    _fill(world)
    assert _publish(world) == publish.Live(2, True)
    _reprice(world, SAMBAL, "RM 81")
    _reprice(world, SAMBAL, "RM 18")
    before = _everything(world.url)

    assert _publish(world) == publish.Live(2, False)
    assert _everything(world.url) == before


def test_the_same_document_with_alcohol_opened_since_is_published_again(on_page):
    world = on_page
    _fill(world, [{"name": SAMBAL, "price": "RM 18", "restricted": None},
                  {"name": WINE, "price": "RM 68", "restricted": "alcohol"}])
    done = _publish(world)
    assert done.version == 2 and _names(_served()) == [SAMBAL]
    assert [notice["code"] for notice in done.notices] == ["alcohol_not_opened"]
    _execute(world.url, "UPDATE bot_content SET restricted_sales = %s WHERE tenant_id = %s",
             (json.dumps(OPEN_ALCOHOL), world.tenant))
    assert publish.changes(_viewer(world), now=NOW) == publish.Changes("compared", 2, {}, opened=("alcohol",))

    assert _publish(world) == publish.Live(3, True)
    assert _names(_served()) == [SAMBAL, WINE]
    assert _versions(world)[-1]["opened"] == ["alcohol"]
    assert "alcohol" not in _served().context_data["never_mention"]


def test_tobacco_got_into_the_draft_is_taken_out_and_logged_with_the_count_alone(on_page, caplog):
    world = on_page
    _fill(world)
    draft = _content(world)["draft"]
    draft["products"].append({"id": "0000000000aa", "name": "Item Nine", "category": "", "price": "RM 9",
                              "description": "", "restricted": "tobacco", "source": {"kind": "typed", "by": "ding"}})
    _execute(world.url, "UPDATE bot_content SET draft = %s WHERE tenant_id = %s", (json.dumps(draft), world.tenant))
    caplog.set_level(logging.DEBUG, logger="app")

    done = _publish(world)

    assert done.changed and done.blocked == 1
    assert _names(_served()) == [SAMBAL]
    lines = [record for record in caplog.records if record.name == publish.__name__]
    assert [(record.levelno, record.getMessage()) for record in lines] == [
        (logging.WARNING, f"content of tenant {world.tenant}: 1 tobacco or prescription item(s) taken out while building")
    ]
    logged = "\n".join(record.getMessage() for record in caplog.records if record.name.startswith("app"))
    for text in (COMPANY_NAME, SAMBAL, "Item Nine", "RM 9"):
        assert text not in logged


# --- refused, with nothing written


def _whatsapp_channel(world):
    app = _insert(world.url, "meta_app", meta_app_row())
    _insert(world.url, "channel", channel_row(world.tenant, app, "3000000001", bot_id=world.bot))


PUBLISH_REFUSALS = {
    "stale_revision": (lambda w: None, {"revision": 0}, service.StaleRevision(revision=3)),
    "stale_version": (lambda w: None, {"live_version": 2}, publish.StaleVersion(live_version=1)),
    "bot_disabled": (lambda w: _execute(w.url, "UPDATE bot SET status = 'disabled' WHERE id = %s", (w.bot,)), {},
                     manage.Refused("bot_disabled")),
    "tool_unavailable": (
        lambda w: _execute(w.url, "UPDATE bot SET config = %s WHERE id = %s",
                           (json.dumps({**_bot_config(), "tools": [*TOOLS, "no_such_tool"]}), w.bot)),
        {}, manage.Refused("tool_unavailable"),
    ),
    "web_chat_tools": (lambda w: _insert(w.url, "channel", web_row(w.tenant, w.bot)), {},
                       manage.Refused("web_chat_tools")),
    "whatsapp_capabilities": (_whatsapp_channel, {}, manage.Refused("whatsapp_capabilities")),
    "colleague": (lambda w: None, {"account": "jia"}, manage.Refused("supervisor_only")),
}


@pytest.mark.parametrize("case", list(PUBLISH_REFUSALS))
def test_each_refusal_to_publish_writes_nothing(on_page, case):
    world = on_page
    _fill(world)
    prepare, overrides, answer = PUBLISH_REFUSALS[case]
    overrides = dict(overrides)
    prepare(world)
    before = _everything(world.url)
    account = world.jia if overrides.pop("account", None) else None

    assert _publish(world, account, **overrides) == answer
    assert _everything(world.url) == before


def test_content_taken_back_is_not_published_or_restored(engine, on_page):
    world = on_page
    _fill(world)
    _run(engine, service.disable, actor=ACTOR, slug="acuven")
    before = _everything(world.url)

    assert _publish(world) == manage.Refused("not_page_managed")
    assert _restore(world, 1) == manage.Refused("not_page_managed")
    assert _everything(world.url) == before


def test_a_supervisor_disabled_while_publishing_is_refused_and_nothing_is_written(on_page):
    world = on_page
    _fill(world)
    results = {}
    # The runtime engine made before the thread would make it.
    assert publish.versions(_viewer(world), now=NOW)
    before = _everything(world.url)

    def run():
        results["done"] = _publish(world)

    holder = raw(world.url)
    try:
        holder.begin()
        with holder.cursor() as cursor:
            cursor.execute("SELECT tenant_id FROM assignment_settings WHERE tenant_id = %s FOR UPDATE", (world.tenant,))
            thread = threading.Thread(target=run)
            thread.start()
            thread.join(WAIT)
            assert thread.is_alive() and not results
            cursor.execute("UPDATE workbench_account SET disabled_at = %s WHERE id = %s", (NOW_MS, world.ding))
            holder.commit()
        thread.join(30)
    finally:
        holder.close()

    assert results["done"] == manage.Refused("supervisor_only")
    assert _everything(world.url) == before


def _beta_version(world, number=7):
    _insert(world.url, "bot_content_version", {
        "tenant_id": world.beta, "version": number, "config": json.dumps(_bot_config()), "source": "handover",
        "platform_staff": 1, "opened": "[]", "created_at": NOW_MS,
    })


RESTORE_REFUSALS = {
    "stale_version": (lambda w: None, {"version": 1, "live_version": 1}, publish.StaleVersion(live_version=2)),
    "no_version": (lambda w: None, {"version": 9}, manage.Refused("no_version")),
    "another_tenants_version": (_beta_version, {"version": 7}, manage.Refused("no_version")),
    "bot_disabled": (lambda w: _execute(w.url, "UPDATE bot SET status = 'disabled' WHERE id = %s", (w.bot,)),
                     {"version": 1}, manage.Refused("bot_disabled")),
    "web_chat_tools": (lambda w: _insert(w.url, "channel", web_row(w.tenant, w.bot)), {"version": 1},
                       manage.Refused("web_chat_tools")),
    "colleague": (lambda w: None, {"version": 1, "account": "jia"}, manage.Refused("supervisor_only")),
}


@pytest.mark.parametrize("case", list(RESTORE_REFUSALS))
def test_each_refusal_to_restore_writes_nothing(on_page, case):
    world = on_page
    _fill(world)
    assert _publish(world).version == 2
    prepare, overrides, answer = RESTORE_REFUSALS[case]
    overrides = dict(overrides)
    prepare(world)
    before = _everything(world.url)
    account = world.jia if overrides.pop("account", None) else None

    assert _restore(world, account=account, **overrides) == answer
    assert _everything(world.url) == before


# --- restoring


def test_a_wrong_price_restored_goes_back_to_the_old_price_as_a_new_version_the_draft_untouched(on_page):
    world = on_page
    _fill(world)
    assert _publish(world).version == 2
    _reprice(world, SAMBAL, "RM 81")
    assert _publish(world).version == 3
    draft = _content(world)
    two = _versions(world)[1]

    done = _restore(world, 2)

    assert done == publish.Live(4, True)
    assert _prices(_served()) == ["RM 18"]
    served = _served()
    assert (served.model, served.tools, served.capabilities) == (MODEL, TOOLS, CAPABLE)
    content = _content(world)
    assert (content["draft"], content["revision"], content["live_version"]) == (draft["draft"], draft["revision"], 4)
    four = _versions(world)[-1]
    assert (four["source"], four["source_version"], four["content"], four["template_version"]) == (
        "restore", 2, two["content"], two["template_version"]
    )
    assert (four["conflicts_checked"], four["opened"], four["username"]) == (two["conflicts_checked"], [], "ding")
    assert four["config"] == two["config"]
    assert _table(world.url, "config_change")[-1]["changes"] == {
        "live_version": {"from": 3, "to": 4}, "restored_from": 2
    }
    # The draft, still the wrong price, is not what is in use.
    changes = publish.changes(_viewer(world), now=NOW)
    assert changes.kind == "compared" and list(changes.sections) == ["products"]


def test_the_version_in_use_restored_writes_nothing(on_page):
    world = on_page
    _fill(world)
    _publish(world)
    before = _everything(world.url)

    assert _restore(world, 2) == publish.Live(2, False)
    assert _everything(world.url) == before


def test_the_handed_over_version_restored_brings_back_its_words_and_instructions(on_page):
    world = on_page
    _fill(world)
    _publish(world)

    assert _restore(world, 1) == publish.Live(3, True)

    assert _served().model_dump(mode="json") == _bot_config()
    three = _versions(world)[-1]
    assert (three["source"], three["source_version"], three["content"], three["template_version"]) == (
        "restore", 1, None, None
    )
    assert three["conflicts_checked"] is None
    assert publish.changes(_viewer(world), now=NOW) == publish.Changes("not_comparable", 3, {})


def test_a_version_with_wine_restored_while_alcohol_is_closed_has_no_wine(on_page):
    world = on_page
    _fill(world, [{"name": SAMBAL, "price": "RM 18", "restricted": None},
                  {"name": WINE, "price": "RM 68", "restricted": "alcohol"}])
    _execute(world.url, "UPDATE bot_content SET restricted_sales = %s WHERE tenant_id = %s",
             (json.dumps(OPEN_ALCOHOL), world.tenant))
    assert _publish(world).version == 2
    assert _names(_served()) == [SAMBAL, WINE]
    _reprice(world, SAMBAL, "RM 20")
    assert _publish(world).version == 3
    _execute(world.url, "UPDATE bot_content SET restricted_sales = NULL WHERE tenant_id = %s", (world.tenant,))

    assert _restore(world, 2) == publish.Live(4, True)

    served = _served()
    assert _names(served) == [SAMBAL] and _prices(served) == ["RM 18"]
    assert "alcohol" in served.context_data["never_mention"]
    four = _versions(world)[-1]
    assert four["opened"] == [] and [item["name"] for item in four["content"]["products"]] == [SAMBAL, WINE]


# --- how many are kept, and two at once


def test_after_the_21st_publish_the_newest_20_are_kept(on_page):
    world = on_page
    _fill(world)
    for n in range(21):
        _save(world, "faq", [{"question": f"Question {n}?", "answer": "Yes."}])
        assert _publish(world).version == n + 2

    assert [version["version"] for version in _versions(world)] == list(range(3, 23))
    assert _content(world)["live_version"] == 22


def test_two_publishing_at_once_only_one_succeeds_and_the_other_is_stale(on_page):
    world = on_page
    _fill(world)
    results, errors = {}, {}
    assert publish.versions(_viewer(world), now=NOW)
    seen = _content(world)

    def run(name, account):
        try:
            results[name] = publish.publish(_viewer(world, account), revision=seen["revision"], live_version=1,
                                            unchecked_ok=True, now=NOW)
        except Exception as error:  # judged below
            errors[name] = error

    holder = raw(world.url)
    try:
        holder.begin()
        with holder.cursor() as cursor:
            cursor.execute("SELECT tenant_id FROM assignment_settings WHERE tenant_id = %s FOR UPDATE", (world.tenant,))
            threads = [threading.Thread(target=run, args=("ding", world.ding)),
                       threading.Thread(target=run, args=("staff", world.staff))]
            for thread in threads:
                thread.start()
            threads[0].join(WAIT)
            assert all(thread.is_alive() for thread in threads) and not results
            holder.commit()
        for thread in threads:
            thread.join(30)
    finally:
        holder.close()

    assert not errors, errors
    assert sorted(results.values(), key=lambda done: type(done).__name__) == [
        publish.Live(2, True), publish.StaleVersion(live_version=2)
    ]
    assert [version["version"] for version in _versions(world)] == [1, 2]


def test_publishing_from_the_page_as_it_was_before_a_restore_is_stale(on_page):
    world = on_page
    _fill(world)
    _publish(world)
    _reprice(world, SAMBAL, "RM 81")
    _publish(world)
    page = _content(world)
    assert _restore(world, 2) == publish.Live(4, True)
    before = _everything(world.url)

    refused = publish.publish(_viewer(world), revision=page["revision"], live_version=page["live_version"],
                              unchecked_ok=True, now=NOW)

    assert refused == publish.StaleVersion(live_version=4)
    assert _everything(world.url) == before


# --- the difference, the list and one version


def test_never_published_is_the_first(engine, world):
    _run(engine, service.enable, actor=ACTOR, slug="acuven", bot_key="newshop")

    assert publish.changes(_viewer(world), now=NOW) == publish.Changes("first", None, {})
    assert publish.versions(_viewer(world), now=NOW) == ()


def test_the_list_has_no_content_or_configuration_and_one_version_gives_its_document(on_page):
    world = on_page
    _fill(world)
    _publish(world)
    _restore(world, 1)
    _beta_version(world, 2)

    listed = publish.versions(_viewer(world), now=NOW)

    assert [(item.version, item.source, item.source_version, item.username, item.platform_staff, item.has_content,
             item.conflicts_checked, item.live) for item in listed] == [
        (3, "restore", 1, "ding", False, False, None, True),
        (2, "publish", None, "ding", False, True, False, False),
        (1, "handover", None, None, True, False, None, False),
    ]
    assert {"content", "config", "document"}.isdisjoint(vars(listed[0]))
    two = publish.version(_viewer(world), 2, now=NOW)
    assert two == publish.VersionContent(2, "publish", None, NOW_MS, _versions(world)[1]["content"])
    assert publish.version(_viewer(world), 1, now=NOW).document is None
    assert "config" not in vars(two)
    assert publish.version(_viewer(world), 9, now=NOW) == manage.Refused("no_version")


def test_only_a_supervisor_of_the_tenant_reads_the_difference_and_the_versions(on_page):
    world = on_page
    colleague = _viewer(world, world.jia, role="agent")
    other = _viewer(world, world.beta_supervisor)

    for viewer in (colleague, other):
        assert publish.changes(viewer, now=NOW) == manage.Refused("supervisor_only")
        assert publish.versions(viewer, now=NOW) == manage.Refused("supervisor_only")
        assert publish.version(viewer, 1, now=NOW) == manage.Refused("supervisor_only")
    beta = _viewer(world, world.beta_supervisor, tenant=world.beta)
    assert publish.versions(beta, now=NOW) == manage.Refused("not_page_managed")


def test_the_records_say_which_version_and_never_a_word_of_the_content(on_page):
    world = on_page
    _fill(world)
    _publish(world)
    _restore(world, 1)

    records = [record for record in _table(world.url, "config_change")
               if record["action"] in ("bot_content.publish", "bot_content.restore")]
    assert [(record["action"], record["changes"]) for record in records] == [
        ("bot_content.publish", {"live_version": {"from": 1, "to": 2}}),
        ("bot_content.restore", {"live_version": {"from": 2, "to": 3}, "restored_from": 1}),
    ]
    recorded = json.dumps(records, default=str, ensure_ascii=False)
    for text in (COMPANY_NAME, SAMBAL, "RM 18", "Nyonya"):
        assert text not in recorded
