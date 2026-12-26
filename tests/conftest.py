"""Tests never reach Amazon: every request is answered by a local fake."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.config import Settings, load_settings

_KEYS = ("PRODUCTS_URL", "ACCOUNT_MARKETPLACE", "ACCOUNT_NAME", "AMAZON_EMAIL", "AMAZON_PASSWORD",
         "AMAZON_AUTO_LOGIN", "SELECTORS_FILE", "HEADLESS", "BROWSER_TIMEOUT_MS", "BROWSER_ARGS",
         "BROWSER_NO_SANDBOX", "LOG_LEVEL", "DB_HOST", "DB_PORT", "DB_NAME", "DB_USER",
         "DB_PASSWORD", "DB_TABLE", "DB_SSL_CA", "DB_SSL_DISABLED", "DB_SSL_VERIFY_CERT",
         "DB_CONNECT_TIMEOUT_SECONDS", "LOG_RETENTION_DAYS")


@pytest.fixture(autouse=True)
def isolated_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr("app.config.load_dotenv", lambda *_a, **_k: False)
    for key in _KEYS:
        monkeypatch.delenv(key, raising=False)
    # No name resolves, so anything the fake does not answer fails instead of
    # reaching the real site.
    monkeypatch.setenv("BROWSER_ARGS", "--host-resolver-rules=MAP * ~NOTFOUND")
    for name in ("SESSION", "SCREENSHOT", "INSPECT", "OUTPUT", "STATE", "LOG"):
        monkeypatch.setenv(f"{name}_DIR", str(tmp_path / name.lower()))
    # The fake page loads at once; the real one needs the longer wait.
    monkeypatch.setattr("app.inspector.STABLE_SECONDS", 1)


@pytest.fixture
def settings() -> Settings:
    loaded = load_settings()
    loaded.ensure_directories()
    return loaded


def make_listing(sku: str, **changes) -> dict:
    """A listing shaped like the live data on 2026-12-26, with made-up values."""
    money = lambda amount: {"price": {"amount": amount, "currencyUnit": "USD"}}
    return {
        "contributorToken": "sekret",
        "coreListingFields": {"asin": "B0TEST", "sku": sku, "fnSku": "X00", "fulfillmentChannel": "AFN"},
        "listingData": {"title": f"Fan \u2013 {sku}", "productType": "FAN", "numberOfChildren": 0,
                        "dateCreated": "12/26/2026 00:18:31", "lastUpdated": "12/26/2026 00:20:41",
                        "parentSku": None, "last30DayUnitsSold": 3},
        "status": {"status": "ACTIVE", "statusText": "Active", "inlineActionText": None},
        "availability": {"quantity": 7, "reserved": {"fcTransfer": 1}},
        "offers": [{"price": money("9.50"), "businessPrice": money(None),
                    "condition": {"condition": "New", "subCondition": "New"}}],
        "pricing": {"competitionState": {"salesRank": {"rank": "28,895", "productCategory": "Home"}}},
        **changes,
    }
