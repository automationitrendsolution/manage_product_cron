from __future__ import annotations

from urllib.parse import parse_qs, urlsplit

import pytest

import run
from app.config import load_settings
from app.exceptions import ConfigurationError
from app.products_page import page_url


def test_page_url_changes_only_the_page(settings):
    before, after = (parse_qs(urlsplit(u).query, keep_blank_values=True)
                     for u in (settings.products_url, page_url(settings.products_url, 7)))
    assert after.pop("pageIndex") == ["7"] and before.pop("pageIndex") == ["0"]
    assert after == before and after["view"] == ["all"] and after["store"] == [""]


@pytest.mark.parametrize("url", [
    "http://sellercentral.amazon.com/x",
    "https://sellercentral.example.com/x",
    "https://evil.com/sellercentral.amazon.com",
])
def test_only_seller_central_is_accepted(monkeypatch, url):
    monkeypatch.setenv("PRODUCTS_URL", url)
    with pytest.raises(ConfigurationError):
        load_settings()


def test_password_is_not_in_repr(monkeypatch):
    monkeypatch.setenv("AMAZON_EMAIL", "a@example.com")
    with pytest.raises(ConfigurationError):
        load_settings()  # e-mail without password
    monkeypatch.setenv("AMAZON_PASSWORD", "hunter2")
    assert "hunter2" not in repr(load_settings())


@pytest.mark.parametrize("args", [["--login", "--inspect-page"], ["--dry-run", "--max-pages", "0"],
                                  ["--max-pages", "1"]])
def test_bad_arguments_are_refused(args):
    with pytest.raises(SystemExit):
        run.main(args)
