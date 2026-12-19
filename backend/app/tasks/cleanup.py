"""Put the two back offices, and the workbench, back the way the next demo wants to find them.

Run between demos, on the VPS where the credentials are:

    docker exec ai_chatbot_backend python -m app.tasks.cleanup

It talks to both back offices over HTTPS like everything else here, so the
four steps of theirs run anywhere a `.env` with the two accounts does. The
last step is in this service's own database, and only on the Demo instance.

Five kinds of leftovers, and only four of them need doing here.

Redis is the one that does not: a customer profile carries a seven-day rolling
TTL, so a number that stops writing forgets itself. That is deliberate rather
than lazy -- the profile is the thing that lets a customer come back tomorrow
and be recognised, and a cleanup that cleared it would delete the feature.

The back offices' three are cleared here, each by a rule narrow enough that it
cannot reach the seed data the demo is shown against:

  * CRM cards this bot filed onto a customer who was already on the books --
    deleted one at a time, because the customer must stay.
  * CRM contacts this bot opened -- deleted whole, cards and all.
    Both go by `[DEMO]`, and the console seed's rows carry `[DEMO-SEED]` for
    that reason (`app/tasks/seed_crm.py`): they are named by conversations the
    console shows all day, so a cleanup that swept them up would leave the
    board disagreeing with the screen beside it.
  * ERP trade accounts this bot opened -- deleted by their `WA-` code prefix.
    erp_os's own demo reset does not touch `customers`, so without this they
    accumulate one per demo forever.

and one that is asked for rather than performed: the ERP's transactional
documents. Orders here reach FULLY_SHIPPED and INVOICED, and erp_os has no
route that deletes or cancels either, so `POST /api/admin/demo-reset` is the
only way -- see `_reset_documents` for why its answer is not evidence.

The fifth is the workbench's assignment (DESIGN_WORKBENCH.md D-20), reset by
app/workbench/demo_reset.py on the industry demo tenant alone (its slug from
bots/registry.py's `demo_tenant`): the rounds going on on its channels that
assign ended, its assignment records and notices deleted, its colleagues
away; its accounts, groups, categories and settings kept, so the next demo
opens on an empty queue. Only with CHATBOT_ENV `demo`, and only once the
database's instance record says the same, as cleanup_coexistence.py checks
it; otherwise the database is not touched and that is a problem reported. A
database error is reported by its type and number alone.

A stage that fails does not stop the ones after it, and the exit status is
non-zero if anything at all went wrong. Half a cleanup reported as a success is
how a demo starts against data nobody expected.
"""

from __future__ import annotations

import logging
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy.engine import Engine

from app.bots import registry
from app.config import settings
from app.services import crm_client, erp_client
from app.services.api_client import ApiClientError
from app.tenancy import db
from app.workbench import demo_reset

logger = logging.getLogger(__name__)

# The instance the workbench's reset runs on, and nowhere else.
DEMO = "demo"
# The reset waits on the workbench's locks, so longer than the app's own reads.
WORKBENCH_READ_TIMEOUT_SECONDS = 60.0

# The reset truncates fifteen-odd tables and reseeds stock behind a Celery
# worker, so it is neither instant nor slow enough to walk away from.
RESET_TIMEOUT_SECONDS = 180
RESET_POLL_SECONDS = 3

# What `DemoResetStatus` calls a run that is over, whichever way it went
# (`erp_os/backend/app/enums.py:237`). Anything else means still running.
RESET_FINISHED = ("SUCCESS", "FAILURE", "ROLLED_BACK")


@dataclass
class Report:
    """What the run did, and everything that went wrong while it did it."""

    cards_deleted: int = 0
    contacts_deleted: int = 0
    accounts_deleted: int = 0
    documents: str = "not attempted"
    workbench: str = "not attempted"
    problems: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.problems

    def lines(self) -> list[str]:
        summary = [
            f"CRM cards deleted:     {self.cards_deleted}",
            f"CRM contacts deleted:  {self.contacts_deleted}",
            f"ERP accounts deleted:  {self.accounts_deleted}",
            f"ERP documents:         {self.documents}",
            f"Workbench reset:       {self.workbench}",
        ]
        if self.problems:
            summary.append("")
            summary.append(f"{len(self.problems)} problem(s):")
            summary.extend(f"  - {problem}" for problem in self.problems)
        return summary


def _clear_crm_cards(client: crm_client.CrmClient, report: Report) -> None:
    """Delete the cards this bot filed onto customers who were already here.

    These are the ones that cannot be cleared by deleting a contact: the
    customer underneath is seed data, and the demo is shown against them.

    Run before the contacts rather than after. The other order works -- deleting
    a contact cascades to its cards -- but it would spend a request per card
    finding out the card was already gone.
    """
    for deal in client.all_deals():
        if not crm_client.is_marked(deal.get("title")):
            continue
        try:
            client.delete_deal(deal["id"])
        except ApiClientError as exc:
            report.problems.append(f"CRM card {deal.get('id')} was not deleted: {exc}")
            continue
        report.cards_deleted += 1


def _clear_crm_contacts(client: crm_client.CrmClient, report: Report) -> None:
    """Delete the contacts this bot opened, each taking its own cards with it."""
    for contact in client.all_contacts():
        if not crm_client.is_marked(contact.get("notes")):
            continue
        try:
            client.delete_contact(contact["id"])
        except ApiClientError as exc:
            report.problems.append(f"CRM contact {contact.get('id')} was not deleted: {exc}")
            continue
        report.contacts_deleted += 1


def _clear_erp_accounts(client: erp_client.ErpClient, report: Report) -> None:
    """Retire the trade accounts opened over WhatsApp."""
    for customer in client.demo_customers():
        try:
            client.delete_customer(customer["id"])
        except ApiClientError as exc:
            report.problems.append(
                f"ERP account {customer.get('code')} was not deleted: {exc}"
            )
            continue
        report.accounts_deleted += 1


def _reset_documents(client: erp_client.ErpClient, report: Report) -> None:
    """Ask erp_os to wipe its documents, then find out whether it did.

    The two steps are not the same step. `POST /api/admin/demo-reset` enqueues a
    Celery job and answers `status: queued` either way, so with no worker
    running it reports a success that never happens -- the reason this waits on
    the history instead. A run that is still going when the wait runs out is
    reported as exactly that, because it may well finish afterwards.

    What comes back is a reseeded ERP rather than an empty one: the reset also
    re-runs `seed_initial_stock` and `seed_transactional`, so the products keep
    their stock and the seeded orders return. `skus` and `customers` are not in
    `RESET_TABLES` at all, which is why a hand-made SKU survives this.
    """
    already_seen = {row.get("id") for row in client.demo_reset_history()}
    client.start_demo_reset()

    deadline = time.monotonic() + RESET_TIMEOUT_SECONDS
    while True:
        reset_run = next(
            (
                row
                for row in client.demo_reset_history()
                if row.get("id") not in already_seen
            ),
            None,
        )
        if reset_run is not None and str(reset_run.get("status")) in RESET_FINISHED:
            break
        if time.monotonic() >= deadline:
            report.problems.append(
                "ERP documents: no finished reset appeared in "
                f"/api/admin/demo-reset/history within {RESET_TIMEOUT_SECONDS}s. "
                "The job was queued; check that erp_celery_worker is running."
            )
            report.documents = "queued, never confirmed"
            return
        time.sleep(RESET_POLL_SECONDS)

    status = str(reset_run.get("status"))
    report.documents = f"reset {status.lower()}"
    if status != "SUCCESS":
        report.problems.append(
            f"ERP documents: the reset finished {status} -- {reset_run.get('error_message')}"
        )


def _error_number(error: Exception) -> int | None:
    """MySQL's number for the error, when it has one."""
    args = getattr(getattr(error, "orig", None), "args", ())
    return args[0] if args and isinstance(args[0], int) else None


def _workbench_engine() -> Engine:
    """An engine for the instance's database, once its instance record says it is the Demo's.

    InstanceError when it does not, or has no record; a database error as it is.
    """
    engine = db.engine_from_url(
        settings.mysql_url, feature="the workbench's demo reset", read_timeout=WORKBENCH_READ_TIMEOUT_SECONDS
    )
    try:
        with engine.connect() as connection:
            if not db.has_instance_table(connection):
                raise db.InstanceError(
                    f"this database has no {db.INSTANCE_TABLE} table: the migrations have not run "
                    "against it; refusing to use it"
                )
            db.check_instance(db.recorded_env(connection), DEMO)
    except BaseException:
        engine.dispose()
        raise
    return engine


def _reset_workbench(report: Report) -> None:
    """Reset the workbench's assignment on the industry demo tenant (D-20), on the Demo instance only.

    Anywhere else the database is not even connected to. Whatever goes wrong
    is one problem: an error by its type and number, never its words, which
    could quote a customer's number.
    """
    report.workbench = "not reset"
    if settings.chatbot_env != DEMO:
        report.problems.append(
            f"the workbench was not reset: CHATBOT_ENV is {settings.chatbot_env!r}, "
            f"and only the {DEMO} instance has demo data to reset"
        )
        return
    try:
        engine = _workbench_engine()
    except db.InstanceError as error:
        report.problems.append(f"the workbench was not reset: {error}")
        return
    except Exception as error:
        report.problems.append(f"the workbench was not reset: the database could not be checked ({_described(error)})")
        return
    slug = registry.demo_tenant()
    try:
        result = demo_reset.reset(engine, slug=slug, now=datetime.now())
    except Exception as error:
        report.problems.append(f"the workbench was not reset ({_described(error)}); nothing of it was changed")
        return
    finally:
        engine.dispose()
    if not result.found:
        report.problems.append(f"the workbench was not reset: this database has no tenant {slug!r}")
        return
    report.workbench = (
        f"{result.rounds_ended} round(s) ended, {result.events_deleted} record(s) and "
        f"{result.notices_deleted} notice(s) deleted, {result.went_away} online colleague(s) set away"
    )


def _described(error: Exception) -> str:
    number = _error_number(error)
    return type(error).__name__ if number is None else f"{type(error).__name__}, error {number}"


def run() -> Report:
    """Clear both back offices and the workbench, and say what happened."""
    report = Report()

    crm = crm_client.client()
    try:
        _clear_crm_cards(crm, report)
    except ApiClientError as exc:
        report.problems.append(f"the CRM pipeline could not be read: {exc}")

    try:
        _clear_crm_contacts(crm, report)
    except ApiClientError as exc:
        report.problems.append(f"the CRM contact book could not be read: {exc}")

    erp = erp_client.client()
    try:
        _clear_erp_accounts(erp, report)
    except ApiClientError as exc:
        report.problems.append(f"ERP accounts could not be cleared: {exc}")

    try:
        _reset_documents(erp, report)
    except ApiClientError as exc:
        report.problems.append(f"ERP documents could not be reset: {exc}")
        report.documents = "not reset"

    _reset_workbench(report)
    return report


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    report = run()
    print("\n".join(report.lines()))
    return 0 if report.ok else 1


if __name__ == "__main__":
    sys.exit(main())
