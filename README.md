# Manage product cron

Every day, this app copies every product on Seller Central's **Manage Products**
page, variations included, into the MySQL table `manage_products` for Power BI.
It only reads: it never changes a listing.

## Set up

```bash
uv sync
uv run playwright install chromium     # Linux server: add --with-deps
cp .env.example .env                   # then fill in ACCOUNT_NAME and the DB_ lines
uv run python run.py --login           # sign in once; the session is saved
uv run python run.py --dry-run --max-pages 1
```

Schedule: see `deploy/manage_products.cron` (9 AM India time).

## Commands

| Command | What it does |
|---|---|
| `uv run python run.py` | Reads all products and **saves** them as today's rows |
| `uv run python run.py --dry-run` | Reads all products into `data/output/<time>_products.csv`; saves nothing |
| `uv run python run.py --dry-run --max-pages 1` | Quick test: the first 100 products of the list |
| `uv run python run.py --login` | Signs in to Amazon again |
| `uv run python run.py --check-session` | Checks that the sign-in still works |
| `uv run python run.py --inspect-page` | Records the page in `data/inspect/` for a developer |

Add `--headed` to watch the browser.

## The table

One row per product per day. Running twice on one day replaces that day's rows;
other days are never touched. Nothing is deleted automatically.

| Column | Meaning |
|---|---|
| `snapshot_date` | The day (India time) the row describes |
| `account`, `marketplace` | From `.env`, for example Econour, United States |
| `is_parent`, `number_of_children` | A parent only groups variations; it is not sold itself |
| `parent_sku`, `parent_asin` | Filled in for variations |
| `sales_last_30_days`, `units_sold_last_30_days`, `page_views_last_30_days` | Amazon's 30-day figures. They overlap from day to day, so do not add days up |
| `listing_group` | `Active` or `Inactive`, as Amazon counts them. Together they are the total at the top of the page. A few can be missing when statuses change while the app reads. Empty for bundles, missing offers and incomplete listings |
| `estimated_total_fees`, `estimated_fba_fees` | Amazon's estimate per unit at the listed price. Blank when Amazon gives none |
| `date_created`, `last_updated` | As Amazon sends them; Amazon does not say the timezone |
| `captured_at` | When the app read the row (UTC) |

The latest products that can be sold:

```sql
SELECT * FROM manage_products
WHERE snapshot_date = (SELECT MAX(snapshot_date) FROM manage_products) AND is_parent = 0;
```

The same products as the total at the top of Amazon's page:

```sql
SELECT * FROM manage_products
WHERE snapshot_date = (SELECT MAX(snapshot_date) FROM manage_products)
  AND listing_group IS NOT NULL;
```

## How it works

- `app/products_page.py` opens the page with the saved sign-in.
- `app/feed.py` repeats the page's own list request (`/myinventory/gql`,
  `listingsV2`), 100 products at a time, then asks for each parent's variations.
  A failed request for variations is tried up to 5 times, for fewer products each time.
- `app/processor.py` holds the columns and where each comes from.
- `app/database.py` saves everything in one transaction.
- The list and every parent are checked against Amazon's own totals. If anything
  is missing, the run fails and nothing is saved.
- Only `listing_group` and the fees may be blank. If Amazon does not send them,
  or ends the sign-in after every product was read, the products are still saved
  and the log says so. Such a run never replaces rows saved earlier that day
  that have more `listing_group` values.

## When something goes wrong

The last lines of the log (`logs/manage_products.log`) say what to do.

| Exit code | Meaning |
|---|---|
| 0 | Success |
| 1 | Unexpected error |
| 2 | A setting is wrong |
| 3 | A person must sign in, or choose the account |
| 4 | The page was not as expected |
| 6 | The products are not in the expected format, or there are none |
| 7 | Fewer products were read than Amazon says there are |
| 9 | Database problem |
| 11 | Another run was still going |

If the login has several accounts, set `ACCOUNT_NAME` in `.env` to the one to
read, exactly as Amazon's "Select an account" list shows it. The app never guesses.

> **Private:** `data/session/` holds the Amazon sign-in and `.env` may hold the
> password. Never share them. Git ignores both.

Tests: `uv run pytest -n 4`. They never contact Amazon or MySQL.
