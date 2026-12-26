"""The whole read, in a real Chromium, against a fake Seller Central."""

from __future__ import annotations

import base64
import csv
from urllib.parse import urlsplit

import pytest
from sqlalchemy import create_engine, text

import run
from app import main as commands
from app.browser import BrowserSession
from app.config import load_settings
from app.database import ProductRepository
from app.exceptions import AccountChoiceError, AuthenticationError, IncompleteDataError, NavigationError, ProductDataError
from tests.conftest import make_listing

PATH = "/amazonsell/manage-products"
PAGE = """<html><body><h1>Manage Products</h1><div id=n></div><script>
const q = new URLSearchParams(location.search);
const ask = body => fetch('/myinventory/gql', {method: 'POST', body: JSON.stringify(body)})
  .then(r => r.json()).then(d => { n.innerText = JSON.stringify(d).length; });
ask({query: '{ active }', variables: {}});
fetch('/revenuecalculator/getbatchfeesamount', {method: 'POST',
  body: JSON.stringify({feesAmountRequestList: [{mSku: 'A', clientId: 'NGS'}]})});
ask({query: '{ listingsV2 }', variables: {pagination: {from: q.get('pageIndex') * 20, size: 20}, sortRequest: {}}});
</script></body></html>"""
SIGN_IN = "<html><form name=signIn><input id=ap_email name=email></form></html>"
PICKER = """<html><h1>Select an account</h1><div onclick="go.disabled=false">United States</div>
<div>Canada</div><button id=go disabled onclick="location='/picked'">Select account</button></html>"""

_LABEL = "<span class=full-page-account-switcher-account-label>"
GROUPS = """<html><h1>Select an account</h1><div id=r></div><button id=go disabled
onclick="location='/picked?' + chosen">Select account</button><script>let chosen;
const box = (name, kids) => { const d = document.createElement('div');
  d.className = 'full-page-account-switcher-account';
  d.innerHTML = '<button>LABEL' + name + '</span></button>';
  d.firstChild.onclick = () => { if (!kids) { chosen = d.parentElement.id; go.disabled = false; return; }
    if (d.children[1]) return d.children[1].remove();
    const k = document.createElement('div'); k.id = name; d.append(k);
    kids.forEach(n => k.append(box(n))); };
  return d; };
r.append(box('Econour', ['Canada', 'United States (pending registration)', 'United States']),
         box('Mr.cotton', ['United States']));</script></html>""".replace("LABEL", _LABEL)


class Fake:
    def __init__(self):
        self.skus = ["A", "P", "C"]
        self.children = {"P": ["P1", "P2", "P3"]}
        self.extra = 0  # how many more products Amazon claims to have
        self.fees_fail = False
        self.html = PAGE
        self.failures = {}  # position -> how many times it answers with an error
        self.loads = []

    def answer(self, route, request):
        parts = urlsplit(request.url)
        if parts.path == "/revenuecalculator/getbatchfeesamount":
            wanted = request.post_data_json["feesAmountRequestList"]
            if self.fees_fail and "itemPrice" in wanted[0]:
                return route.fulfill(status=400, body="{}")
            assert len(wanted) <= 20 and all(w["clientId"] == "NGS" for w in wanted)
            return route.fulfill(json={"feesAmountResponseMap": {
                w["mSku"]: {"totalFee": {"amount": 9.63}, "fbaFee": {"amount": 3.63}}
                for w in wanted if w["mSku"] != "C"}})
        if parts.path == "/myinventory/gql":
            asked = request.post_data_json
            if "listingsV2" not in asked["query"]:
                return route.fulfill(json={"data": {"active": {"count": 1}}})
            variables = asked["variables"]
            start, size = (variables["pagination"][k] for k in ("from", "size"))
            if "parentRecords" in variables:
                assert "sortRequest" not in variables
                parent = base64.b64decode(variables["parentRecords"][0]).decode()
                skus = self.children[parent]
                self.loads.append((parent, start))
                return route.fulfill(json={"data": {"listingsV2": {
                    "listings": [make_listing(s) for s in skus[start:start + size]],
                    "count": len(skus) + self.extra}}})
            if size == 20:  # the page's own first request
                return route.fulfill(json=self._list(self.skus[start:start + size]))
            self.loads.append(start)
            if self.failures.get(start, 0):
                self.failures[start] -= 1
                return route.fulfill(status=500, body="{}")
            return route.fulfill(json=self._list(self.skus[start:start + size]))
        if parts.path == "/picked":
            self.picked = parts.query
            self.html = PAGE
        body = self.html if parts.path == PATH else "<html>ok</html>"
        if body.startswith("/"):
            body = f"<script>location.replace('{body}')</script>"
        return route.fulfill(body=body, content_type="text/html")


    def _list(self, skus):
        listings = [make_listing(s) for s in skus]
        for listing in listings:
            sku = listing["coreListingFields"]["sku"]
            listing["listingData"]["numberOfChildren"] = len(self.children.get(sku, []))
        return {"data": {"listingsV2": {"listings": listings, "count": len(self.skus)}}}


@pytest.fixture
def amazon(monkeypatch):
    fake, start = Fake(), BrowserSession.start
    monkeypatch.setattr(BrowserSession, "start",
                        lambda self: (start(self), self.context.route("**/*", fake.answer)))
    return fake


@pytest.fixture(autouse=True)
def two_products_at_a_time(monkeypatch):
    monkeypatch.setattr("app.main.PAGE_SIZE", 2)
    monkeypatch.setattr("app.main.RETRY_PAUSE_MS", 10)


def read_csv(lines):
    with open(dict(lines)["File"], encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def test_every_product_and_variation_is_read(amazon, settings):
    rows = read_csv(commands.dry_run(settings))
    assert [(r["sku"], r["parent_sku"]) for r in rows] == [
        ("A", ""), ("P", ""), ("C", ""), ("P1", "P"), ("P2", "P"), ("P3", "P")]
    assert rows[0]["title"] == "Fan \u2013 A" and rows[0]["price"] == "9.50"
    assert amazon.loads == [0, 2, ("P", 0), ("P", 2)]
    assert [r["estimated_total_fees"] for r in rows] == ["9.63", "9.63", "", "9.63", "9.63", "9.63"]
    assert rows[0]["estimated_fba_fees"] == "3.63"


def test_products_are_kept_when_fees_fail(amazon, settings):
    amazon.fees_fail = True
    lines = commands.dry_run(settings)
    assert len(read_csv(lines)) == 6 and dict(lines)["Fees"].startswith("0 products")


def test_a_failed_request_is_retried(amazon, settings):
    amazon.failures = {2: 2}
    assert len(read_csv(commands.dry_run(settings))) == 6


def test_a_request_that_keeps_failing_writes_no_file(amazon, settings):
    amazon.failures = {2: 9}
    with pytest.raises(NavigationError, match="status 500"):
        commands.dry_run(settings)
    assert not list(settings.output_dir.iterdir())


def test_a_missing_variation_writes_no_file(amazon, settings):
    amazon.extra = 1
    with pytest.raises(IncompleteDataError, match="4 variations of P but only 3"):
        commands.dry_run(settings)
    assert not list(settings.output_dir.iterdir())


def test_quick_test_through_the_command_line(amazon, settings):
    assert run.main(["--dry-run", "--max-pages", "1"]) == 0
    log = (settings.log_dir / "manage_products.log").read_text(encoding="utf-8")
    assert "Products : 5, of which 3 are variations" in log and "Only the first 1 page" in log


def test_a_full_run_saves_todays_rows(amazon, settings, tmp_path, monkeypatch):
    for key in ("DB_HOST", "DB_NAME", "DB_USER", "DB_PASSWORD"):
        monkeypatch.setenv(key, "x")
    engine = create_engine(f"sqlite:///{tmp_path / 'test.db'}")
    monkeypatch.setattr(ProductRepository, "connect", lambda config: ProductRepository(engine))
    assert run.main([]) == 0
    with engine.connect() as connection:
        assert connection.execute(text("SELECT COUNT(*) FROM manage_products")).scalar() == 6
    engine.dispose()
    assert "Database : Saved 6 rows for" in (settings.log_dir / "manage_products.log").read_text(encoding="utf-8")


def test_no_products_is_a_failure_with_a_picture(amazon, settings):
    amazon.skus = []
    with pytest.raises(ProductDataError):
        commands.dry_run(settings)
    assert list(settings.screenshot_dir.glob("*no-products.png"))


def test_inspect_saves_two_pages_without_secrets(amazon, settings):
    amazon.skus = [f"S{n}" for n in range(21)]
    folder = commands.inspect_page(settings)
    for page, sku in (("page-1", "S0"), ("page-2", "S20")):
        found = "".join(p.read_text(encoding="utf-8") for p in (folder / page).glob("response-*.json"))
        assert f'"sku": "{sku}"' in found and "sekret" not in found
        assert (folder / page / "page.png").stat().st_size


def test_a_lapsed_session_needs_a_person(amazon, settings):
    amazon.html = SIGN_IN
    with pytest.raises(AuthenticationError):
        commands.check_session(settings)


def test_the_account_picker_is_answered(amazon, settings):
    amazon.html = PICKER
    assert "OK" in commands.check_session(settings)


@pytest.mark.parametrize("account", ["Econour", "Mr.cotton"])
def test_the_named_account_is_picked(amazon, monkeypatch, account):
    monkeypatch.setenv("ACCOUNT_NAME", account)
    settings = load_settings()
    settings.ensure_directories()
    amazon.html = GROUPS
    assert "OK" in commands.check_session(settings)
    assert amazon.picked == account


def test_an_unknown_account_is_never_replaced(amazon, monkeypatch):
    monkeypatch.setenv("ACCOUNT_NAME", "Other")
    settings = load_settings()
    settings.ensure_directories()
    amazon.html = GROUPS
    with pytest.raises(AccountChoiceError, match="Other > United States"):
        commands.check_session(settings)
    assert not hasattr(amazon, "picked")


def test_another_page_is_an_error(amazon, settings):
    amazon.html = "/home"
    with pytest.raises(NavigationError, match="Manage Products"):
        commands.check_session(settings)


def test_login_records_the_time(amazon, settings, monkeypatch):
    monkeypatch.setattr("builtins.input", lambda *_: "")
    commands.login(settings, headed=False)
    assert "0h 00m" in commands.check_session(settings)
