"""Turns one listing from Amazon's data into one table row."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from .exceptions import ProductDataError

#: Column -> where the value is in a listing.  ``offers.0`` is the first offer.
COLUMNS: dict[str, str] = {
    "sku": "coreListingFields.sku",
    "asin": "coreListingFields.asin",
    "fnsku": "coreListingFields.fnSku",
    "title": "listingData.title",
    "title_details": "listingData.titleDifferentiation",
    "product_type": "listingData.productType",
    "status": "status.status",
    "status_text": "status.statusText",
    "next_step": "status.inlineActionText",
    "listing_quality": "cdqScore.grade",
    "fulfillment_channel": "coreListingFields.fulfillmentChannel",
    "condition": "offers.0.condition.condition",
    "sub_condition": "offers.0.condition.subCondition",
    "currency": "offers.0.price.price.currencyUnit",
    "price": "offers.0.price.price.amount",
    "sale_price": "offers.0.salePrice.price.amount",
    "business_price": "offers.0.businessPrice.price.amount",
    "min_price": "offers.0.minAllowedPrice.price.amount",
    "max_price": "offers.0.maxAllowedPrice.price.amount",
    "featured_offer_price": "pricing.competitionState.buyBoxPrice.price.amount",
    "featured_offer_shipping": "pricing.competitionState.buyBoxPrice.shipping.amount",
    "lowest_price": "pricing.competitionState.lowestPrice.price.amount",
    "lowest_price_shipping": "pricing.competitionState.lowestPrice.shipping.amount",
    "competitive_price": "pricing.competitivePricingSummary.competitiveBenchmarkPrice.price.amount",
    "sales_rank": "pricing.competitionState.salesRank.rank",
    "sales_rank_category": "pricing.competitionState.salesRank.productCategory",
    "available_quantity": "availability.quantity",
    "on_hand_quantity": "availability.onHandQuantity",
    "inbound_quantity": "availability.inbound",
    "unfulfillable_quantity": "availability.unfulfillable",
    "reserved_fc_transfer": "availability.reserved.fcTransfer",
    "reserved_customer_order": "availability.reserved.customerOrder",
    "reserved_fc_processing": "availability.reserved.fcProcessing",
    "sales_last_30_days": "listingData.last30DayGms",
    "units_sold_last_30_days": "listingData.last30DayUnitsSold",
    "page_views_last_30_days": "listingData.last30DayGv",
    "is_parent": "isParentListing",
    "number_of_children": "listingData.numberOfChildren",
    "parent_sku": "listingData.parentSku",
    "parent_asin": "listingData.parentAsin",
    "shipping_template": "shippingTemplate.TemplateName",
    "date_created": "listingData.dateCreated",
    "last_updated": "listingData.lastUpdated",
    "image_url": "imageUrl",
    "product_url": "detailPageUrl",
}
#: Filled in after the listings are read, from Amazon's fee estimate.
FEE_COLUMNS: dict[str, str] = {
    "estimated_total_fees": "totalFee.amount",
    "estimated_fba_fees": "fbaFee.amount",
}
#: Amazon's own grouping, Active or Inactive.  The total at the top of the page
#: counts these two; bundles, missing offers and incomplete listings have none.
GROUP_COLUMN = "listing_group"
GROUPS = ("Active", "Inactive")
ALL_COLUMNS: tuple[str, ...] = (*COLUMNS, *FEE_COLUMNS, GROUP_COLUMN)
_MONEY = ("price", "sale_price", "business_price", "min_price", "max_price",
          "featured_offer_price", "featured_offer_shipping", "lowest_price",
          "lowest_price_shipping", "competitive_price", "sales_last_30_days")
_WHOLE = ("sales_rank", "available_quantity", "on_hand_quantity", "inbound_quantity",
          "unfulfillable_quantity", "reserved_fc_transfer", "reserved_customer_order",
          "reserved_fc_processing", "units_sold_last_30_days", "page_views_last_30_days",
          "number_of_children")
_DATES = ("date_created", "last_updated")
#: Amazon's own spelling, for example 12/26/2026 00:18:31.
_AMAZON_DATE = "%m/%d/%Y %H:%M:%S"


def to_row(listing: dict[str, Any]) -> dict[str, Any]:
    """One row.  Absent values are None; only a missing SKU or status is an error."""
    row = {column: _get(listing, path) for column, path in COLUMNS.items()}
    row = {column: None if value == "" else value for column, value in row.items()}
    for column in ("sku", "status"):
        if row[column] is None:
            raise ProductDataError(f"A product has no {column} ({COLUMNS[column]}).")
    for column in _DATES:
        row[column] = _date(column, row[column])
    for column in _MONEY:
        row[column] = _number(column, row[column])
    for column in _WHOLE:
        number = _number(column, row[column])
        row[column] = None if number is None else int(number)
    row.update(dict.fromkeys((*FEE_COLUMNS, GROUP_COLUMN)))
    return row


def add_fees(row: dict[str, Any], fees: Any) -> None:
    for column, path in FEE_COLUMNS.items():
        row[column] = _number(column, _get(fees, path))


def _get(value: Any, path: str) -> Any:
    for key in path.split("."):
        if isinstance(value, dict):
            value = value.get(key)
        elif isinstance(value, list) and key.isdigit() and int(key) < len(value):
            value = value[int(key)]
        else:
            return None
    return value


def _date(column: str, value: Any) -> datetime | None:
    if value is None:
        return None
    try:
        return datetime.strptime(value, _AMAZON_DATE)
    except (TypeError, ValueError) as exc:
        raise ProductDataError(f"{column} is not a date as expected: {value!r}") from exc


def _number(column: str, value: Any) -> Decimal | None:
    if value is None:
        return None
    try:
        return Decimal(str(value).replace(",", ""))  # "28,895"
    except InvalidOperation as exc:
        raise ProductDataError(f"{column} is not a number as expected: {value!r}") from exc
