"""Reads the product list from the data the Manage Products page itself loads.

The page asks ``/myinventory/gql`` for ``listingsV2``, one page of listings at a
time, and each answer also says how many listings there are in total.  A parent's variations
are not in that list; the page asks for them with the same query plus
``parentRecords`` when a person expands the parent.  Checked
against the live page on 2026-12-26.
"""

from __future__ import annotations

import base64
import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qsl, urlsplit

from playwright.sync_api import Error as PlaywrightError, Page, Request

from .exceptions import NavigationError
from .logging_config import get_logger

logger = get_logger("feed")

LIST_PATH = "/myinventory/gql"
FEES_PATH = "/revenuecalculator/getbatchfeesamount"
#: How long one page of the list may take to arrive.
ARRIVAL_SECONDS = 60
#: The page asks for fees after it shows the list.
FEES_ARRIVAL_SECONDS = 20
#: Headers the browser sets by itself.
_BROWSER_HEADERS = {"user-agent", "referer", "origin", "host", "cookie", "content-length",
                    "accept-encoding", "connection"}
_FETCH_JS = """async ([url, headers, body]) => {
  const r = await fetch(url, {method: 'POST', headers, body: JSON.stringify(body),
                              signal: AbortSignal.timeout(60000)});
  let json = null;
  try { json = await r.json(); } catch (e) {}
  return [r.status, json];
}"""

_SECRET_KEY = re.compile(
    r"token|csrf|secret|password|cookie|credential|session_?id|authorization|e-?mail|phone",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Answer:
    """One background request of the page and what came back."""

    method: str
    path: str
    query_names: list[str]
    status: int | None
    #: Parsed JSON with credential-like fields masked; None if it was not JSON.
    body: Any


class FeedListener:
    """Collects the background data Seller Central sends to the page.

    Only requests that *finished* are kept: reading the body of one that is
    still open (a live event stream) waits forever.
    """

    def __init__(self, page: Page) -> None:
        self.page = page
        self._requests: list[Request] = []
        page.on("requestfinished", self._on_finished)

    def _on_finished(self, request: Request) -> None:
        # Bodies are read later: reading inside the event handler can deadlock.
        host = urlsplit(request.url).hostname or ""
        if host.startswith("sellercentral.amazon.") and request.resource_type in ("xhr", "fetch"):
            self._requests.append(request)

    def clear(self) -> None:
        self._requests.clear()

    def wait_for_list(self) -> Request:
        """The page's own request for the product list, once it was answered."""
        for _ in range(ARRIVAL_SECONDS * 4):
            for request in reversed(self._requests):  # the newest wins
                if _is_list_request(request):
                    return request
            self.page.wait_for_timeout(250)
        raise NavigationError(f"Amazon did not send the product list within {ARRIVAL_SECONDS}s.")

    def ask(self, original: Request, start: int, size: int,
            parent_sku: str | None = None, group: str | None = None) -> tuple[list[dict[str, Any]], int]:
        """Listings from position ``start``, and how many there are in total.

        Repeats the page's own (read-only) list request from inside the page
        with another position; for ``parent_sku``, as expanding that parent does;
        for ``group``, as choosing that listing status in the page's filter does.
        """
        body = dict(original.post_data_json)
        variables = {**body["variables"], "pagination": {"from": start, "size": size}}
        if parent_sku is not None:
            for name in ("sortRequest", "searchTerm"):
                variables.pop(name, None)
            variables["multiSelectFilters"] = [
                {"key": "LISTING_STATUS", "values": ["All"]},
                {"key": "FULFILLMENT", "values": ["AllChannels"]}]
            variables["parentRecords"] = [base64.b64encode(parent_sku.encode()).decode()]
        if group is not None:
            variables["multiSelectFilters"] = [
                {"key": "LISTING_STATUS", "values": [group]},
                {"key": "FULFILLMENT", "values": ["AllChannels"]}]
        body["variables"] = variables
        status, answer = self._repeat(original, body)
        return _unpack(answer, status)

    def wait_for_fees(self) -> Request | None:
        """The page's own request for estimated fees; None if it makes none."""
        for _ in range(FEES_ARRIVAL_SECONDS * 4):
            for request in reversed(self._requests):
                if urlsplit(request.url).path == FEES_PATH:
                    return request
            self.page.wait_for_timeout(250)
        return None

    def ask_fees(self, original: Request, products: list[dict[str, Any]]) -> dict[str, Any]:
        """Amazon's fee estimate by SKU, at each product's listed price.

        Amazon leaves out products it has no estimate for.
        """
        try:
            example = original.post_data_json["feesAmountRequestList"][0]
        except (PlaywrightError, ValueError, KeyError, IndexError, TypeError) as exc:
            raise NavigationError("The page's fee request is not in the expected format.") from exc
        wanted = [{**example, "mSku": p["sku"], "requestItemId": p["sku"], "asin": p["asin"],
                   "isFBA": p["fulfillment_channel"] == "AFN", "itemPrice": float(p["price"]),
                   "currencyUnit": p["currency"]} for p in products]
        status, answer = self._repeat(original, {"feesAmountRequestList": wanted})
        fees = answer.get("feesAmountResponseMap") if isinstance(answer, dict) else None
        if status != 200 or not isinstance(fees, dict):
            raise NavigationError(f"Amazon answered the fee request with an error (status {status}).")
        return fees

    def _repeat(self, original: Request, body: Any) -> tuple[int, Any]:
        """Send one of the page's own requests again, from inside the page, with ``body``."""
        headers = {k: v for k, v in original.headers.items()
                   if not k.startswith(("sec-", ":")) and k not in _BROWSER_HEADERS}
        try:
            status, answer = self.page.evaluate(_FETCH_JS, [original.url, headers, body])
        except PlaywrightError as exc:
            raise NavigationError(f"Could not ask Amazon for data: {exc}") from exc
        return status, answer

    def take(self) -> list[Answer]:
        """Everything since the last call.  Call before leaving the page:
        Chromium forgets the bodies of a page once another is loaded."""
        requests, self._requests = self._requests, []
        return [_read(request) for request in requests]


def _read(request: Request) -> Answer:
    parts = urlsplit(request.url)
    status, body = None, None
    try:
        response = request.response()
        if response is not None:
            status = response.status
            body = redact(response.json())
    except (PlaywrightError, ValueError) as exc:
        logger.debug("No JSON from %s: %s", parts.path, exc)
    names = [name for name, _ in parse_qsl(parts.query, keep_blank_values=True)]
    return Answer(request.method, parts.path, names, status, body)


def redact(value: Any) -> Any:
    """A copy of a JSON value with credential-like fields masked."""
    if isinstance(value, dict):
        return {k: "***" if _SECRET_KEY.search(str(k)) and v else redact(v)
                for k, v in value.items()}
    if isinstance(value, list):
        return [redact(item) for item in value]
    return value


def _is_list_request(request: Request) -> bool:
    if urlsplit(request.url).path != LIST_PATH:
        return False
    try:
        asked = request.post_data_json
        return "listingsV2" in asked["query"] and "pagination" in asked["variables"]
    except (PlaywrightError, ValueError, KeyError, TypeError):
        return False


def _unpack(body: Any, status: int | None) -> tuple[list[dict[str, Any]], int]:
    try:
        found = body["data"]["listingsV2"]
        listings, total = found["listings"], int(found["count"])
        if not isinstance(listings, list):
            raise TypeError
    except (KeyError, TypeError, ValueError) as exc:
        raise NavigationError(
            f"Amazon answered the product list with an error (status {status}{_reason(body)})."
        ) from exc
    return listings, total


def _reason(body: Any) -> str:
    """What Amazon itself says went wrong, if it does."""
    try:
        return ": " + " ".join(str(body["errors"][0]["message"]).split())[:200]
    except (KeyError, IndexError, TypeError):
        return ""
