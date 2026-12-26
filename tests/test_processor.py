from __future__ import annotations

from datetime import datetime
from decimal import Decimal

import pytest

from app.exceptions import ProductDataError
from app.processor import ALL_COLUMNS, to_row
from tests.conftest import make_listing


def test_values_land_in_the_right_columns():
    row = to_row(make_listing("A"))
    expected = {"sku": "A", "asin": "B0TEST", "status_text": "Active", "price": Decimal("9.50"),
                "currency": "USD", "business_price": None, "available_quantity": 7,
                "reserved_fc_transfer": 1, "sales_rank": 28895, "units_sold_last_30_days": 3,
                "date_created": datetime(2026, 12, 26, 0, 18, 31)}
    assert {k: row[k] for k in expected} == expected
    assert list(row) == list(ALL_COLUMNS)


def test_a_listing_without_an_offer_has_empty_prices():
    row = to_row(make_listing("A", offers=[], pricing=None, availability=None))
    assert (row["price"], row["lowest_price"], row["available_quantity"]) == (None, None, None)


@pytest.mark.parametrize("changes", [{"coreListingFields": {}}, {"status": None},
                                     {"listingData": {"dateCreated": "soon"}},
                                     {"availability": {"quantity": "many"}}])
def test_a_changed_format_stops_the_run(changes):
    with pytest.raises(ProductDataError):
        to_row(make_listing("A", **changes))
