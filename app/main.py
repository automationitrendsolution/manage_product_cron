"""What each command does: run, dry run, sign in, check the session, inspect the page."""

from __future__ import annotations

import csv
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any

from playwright.sync_api import Request

from .auth import is_showing_sign_in, sign_in_interactive
from .browser import BrowserSession
from .config import DatabaseConfig, Settings
from .database import ProductRepository
from .exceptions import (
    AuthenticationError, IncompleteDataError, ManageProductsError, ProductDataError,
)
from .feed import FeedListener
from .inspector import save_page, wait_until_stable
from .logging_config import IST, get_logger
from .processor import ALL_COLUMNS, GROUP_COLUMN, GROUPS, add_fees, to_row
from .products_page import ProductsPage
from .selectors import Selectors
from .timeutils import file_stamp, now_utc

logger = get_logger("main")

Row = dict[str, Any]

LAST_LOGIN_FILE = "last_login.txt"
SESSION_LOG = "session_checks.log"
#: Products asked for at a time (checked on the live page on 2026-12-26).
PAGE_SIZE = 100
#: A failed request is tried again, after a pause, from a freshly opened page.
ASK_ATTEMPTS = 3
RETRY_PAUSE_MS = 5_000
#: Requests inside parents with hundreds of variations fail more often (seen every
#: night on the server), so they get more tries, each for half as many products.
VARIATION_ATTEMPTS = 5
MIN_PAGE_SIZE = 25
#: Fees asked for at a time, as the page does; 100 is refused.
FEE_BATCH = 20
#: After this many failed batches in a row, the other fees are left blank.
FEE_FAILURES = 3


def run(
    settings: Settings, database: DatabaseConfig, *, headless: bool | None = None
) -> list[tuple[str, str]]:
    """Read every product and save them as today's rows."""
    logger.info("Step 1 of 3: Connect to the database")
    repository = ProductRepository.connect(database)
    try:
        repository.prepare()  # before the browser: a bad login should fail fast
        logger.info("Step 2 of 3: Read the products from Amazon")
        rows, _, missing = read_products(settings, headless=headless)
        logger.info("Step 3 of 3: Save to the database")
        now = now_utc()
        day = now.astimezone(IST).date()
        key = {"day": day, "account": settings.account_name or "",
               "marketplace": settings.account_marketplace}
        lines = [*_describe(rows), *(("Missing", text) for text in missing)]
        if missing and repository.count_grouped(**key) > _count_grouped(rows):
            logger.warning("An earlier run that day is more complete, so it is kept")
            return [*lines, ("Database", f"Not changed: the more complete rows for {day} are kept")]
        replaced = repository.save(rows, **key, now=now.replace(tzinfo=None, microsecond=0))
    finally:
        repository.dispose()
    text = f"Saved {len(rows)} rows for {day}"
    if replaced:
        text += f", replacing {replaced} from an earlier run that day"
    return [*lines, ("Database", text)]


def dry_run(
    settings: Settings, *, headless: bool | None = None, max_pages: int | None = None
) -> list[tuple[str, str]]:
    """Read the products into a CSV.  Never opens the database."""
    rows, complete, missing = read_products(settings, headless=headless, max_pages=max_pages)
    path = settings.output_dir / f"{file_stamp()}_products.csv"
    _write_csv(path, rows)
    lines = [*_describe(rows), *(("Missing", text) for text in missing)]
    if not complete:
        lines.append(("Note", f"Only the first {max_pages} page(s) were read, as asked"))
    return [*lines, ("Database", "Not changed: this was only a test"), ("File", str(path))]


def read_products(
    settings: Settings, *, headless: bool | None = None, max_pages: int | None = None
) -> tuple[list[Row], bool, list[str]]:
    """Every product with its variations, whether the whole list was read, and
    which extra details could not be read."""
    with BrowserSession(settings, headless=headless) as session:
        page = ProductsPage(session, settings, Selectors(settings.selectors_file))
        return _Reader(page, FeedListener(session.page)).read(max_pages)


class _Reader:
    """Reads the list, then the variations inside each parent."""

    def __init__(self, page: ProductsPage, listener: FeedListener) -> None:
        self.page = page
        self.listener = listener
        self.original: Request | None = None
        self.missing: list[str] = []

    def read(self, max_pages: int | None) -> tuple[list[Row], bool, list[str]]:
        """
        Raises:
            IncompleteDataError: Fewer products were read than Amazon says there are.
        """
        products: dict[str, Row] = {}
        total, complete = self._read_all(products, None, max_pages)
        if not total:
            self.page.session.capture_failure("no-products")
            raise ProductDataError("Amazon says this list has no products.")
        parents = [row for row in products.values() if row["number_of_children"]]
        logger.info("Reading the variations of %d parent(s)", len(parents))
        for number, parent in enumerate(parents, start=1):
            found: dict[str, Row] = {}
            self._read_all(found, parent["sku"], None)
            for row in found.values():
                row["parent_sku"], row["parent_asin"] = parent["sku"], parent["asin"]
            products.update(found)
            if number % 20 == 0 or number == len(parents):
                logger.info("Parent %d of %d: %d products so far", number, len(parents),
                            len(products))
        try:
            if complete:
                self._add_groups(products)
            self._add_fees(list(products.values()))
        except AuthenticationError as exc:
            # Every product is read by now; only the extra details are lost.
            logger.warning("Amazon ended the sign-in; keeping the products already read: %s", exc)
            self.missing.append("Amazon ended the sign-in, so listing_group is blank for some "
                                "products and there are no fees. Before the next run, sign in "
                                "with: uv run python run.py --login")
        return list(products.values()), complete, self.missing

    def _add_groups(self, products: dict[str, Row]) -> None:
        """Mark what Amazon counts as Active and Inactive.  A failure leaves it blank.

        Raises:
            AuthenticationError: Amazon ended the sign-in; asking for more is pointless.
        """
        for group in GROUPS:
            logger.info("Reading which products Amazon counts as %s", group)
            found: dict[str, Row] = {}
            for attempt in (1, 2):
                try:
                    self._read_all(found, None, None, group)
                    break
                except IncompleteDataError as exc:
                    # Statuses change all day, so a list can shift while it is read.
                    if attempt == 2:
                        logger.warning("listing_group is blank for a few products: %s",
                                       str(exc).replace(" Nothing was saved.", ""))
                except AuthenticationError:
                    self._mark(products, found, group)
                    raise
                except ManageProductsError as exc:
                    logger.warning("Could not read all %s products: %s", group, exc)
                    self.missing.append(f"listing_group is blank for some {group} products")
                    break
            self._mark(products, found, group)

    @staticmethod
    def _mark(products: dict[str, Row], found: dict[str, Row], group: str) -> None:
        for sku in found.keys() & products.keys():
            products[sku][GROUP_COLUMN] = group

    def _add_fees(self, rows: list[Row]) -> None:
        """Estimated fees.  A failure leaves them blank: it is no reason to lose the day."""
        wanted = [row for row in rows if row["asin"] and row["price"] and not row["is_parent"]]
        logger.info("Reading the estimated fees of %d product(s) that have a price", len(wanted))
        original = self.listener.wait_for_fees() if wanted else None
        if original is None:
            if wanted:
                logger.warning("The page did not ask for fees, so they are left blank")
            return
        failed_in_a_row = failed = 0
        for start in range(0, len(wanted), FEE_BATCH):
            batch = wanted[start:start + FEE_BATCH]
            fees = self._ask_fees(original, batch)
            if fees is None:
                failed += len(batch)
                failed_in_a_row += 1
                if failed_in_a_row == FEE_FAILURES:
                    failed += max(0, len(wanted) - start - FEE_BATCH)
                    break
                continue
            failed_in_a_row = 0
            for row in batch:
                add_fees(row, fees.get(row["sku"]))
            done = start + len(batch)
            if done % 1000 == 0:
                logger.info("Fees: %d of %d products", done, len(wanted))
        if failed:
            logger.warning("Fees could not be read for %d product(s); they are left blank", failed)

    def _ask_fees(self, original: Request, batch: list[Row]) -> dict[str, Any] | None:
        for attempt in range(1, ASK_ATTEMPTS + 1):
            try:
                return self.listener.ask_fees(original, batch)
            except ManageProductsError as exc:
                logger.debug("Fees, try %d: %s", attempt, exc)
                if attempt < ASK_ATTEMPTS:
                    self.page.page.wait_for_timeout(RETRY_PAUSE_MS)
        return None

    def _read_all(
        self, products: dict[str, Row], parent: str | None, max_pages: int | None,
        group: str | None = None,
    ) -> tuple[int, bool]:
        """Fill ``products`` with one list.  Returns Amazon's total and if all was read."""
        what = f"variations of {parent}" if parent else f"{group} products" if group else "products"
        start, size, index, total = 0, PAGE_SIZE, 0, 1
        while start < total:
            if max_pages is not None and index >= max_pages:
                return total, False
            rows, total, size = self._ask(what, start, size, parent, group)
            if not rows and total:
                raise IncompleteDataError(f"Amazon says there are {total} {what} but sent none "
                                          f"after {len(products)}. Nothing was saved.")
            products.update((row["sku"], row) for row in rows)
            start += size
            index += 1
            if parent is None and total and (index % 5 == 0 or index * PAGE_SIZE >= total):
                logger.info("Page %d of %d: %d products so far", index, -(-total // PAGE_SIZE),
                            len(products))
        if len(products) < total:
            # The list moves when a product is added meanwhile; the newest come first.
            rows, total, _ = self._ask(what, 0, size, parent, group)
            products.update((row["sku"], row) for row in rows)
        if len(products) < total:
            raise IncompleteDataError(f"Amazon says there are {total} {what} but only "
                                      f"{len(products)} were read. Nothing was saved.")
        return total, True

    def _ask(self, what: str, start: int, size: int, parent: str | None,
             group: str | None) -> tuple[list[Row], int, int]:
        """The products from ``start``, Amazon's total, and how many were asked for."""
        attempts = VARIATION_ATTEMPTS if parent else ASK_ATTEMPTS
        for attempt in range(1, attempts + 1):
            try:
                if self.original is None:
                    self.listener.clear()
                    self.page.open()
                    self.original = self.listener.wait_for_list()
                listings, total = self.listener.ask(self.original, start, size, parent, group)
                return [to_row(listing) for listing in listings], total, size
            except ManageProductsError as exc:
                if not exc.transient or attempt == attempts:
                    raise
                logger.warning("Try %d of %d failed for %s (%d from position %d), opening the "
                               "page again: %s", attempt, attempts, what, size, start,
                               str(exc).splitlines()[0])
                if parent and size // 2 >= MIN_PAGE_SIZE:
                    size //= 2
                self.original = None
                self.page.page.wait_for_timeout(RETRY_PAUSE_MS)
        raise AssertionError("unreachable")


def _count_grouped(rows: list[Row]) -> int:
    return sum(row[GROUP_COLUMN] is not None for row in rows)


def _describe(rows: list[Row]) -> list[tuple[str, str]]:
    statuses = Counter(row["status_text"] or row["status"] for row in rows)
    variations = sum(row["parent_sku"] is not None for row in rows)
    groups = Counter(row[GROUP_COLUMN] for row in rows)
    counted = [f"{groups[name]} {name}" for name in GROUPS]
    return [("Products", f"{len(rows)}, of which {variations} are variations of a parent"),
            ("On page", f"{sum(groups[name] for name in GROUPS)} ({' + '.join(counted)})"),
            ("Fees", f"{sum(row['estimated_total_fees'] is not None for row in rows)} products have a fee estimate"),
            ("Status", ", ".join(f"{name} {n}" for name, n in statuses.most_common()))]


def _load_everything(page: ProductsPage) -> None:
    """Wait for the page, then scroll down in case rows load only when seen."""
    settled = wait_until_stable(page.page)
    page.page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
    if not (wait_until_stable(page.page) and settled):
        logger.warning("The page was still changing; reading it as it is")


def login(settings: Settings, *, headed: bool) -> None:
    """Sign-in by a person.  The session is saved in ``SESSION_DIR``."""
    selectors = Selectors(settings.selectors_file)
    with BrowserSession(settings, headless=not headed) as session:
        page = ProductsPage(session, settings, selectors)
        page.goto()
        if headed:
            print("\n" + "=" * 72)
            print("A browser window has opened. In it:")
            print("  1. Sign in to Seller Central (email, password, code).")
            print("     Tick 'Keep me signed in' and \"Don't require a code on this browser\".")
            print("  2. If 'Select an account' appears, leave it: this tool picks "
                  f"'{settings.account_marketplace}'.")
            print("Then come back here and press Enter. Do NOT close the browser window.")
            print("=" * 72)
            try:
                input("Press Enter once you are signed in... ")
            except EOFError as exc:
                raise AuthenticationError(
                    "This needs a terminal you can type in. Open one and run --login there."
                ) from exc
            if not session.is_open:
                raise AuthenticationError(
                    "The browser window was closed too early. Run --login again and leave it open."
                )
        else:
            _login_in_terminal(page, settings, selectors)

        page.open(allow_sign_in=False)
        _last_login(settings).write_text(now_utc().isoformat(), encoding="utf-8")
    print("\nOK: signed in, and the Manage Products page opens.")


def _login_in_terminal(page: ProductsPage, settings: Settings, selectors: Selectors) -> None:
    """Sign in without a window.  The form is filled in once at most."""
    session = page.session
    if not is_showing_sign_in(session, selectors):
        page.goto()  # on a slow server Amazon may send us to sign-in only later
    if not is_showing_sign_in(session, selectors):
        return
    logger.info("Signing in; a code may be asked for here")
    sign_in_interactive(session, settings, selectors)
    if is_showing_sign_in(session, selectors):
        details = session.capture_failure("signin-unfinished")
        raise AuthenticationError(
            f"Amazon did not finish the sign-in. It stopped at '{details.get('title', '?')}' "
            f"({details.get('url', '?')}). The picture shows what it is asking for."
        )


def check_session(settings: Settings, *, headless: bool | None = None) -> str:
    """Can the page be opened right now with nobody present?  Logs the answer."""
    age = _session_age(settings)
    try:
        with BrowserSession(settings, headless=headless) as session:
            page = ProductsPage(session, settings, Selectors(settings.selectors_file))
            result = "OK     | " + page.open().value
    except ManageProductsError as exc:
        _record_check(settings, age, f"FAILED | {type(exc).__name__}: {exc}")
        raise
    _record_check(settings, age, result)
    return f"{result} (signed in {age} ago)"


def inspect_page(settings: Settings, *, headless: bool | None = None) -> Path:
    """Save the structure and background data of the list's first two pages."""
    folder = settings.inspect_dir / file_stamp()
    with BrowserSession(settings, headless=headless) as session:
        listener = FeedListener(session.page)
        page = ProductsPage(session, settings, Selectors(settings.selectors_file))
        for index in (0, 1):
            listener.clear()
            if index == 0:
                page.open()
            else:
                page.open_index(index)
            _load_everything(page)
            save_page(session.page, listener.take(), folder / f"page-{index + 1}")
    return folder


# -- helpers ------------------------------------------------------------------


def _write_csv(path: Path, rows: list[Row]) -> None:
    # utf-8-sig: Excel needs the marker to show non-English characters.
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(ALL_COLUMNS))
        writer.writeheader()
        writer.writerows(rows)


def _last_login(settings: Settings) -> Path:
    return settings.state_dir / LAST_LOGIN_FILE


def _session_age(settings: Settings) -> str:
    try:
        signed_in = datetime.fromisoformat(_last_login(settings).read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return "unknown time"
    minutes = int((now_utc() - signed_in).total_seconds() // 60)
    return f"{minutes // 60}h {minutes % 60:02d}m"


def _record_check(settings: Settings, age: str, result: str) -> None:
    line = f"{now_utc().astimezone(IST):%Y-%m-%d %H:%M:%S} IST | {age} after sign-in | {' '.join(result.split())}\n"
    with (settings.log_dir / SESSION_LOG).open("a", encoding="utf-8") as handle:
        handle.write(line)
