"""Handing content to the page, taking it back and saving the draft, against a database (CHAT-TASK-226).

DESIGN_SELF_SERVICE_CONTENT.md section 15.6. Every test here is marked
`integration` and starts from a database migrated to head, read and written
through the app's runtime engine (the page's) or an engine of the test's own
(the commands'), with the rows it starts from written straight in:

- `acuven`, a customer with workbench accounts: 丁 (`ding`), a supervisor; 甲
  (`jia`), a colleague; `acuven-kelvin`, Acuven staff's supervisor account; and
  the bot `retail`, active, declaring `request_human_help`;
- `beta`, another customer, with a supervisor of its own and its content
  already on the page.

Company and product names are plainly examples.
"""
import json
import logging
import threading
from dataclasses import dataclass
from datetime import datetime
from unittest.mock import patch

import pymysql
import pytest

from app.bots import registry
from app.config import settings
from app.content import document as doc
from app.content import service
from app.tenancy import db as tenancy_db
from app.tenancy import service as tenancy
from app.workbench import manage, views
from tests.test_migrations import account_row, at_head, bot_row, insert, raw, settings_row, tenant_row

pytestmark = pytest.mark.integration

ACTOR = "kelvin"
NOW = datetime(2026, 12, 15, 10, 0, 0, 123456)
NOW_MS = datetime(2026, 12, 15, 10, 0, 0, 123000)
LATER = datetime(2026, 12, 15, 11, 0, 0)
STAFF_EXPIRES = datetime(2027, 6, 1, 0, 0, 0)
WAIT = 1.0
COMPANY_NAME = "Lotus Pond Kitchen"
PRODUCT_NAME = "House Sambal Jar"


def _config(bot_key="retail", **overrides) -> dict:
    text = {"zh": "零售助手", "en": "Retail assistant", "ms": "Pembantu runcit"}
    config = {
        "id": bot_key,
        "name": text,
        "menu_title": "Retail 零售",
        "description": text,
        "icon": "shop",
        "disclaimer": text,
        "persona_prompt": "You help shoppers.",
        "tools": ["request_human_help"],
        **overrides,
    }
    return registry.BotConfig(**config).model_dump(mode="json")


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
    engine = tenancy_db.engine_from_url(database, feature="the content service tests")
    yield engine
    engine.dispose()


def _insert(url, table, values) -> int:
    conn = raw(url)
    try:
        id_ = insert(conn, table, values)
        conn.commit()
        return id_
    finally:
        conn.close()


def _execute(url, sql, params=()) -> None:
    conn = raw(url)
    try:
        with conn.cursor() as cursor:
            cursor.execute(sql, params)
        conn.commit()
    finally:
        conn.close()


def _rows(url, sql, params=()) -> list[dict]:
    conn = raw(url)
    try:
        with conn.cursor(pymysql.cursors.DictCursor) as cursor:
            cursor.execute(sql, params)
            return list(cursor.fetchall())
    finally:
        conn.close()


JSON_COLUMNS = {
    "bot": ("config",),
    "bot_content": ("draft", "seen", "conflicts", "dismissed", "suspected", "restricted_sales"),
    "bot_content_version": ("content", "config", "opened"),
    "config_change": ("changes",),
}


def _table(url, table) -> list[dict]:
    rows = _rows(url, f"SELECT * FROM {table} ORDER BY id")
    for row in rows:
        for column in JSON_COLUMNS.get(table, ()):
            if row[column] is not None:
                row[column] = json.loads(row[column])
    return rows


def _everything(url) -> dict:
    return {table: _table(url, table) for table in ("tenant", "bot", "bot_content", "bot_content_version", "config_change")}


def _run(engine, operation, **arguments):
    """One command in a transaction of its own, committed."""
    with engine.begin() as connection:
        return operation(connection, **arguments)


@dataclass(frozen=True)
class World:
    url: str
    tenant: int
    bot: int
    ding: int
    jia: int
    staff: int
    beta: int
    beta_supervisor: int


@pytest.fixture
def world(database) -> World:
    url = database
    tenant = _insert(url, "tenant", tenant_row("acuven"))
    _insert(url, "assignment_settings", settings_row(tenant))
    ding = _insert(url, "workbench_account", account_row(tenant, "ding", role="supervisor"))
    jia = _insert(url, "workbench_account", account_row(tenant, "jia"))
    staff = _insert(
        url, "workbench_account",
        account_row(tenant, "acuven-kelvin", role="supervisor", platform_staff=1, expires_at=STAFF_EXPIRES),
    )
    bot = _insert(url, "bot", bot_row(tenant, "retail", config=json.dumps(_config()), status="active"))
    beta = _insert(url, "tenant", tenant_row("beta"))
    _insert(url, "assignment_settings", settings_row(beta))
    beta_supervisor = _insert(url, "workbench_account", account_row(beta, "ding", role="supervisor"))
    return World(url, tenant, bot, ding, jia, staff, beta, beta_supervisor)


def _viewer(world: World, account: int | None = None, tenant: int | None = None, role="supervisor") -> views.Viewer:
    return views.Viewer(world.tenant if tenant is None else tenant, world.ding if account is None else account, role)


def _content(world: World, tenant: int | None = None) -> dict:
    [row] = [row for row in _table(world.url, "bot_content") if row["tenant_id"] == (tenant or world.tenant)]
    return row


def _versions(world: World) -> list[dict]:
    return [row for row in _table(world.url, "bot_content_version") if row["tenant_id"] == world.tenant]


def _company(name=COMPANY_NAME) -> dict:
    return {"name": name, "about": "Nyonya food since 1988.", "phone": "03-1234 5678"}


def _product(name=PRODUCT_NAME, **overrides) -> dict:
    return {"name": name, "price": "RM 18", "restricted": None, **overrides}


# --- handing over


def test_a_bot_already_there_is_handed_over_its_configuration_kept_as_a_version(engine, world):
    bot_before = _table(world.url, "bot")

    outcome = _run(engine, service.enable, actor=ACTOR, slug="acuven", bot_key="retail")

    content = _content(world)
    assert outcome == tenancy.Outcome(content["id"], True)
    assert (content["bot_key"], content["managed_by"], content["revision"], content["live_version"]) == (
        "retail", "page", 0, 1
    )
    assert content["draft"] == doc.empty_document()
    assert (content["draft_by"], content["check_state"], content["seen"]) == (None, None, None)
    [version] = _versions(world)
    assert version["version"] == 1 and version["source"] == "handover"
    assert version["config"] == _config()
    assert (version["content"], version["template_version"], version["source_version"]) == (None, None, None)
    assert (version["username"], version["platform_staff"], version["conflicts_checked"], version["opened"]) == (
        None, 1, None, []
    )
    # The bot's row is as it was.
    assert _table(world.url, "bot") == bot_before
    [record] = _table(world.url, "config_change")
    assert {key: record[key] for key in ("tenant_id", "actor", "action", "target_type", "target_id", "changes")} == {
        "tenant_id": world.tenant,
        "actor": ACTOR,
        "action": "bot_content.enable",
        "target_type": "bot_content",
        "target_id": content["id"],
        "changes": {"managed_by": {"from": None, "to": "page"}, "live_version": {"from": None, "to": 1}},
    }


def test_a_bot_not_there_yet_is_handed_over_without_a_version(engine, world):
    bot_before = _table(world.url, "bot")

    outcome = _run(engine, service.enable, actor=ACTOR, slug="acuven", bot_key="newshop")

    content = _content(world)
    assert outcome == tenancy.Outcome(content["id"], True)
    assert (content["bot_key"], content["managed_by"], content["live_version"]) == ("newshop", "page", None)
    assert _versions(world) == []
    assert _table(world.url, "bot") == bot_before
    [record] = _table(world.url, "config_change")
    assert record["changes"] == {"managed_by": {"from": None, "to": "page"}}


def _no_settings(world):
    _execute(world.url, "DELETE FROM workbench_account WHERE tenant_id = %s", (world.tenant,))
    _execute(world.url, "DELETE FROM assignment_settings WHERE tenant_id = %s", (world.tenant,))


def _demo(world):
    demo = _insert(world.url, "tenant", tenant_row(registry.demo_tenant(), kind="demo"))
    _insert(world.url, "assignment_settings", settings_row(demo))
    _insert(world.url, "bot", bot_row(demo, "retail", config=json.dumps(_config()), status="active"))


REFUSALS = {
    "tenant_suspended": (lambda w: _execute(w.url, "UPDATE tenant SET status = 'suspended' WHERE id = %s", (w.tenant,)),
                         {}, "suspended"),
    "tenant_closed": (lambda w: _execute(w.url, "UPDATE tenant SET status = 'closed' WHERE id = %s", (w.tenant,)),
                      {}, "closed"),
    "no_settings_row": (_no_settings, {}, "no workbench account"),
    "industry_demo": (_demo, {"slug": registry.demo_tenant()}, "industry demo tenant"),
    "bad_bot_key": (lambda w: None, {"bot_key": "Retail Shop"}, "bot_key"),
    "bot_disabled": (lambda w: _execute(w.url, "UPDATE bot SET status = 'disabled' WHERE id = %s", (w.bot,)),
                     {}, "disabled"),
    "no_human_help": (
        lambda w: _execute(w.url, "UPDATE bot SET config = %s WHERE id = %s", (json.dumps(_config(tools=[])), w.bot)),
        {}, "request_human_help",
    ),
    "another_bots_content": (
        lambda w: _run_enable_other(w), {}, "has its content for the bot 'newshop'",
    ),
}


def _run_enable_other(world):
    engine = tenancy_db.engine_from_url(world.url, feature="the content service tests")
    try:
        _run(engine, service.enable, actor=ACTOR, slug="acuven", bot_key="newshop")
    finally:
        engine.dispose()


@pytest.mark.parametrize("case", list(REFUSALS))
def test_each_refusal_to_hand_over_writes_nothing(engine, world, case):
    prepare, arguments, says = REFUSALS[case]
    prepare(world)
    before = _everything(world.url)

    with pytest.raises(tenancy.Refused, match=says):
        _run(engine, service.enable, actor=ACTOR, **{"slug": "acuven", "bot_key": "retail", **arguments})

    assert _everything(world.url) == before


def test_a_tenant_not_there_is_not_found(engine, world):
    before = _everything(world.url)

    with pytest.raises(tenancy.NotFound):
        _run(engine, service.enable, actor=ACTOR, slug="nobody", bot_key="retail")

    assert _everything(world.url) == before


def test_the_same_bot_handed_over_again_changes_nothing_whatever_its_status(engine, world):
    first = _run(engine, service.enable, actor=ACTOR, slug="acuven", bot_key="retail")
    _execute(world.url, "UPDATE bot SET status = 'disabled' WHERE id = %s", (world.bot,))
    _execute(world.url, "UPDATE tenant SET status = 'suspended' WHERE id = %s", (world.tenant,))
    before = _everything(world.url)

    again = _run(engine, service.enable, actor=ACTOR, slug="acuven", bot_key="retail")

    assert again == tenancy.Outcome(first.id, False)
    assert _everything(world.url) == before


# --- taking back, and handing over again


def _saved_once(world: World) -> service.Saved:
    saved = service.save_section(_viewer(world), revision=0, section="company", content=_company(), now=NOW)
    assert saved == service.Saved(1, True)
    return saved


def test_taken_back_the_bot_imports_and_handed_over_again_the_draft_is_still_there(engine, world):
    _run(engine, service.enable, actor=ACTOR, slug="acuven", bot_key="retail")
    _saved_once(world)
    draft = _content(world)["draft"]

    outcome = _run(engine, service.disable, actor=ACTOR, slug="acuven")

    content = _content(world)
    assert outcome == tenancy.Outcome(content["id"], True)
    assert (content["managed_by"], content["live_version"], content["revision"]) == ("command", 1, 1)
    assert content["draft"] == draft
    record = _table(world.url, "config_change")[-1]
    assert (record["action"], record["target_id"], record["changes"]) == (
        "bot_content.disable", content["id"], {"managed_by": {"from": "page", "to": "command"}}
    )
    assert _run(engine, tenancy.import_bot, actor=ACTOR, slug="acuven",
                config=_config(persona_prompt="Be brief.")).changed

    _run(engine, service.enable, actor=ACTOR, slug="acuven", bot_key="retail")

    content = _content(world)
    assert (content["managed_by"], content["revision"], content["draft"]) == ("page", 1, draft)
    # The configuration was changed by the import: it is kept again, and in use.
    assert content["live_version"] == 2
    assert [(v["version"], v["source"]) for v in _versions(world)] == [(1, "handover"), (2, "handover")]
    assert _versions(world)[1]["config"] == _config(persona_prompt="Be brief.")
    record = _table(world.url, "config_change")[-1]
    assert (record["action"], record["changes"]) == (
        "bot_content.enable",
        {"managed_by": {"from": "command", "to": "page"}, "live_version": {"from": 1, "to": 2}},
    )


def test_handed_over_again_unchanged_keeps_no_new_version(engine, world):
    _run(engine, service.enable, actor=ACTOR, slug="acuven", bot_key="retail")
    _run(engine, service.disable, actor=ACTOR, slug="acuven")

    _run(engine, service.enable, actor=ACTOR, slug="acuven", bot_key="retail")

    assert [v["version"] for v in _versions(world)] == [1]
    assert _content(world)["live_version"] == 1
    assert _table(world.url, "config_change")[-1]["changes"] == {"managed_by": {"from": "command", "to": "page"}}


def test_a_bot_made_while_on_the_commands_is_kept_as_the_first_version(engine, world):
    _run(engine, service.enable, actor=ACTOR, slug="acuven", bot_key="newshop")
    _run(engine, service.disable, actor=ACTOR, slug="acuven")
    _run(engine, tenancy.import_bot, actor=ACTOR, slug="acuven", config=_config("newshop"))

    _run(engine, service.enable, actor=ACTOR, slug="acuven", bot_key="newshop")

    [version] = _versions(world)
    assert (version["version"], version["source"], version["config"]) == (1, "handover", _config("newshop"))
    assert _content(world)["live_version"] == 1


def test_taking_back_twice_changes_nothing_and_never_handed_over_is_refused(engine, world):
    _run(engine, service.enable, actor=ACTOR, slug="acuven", bot_key="retail")
    first = _run(engine, service.disable, actor=ACTOR, slug="acuven")
    before = _everything(world.url)

    assert _run(engine, service.disable, actor=ACTOR, slug="acuven") == tenancy.Outcome(first.id, False)
    assert _everything(world.url) == before

    with pytest.raises(tenancy.Refused, match="never handed to the page"):
        _run(engine, service.disable, actor=ACTOR, slug="beta")
    with pytest.raises(tenancy.NotFound):
        _run(engine, service.disable, actor=ACTOR, slug="nobody")
    assert _everything(world.url) == before


# --- bot import


@pytest.mark.parametrize("bot_key", ["retail", "newshop"])
def test_a_bot_on_the_page_is_not_imported_there_or_not(engine, world, bot_key):
    _run(engine, service.enable, actor=ACTOR, slug="acuven", bot_key=bot_key)
    before = _everything(world.url)

    with pytest.raises(tenancy.Refused) as refused:
        _run(engine, tenancy.import_bot, actor=ACTOR, slug="acuven", config=_config(bot_key, persona_prompt="Other."))

    assert str(refused.value) == (
        f"the bot {bot_key!r} of the tenant 'acuven' is managed on the page: take it back to the commands first "
        "(bot-content disable); nothing is imported"
    )
    assert _everything(world.url) == before


def test_another_bot_of_the_tenant_and_a_bot_on_the_commands_import_as_ever(engine, world):
    _run(engine, service.enable, actor=ACTOR, slug="acuven", bot_key="retail")

    assert _run(engine, tenancy.import_bot, actor=ACTOR, slug="acuven", config=_config("food")).changed
    # Another tenant's bot of the same key is not judged.
    _insert(world.url, "bot_content", {
        "tenant_id": world.beta, "bot_key": "food", "managed_by": "command",
        "draft": json.dumps(doc.empty_document()), "created_at": NOW_MS, "updated_at": NOW_MS,
    })
    assert _run(engine, tenancy.import_bot, actor=ACTOR, slug="beta", config=_config("retail")).changed
    assert _run(engine, tenancy.import_bot, actor=ACTOR, slug="beta", config=_config("food")).changed


# --- saving a section


@pytest.fixture
def on_page(engine, world) -> World:
    _run(engine, service.enable, actor=ACTOR, slug="acuven", bot_key="retail")
    return world


def test_a_save_raises_the_revision_and_says_who_and_when(on_page):
    world = on_page
    records = _table(world.url, "config_change")

    saved = service.save_section(_viewer(world), revision=0, section="company", content=_company(), now=NOW)

    assert saved == service.Saved(1, True)
    content = _content(world)
    assert content["draft"]["company"]["name"] == COMPANY_NAME
    assert content["draft"]["company"]["sources"]["name"] == {"kind": "typed", "by": "ding"}
    assert (content["revision"], content["draft_by"], content["draft_by_staff"], content["draft_at"]) == (
        1, "ding", 0, NOW_MS
    )
    assert (content["check_state"], content["check_revision"], content["check_reason"], content["checked_at"]) == (
        "unavailable", 1, "not_built", NOW_MS
    )
    # Saving writes no config_change row (C-8).
    assert _table(world.url, "config_change") == records


def test_acuven_staff_saving_is_marked_so(on_page):
    world = on_page

    assert service.save_section(_viewer(world, world.staff), revision=0, section="company", content=_company(),
                                now=NOW).changed

    content = _content(world)
    assert (content["draft_by"], content["draft_by_staff"]) == ("acuven-kelvin", 1)


def test_the_same_section_again_changes_nothing(on_page):
    world = on_page
    _saved_once(world)
    before = _everything(world.url)

    saved = service.save_section(_viewer(world), revision=1, section="company", content=_company(), now=LATER)

    assert saved == service.Saved(1, False)
    assert _everything(world.url) == before


def test_another_revision_is_refused_with_the_one_it_is_at(on_page):
    world = on_page
    _saved_once(world)
    before = _everything(world.url)

    refused = service.save_section(_viewer(world), revision=0, section="company", content=_company("Other"), now=LATER)

    assert refused == service.StaleRevision(revision=1)
    assert refused.reason == "stale_revision"
    assert _everything(world.url) == before


def test_invalid_content_is_refused_with_its_problems_and_nothing_written(on_page):
    world = on_page
    before = _everything(world.url)

    refused = service.save_section(
        _viewer(world), revision=0, section="products", content=[{"price": "RM 1", "restricted": None}], now=NOW
    )

    assert refused == service.ContentRefused(
        problems=({"code": "required", "section": "products", "index": 1, "field": "name"},)
    )
    assert _everything(world.url) == before


def test_a_draft_over_200_kb_is_refused_saying_how_large(on_page):
    world = on_page
    before = _everything(world.url)
    products = [_product(f"Item {n}", description="d" * 1000) for n in range(300)]

    refused = service.save_section(_viewer(world), revision=0, section="products", content=products, now=NOW)

    assert isinstance(refused, service.DraftTooLarge) and refused.reason == "draft_too_large"
    assert refused.size_bytes > doc.DRAFT_LIMIT_BYTES
    assert _everything(world.url) == before


def test_a_product_seen_is_kept_while_it_is_there(on_page):
    world = on_page
    wine = _product("Red Wine", restricted="alcohol")

    saved = service.save_section(_viewer(world), revision=0, section="products", content=[_product(), wine], seen=2,
                                 now=NOW)

    assert saved == service.Saved(1, True)
    content = _content(world)
    stored_wine = content["draft"]["products"][1]
    assert content["seen"] == {stored_wine["id"]: doc.fingerprint(stored_wine)}
    # Only being seen is a change too.
    first = content["draft"]["products"][0]
    again = [{**_product(), "id": first["id"]}, {**wine, "id": stored_wine["id"]}]
    assert service.save_section(_viewer(world), revision=1, section="products", content=again, seen=1,
                                now=NOW) == service.Saved(2, True)
    assert set(_content(world)["seen"]) == {first["id"], stored_wine["id"]}
    # The wine gone, it is not kept as seen.
    assert service.save_section(_viewer(world), revision=2, section="products", content=again[:1],
                                now=NOW) == service.Saved(3, True)
    assert _content(world)["seen"] == {first["id"]: doc.fingerprint(_content(world)["draft"]["products"][0])}


@pytest.mark.parametrize(("section", "content", "seen"), [("products", [_product()], 2), ("company", _company(), 1)])
def test_a_seen_product_not_there_is_a_bad_value(on_page, section, content, seen):
    world = on_page
    before = _everything(world.url)

    refused = service.save_section(_viewer(world), revision=0, section=section, content=content, seen=seen, now=NOW)

    assert refused == service.ContentRefused(
        problems=({"code": "bad_value", "section": section, "index": None, "field": "restriction_seen"},)
    )
    assert _everything(world.url) == before


def test_two_saving_at_once_only_one_succeeds(on_page):
    world = on_page
    results, errors = {}, {}
    # The runtime engine made before the two threads would both make it.
    assert isinstance(service.read_draft(_viewer(world), now=NOW), service.Draft)

    def run(name, account, text):
        try:
            results[name] = service.save_section(
                _viewer(world, account), revision=0, section="company", content=_company(text), now=NOW
            )
        except Exception as error:  # judged below
            errors[name] = error

    holder = raw(world.url)
    try:
        holder.begin()
        with holder.cursor() as cursor:
            cursor.execute("SELECT tenant_id FROM assignment_settings WHERE tenant_id = %s FOR UPDATE", (world.tenant,))
            threads = [
                threading.Thread(target=run, args=("ding", world.ding, "First Name")),
                threading.Thread(target=run, args=("staff", world.staff, "Second Name")),
            ]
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
    assert sorted(type(result).__name__ for result in results.values()) == ["Saved", "StaleRevision"]
    [winner] = [name for name, result in results.items() if isinstance(result, service.Saved)]
    [loser] = [result for result in results.values() if isinstance(result, service.StaleRevision)]
    assert loser.revision == 1
    content = _content(world)
    assert content["revision"] == 1
    assert content["draft"]["company"]["name"] == {"ding": "First Name", "staff": "Second Name"}[winner]


# --- who may read and save


def _expired(world):
    _execute(world.url, "UPDATE workbench_account SET expires_at = %s WHERE id = %s", (NOW_MS, world.staff))


def _disabled(world):
    _execute(world.url, "UPDATE workbench_account SET disabled_at = %s WHERE id = %s", (NOW_MS, world.ding))


WHO = {
    "colleague": (lambda w: None, lambda w: _viewer(w, w.jia, role="agent")),
    "disabled_supervisor": (_disabled, lambda w: _viewer(w)),
    "expired_staff": (_expired, lambda w: _viewer(w, w.staff)),
    "another_tenants_supervisor": (lambda w: None, lambda w: _viewer(w, w.beta_supervisor)),
    "into_another_tenant": (lambda w: None, lambda w: _viewer(w, w.ding, tenant=w.beta)),
}


@pytest.mark.parametrize("who", list(WHO))
def test_only_an_enabled_supervisor_of_the_tenant_reads_and_saves(engine, on_page, who):
    world = on_page
    _insert(world.url, "bot_content", {
        "tenant_id": world.beta, "bot_key": "retail", "managed_by": "page",
        "draft": json.dumps(doc.empty_document()), "created_at": NOW_MS, "updated_at": NOW_MS,
    })
    prepare, viewer = WHO[who]
    prepare(world)
    before = _everything(world.url)

    assert service.read_draft(viewer(world), now=NOW) == manage.Refused(manage.SUPERVISOR_ONLY)
    saved = service.save_section(viewer(world), revision=0, section="company", content=_company(), now=NOW)

    assert saved == manage.Refused(manage.SUPERVISOR_ONLY)
    assert _everything(world.url) == before


def test_a_supervisor_reads_their_own_tenants_draft(on_page):
    world = on_page
    _insert(world.url, "bot_content", {
        "tenant_id": world.beta, "bot_key": "retail", "managed_by": "page",
        "draft": json.dumps({**doc.empty_document(), "company": {**doc.empty_document()["company"], "name": "Beta"}}),
        "created_at": NOW_MS, "updated_at": NOW_MS,
    })
    _saved_once(world)

    draft = service.read_draft(_viewer(world), now=NOW)

    assert isinstance(draft, service.Draft)
    assert draft.document["company"]["name"] == COMPANY_NAME
    assert (draft.revision, draft.live_version, draft.draft_by, draft.draft_by_staff) == (1, 1, "ding", False)
    assert (draft.check_state, draft.check_reason, draft.seen) == ("unavailable", "not_built", {})
    beta = service.read_draft(_viewer(world, world.beta_supervisor, tenant=world.beta), now=NOW)
    assert beta.document["company"]["name"] == "Beta"


def test_content_not_on_the_page_is_not_there(engine, world):
    # Never handed over.
    assert service.read_draft(_viewer(world), now=NOW) == manage.Refused(service.NOT_PAGE_MANAGED)
    assert service.save_section(_viewer(world), revision=0, section="company", content=_company(),
                                now=NOW) == manage.Refused(service.NOT_PAGE_MANAGED)
    # Taken back.
    _run(engine, service.enable, actor=ACTOR, slug="acuven", bot_key="retail")
    _run(engine, service.disable, actor=ACTOR, slug="acuven")
    before = _everything(world.url)

    assert service.read_draft(_viewer(world), now=NOW) == manage.Refused(service.NOT_PAGE_MANAGED)
    assert service.save_section(_viewer(world), revision=0, section="company", content=_company(),
                                now=NOW) == manage.Refused(service.NOT_PAGE_MANAGED)
    assert _everything(world.url) == before


# --- what is written down


def test_no_log_line_or_record_carries_the_content(engine, world, caplog):
    # The app's own lines: the driver's statement log, when switched on, is not this module's to judge.
    caplog.set_level(logging.DEBUG, logger="app")
    _run(engine, service.enable, actor=ACTOR, slug="acuven", bot_key="retail")
    service.save_section(_viewer(world), revision=0, section="company", content=_company(), now=NOW)
    service.save_section(_viewer(world), revision=1, section="products",
                         content=[_product(), _product("Menu from lotus-menu.pdf")], now=NOW)
    _run(engine, service.disable, actor=ACTOR, slug="acuven")
    _run(engine, service.enable, actor=ACTOR, slug="acuven", bot_key="retail")

    logged = "\n".join(record.getMessage() for record in caplog.records if record.name.startswith("app"))
    recorded = json.dumps(_table(world.url, "config_change"), default=str, ensure_ascii=False)
    for text in (COMPANY_NAME, PRODUCT_NAME, "Nyonya", "lotus-menu.pdf", "RM 18"):
        assert text not in logged and text not in recorded
    saves = [record.getMessage() for record in caplog.records if record.name == service.__name__]
    assert saves == [
        f"content draft of tenant {world.tenant}: section company saved at revision 1",
        f"content draft of tenant {world.tenant}: section products saved at revision 2",
    ]
    assert [record["action"] for record in _table(world.url, "config_change")] == [
        "bot_content.enable", "bot_content.disable", "bot_content.enable"
    ]
