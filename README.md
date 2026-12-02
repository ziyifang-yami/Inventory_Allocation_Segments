# LA Inventory Segment Dashboard

A lightweight LA (LAFC, `warehouse_number = '001'`) version of the NJ inventory
allocation dashboard. Scope: **SKU segment distribution and SKU counts**.

Copied / adapted from `NJ_Inventory_Allocation`, pointed at the LA warehouse.

## Segments

| Segment | Condition |
|---------|-----------|
| **TBD** | `inv_days_30 < 30` or no Athena record (applied last — overrides) |
| **TOP** | `active_order_days ≥ aod_top` AND `order_lines_30d ≥ ol_top` |
| **TAIL** | `order_lines_30d < ol_tail` |
| **MIDDLE** | Everything else |

Defaults (`config.py`): `aod_top = 21`, `ol_top = 30`, `ol_tail = 8`. All three
are adjustable from the sidebar at runtime.

> LA has no separate SFC zone (all locations are `zone_id = 0`), so FC/SFC
> allocation logic does not apply here. The dashboard reports one warehouse.

## Tabs

1. **Overview** — 4 segment cards (SKU count / % SKUs / order lines / sales units / FC qty) + SKU count & share charts.
2. **Segment Detail** — per-segment breakdown table and distribution chart.

## Data sources

- **Inventory (MySQL):** `wh_storage_location_item` + `wh_inventory_transaction`, `warehouse_number = '001'`, `location_type IN (3,4)`.
- **Sales / segment metrics (Athena):** same query as NJ, pointed at `'001'`.
  Cached to `results/la_athena_cache.csv` for 12 hours.

## Run

```bash
# 1. install deps (shared with NJ project)
pip install -r requirements.txt

# 2. make sure .env has MySQL creds (copied from NJ) and AWS SSO is logged in
aws sso login --profile <your-profile>

# 3. (optional) pre-build the Athena cache (~1-2 min, avoids a slow first page load)
python refresh_cache.py

# 4. start the dashboard
streamlit run app.py --server.port 8509
```

If Athena fails with an expired-token error, the app shows a message telling you
to run `aws sso login`. A `results/la_segment_sku_detail_*.csv` file can be used
as an offline fallback.
