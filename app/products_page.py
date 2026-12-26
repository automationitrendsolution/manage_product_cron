"""The Manage Products page: opening it, page by page, with a working session.

Read-only.  Nothing here clicks anything on the products page itself; the pages
of the list are reached through ``pageIndex`` in the address.
"""

from __future__ import annotations

import time
from enum import Enum
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from playwright.sync_api import Error as PlaywrightError, Page

from .account_picker import AccountPicker
from .auth import is_showing_sign_in, is_sign_in_url, sign_in
from .browser import BrowserSession, safe_url
from .config import Settings
from .exceptions import AccountChoiceError, AuthenticationError, NavigationError
from .logging_config import get_logger
from .selectors import Selectors

logger = get_logger("products-page")

#: How long Amazon's sign-in redirects may take to bounce back.
REDIRECT_SETTLE_SECONDS = 30
#: How long the header may take to show which account is open.
ACCOUNT_HEADER_MS = 30_000

_LOGIN_HINT = "Sign in by hand: uv run python run.py --login"


def page_url(url: str, index: int) -> str:
    """``url`` with its ``pageIndex`` set; every other filter is kept."""
    parts = urlsplit(url)
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k != "pageIndex"]
    return urlunsplit(parts._replace(query=urlencode([*query, ("pageIndex", str(index))])))


class SessionState(str, Enum):
    """What it took to reach the page."""

    REUSED = "saved session still valid"
    PASSWORD = "session had lapsed; the saved password was enough"


class ProductsPage:
    def __init__(self, session: BrowserSession, settings: Settings, selectors: Selectors) -> None:
        self.session = session
        self.settings = settings
        self.sel = selectors
        self.picker = AccountPicker(session, selectors, settings.account_marketplace,
                                    settings.account_name)

    @property
    def page(self) -> Page:
        return self.session.page

    def open(self, *, allow_sign_in: bool = True) -> SessionState:
        """Load the first page of the list.

        Raises:
            AuthenticationError: A person has to sign in.
            NavigationError: Seller Central opened some other page.
        """
        state = SessionState.REUSED
        self.goto()

        if is_showing_sign_in(self.session, self.sel):
            if not allow_sign_in:
                self.session.capture_failure("signed-out")
                raise AuthenticationError(f"Seller Central is asking to sign in. {_LOGIN_HINT}")
            sign_in(self.session, self.settings, self.sel)
            state = SessionState.PASSWORD
            self.goto()
            if is_showing_sign_in(self.session, self.sel):
                self.session.capture_failure("still-signed-out")
                raise AuthenticationError(f"Still signed out after signing in. {_LOGIN_HINT}")

        if self.picker.is_showing():
            self.picker.choose()
            self.goto()
            if self.picker.is_showing():
                self.session.capture_failure("account-picker-again")
                raise AuthenticationError(
                    f"Seller Central asked for the account again after one was chosen. {_LOGIN_HINT}"
                )

        self._assert_on_products_page()
        self._assert_right_account()
        logger.info("Signed in; the Manage Products page is open (%s)", state.value)
        return state

    def open_index(self, index: int) -> None:
        """Load page ``index`` (from 0) of the list in the session ``open`` set up."""
        self.goto(index)
        if is_showing_sign_in(self.session, self.sel):
            self.session.capture_failure("signed-out-midway")
            raise AuthenticationError(f"Seller Central signed us out midway. {_LOGIN_HINT}")
        self._assert_on_products_page()

    def _assert_on_products_page(self) -> None:
        # Amazon sends users without permission to another page, silently.
        path = urlsplit(self.page.url).path.rstrip("/")
        if path != self.settings.products_path.rstrip("/"):
            self.session.capture_failure("wrong-page")
            raise NavigationError(
                f"Expected the Manage Products page but Seller Central opened "
                f"{safe_url(self.page.url)}. Check that this user can view Manage Products."
            )

    def _assert_right_account(self) -> None:
        """Amazon may remember another account; never read that one as ours."""
        wanted = self.settings.account_name
        if not wanted:
            return
        header = self.sel.find(self.page, "account_header", timeout_ms=ACCOUNT_HEADER_MS)
        if header is None:
            self.session.capture_failure("account-unknown")
            raise NavigationError("Could not see which account is open ('account_header').")
        shown = [line.strip() for line in header.inner_text().splitlines() if line.strip()]
        if shown != [wanted, self.settings.account_marketplace]:
            self.session.capture_failure("wrong-account")
            raise AccountChoiceError(
                f"The open account is {' > '.join(shown)}, not {wanted} > "
                f"{self.settings.account_marketplace}, so nothing was read."
            )

    def goto(self, index: int = 0) -> None:
        """Load the page, riding out Amazon's redirect through ``/ap/signin``.

        Even with a valid session, Seller Central often bounces a page load
        through sign-in and straight back.  Wait until the URL has left it, or
        a real sign-in form is showing.
        """
        logger.info("Opening page %d of the product list", index + 1)
        url = page_url(self.settings.products_url, index)
        try:
            self.page.goto(url, wait_until="domcontentloaded")
        except PlaywrightError as exc:
            if "interrupted by another navigation" not in str(exc):
                raise NavigationError(f"Could not open the page: {exc}") from exc
            logger.debug("Amazon redirected during page load (session check); waiting for it")
        deadline = time.monotonic() + REDIRECT_SETTLE_SECONDS
        while time.monotonic() < deadline:
            try:
                self.page.wait_for_load_state("domcontentloaded", timeout=10_000)
            except PlaywrightError:
                pass
            if not is_sign_in_url(self.page.url):
                break
            if self.sel.present(self.page, "sign_in_marker", timeout_ms=1_000):
                break
            self.page.wait_for_timeout(500)
        if index:
            return  # already signed in: the list data itself is waited for
        try:
            self.page.wait_for_load_state("networkidle", timeout=15_000)
        except PlaywrightError:
            pass
