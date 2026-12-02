"""
LA_Inventory_Allocation/data/loader.py

Data loading layer for the **LA (warehouse 001)** segment dashboard.

Adapted from NJ_Inventory_Allocation/data/loader.py:
  - All queries filter warehouse_number = '001' (LAFC) instead of '002' (NJFC)
  - LA is a single-warehouse site (no SFC zone), so:
        fc_qty = total sellable stock at LA
        sfc_qty = 0
  - Sales / segment metrics come from the same Athena query as NJ,
    just pointed at warehouse '001'. Results cached to results/la_athena_cache.csv
"""

from __future__ import annotations

import glob
import os
import re
import time
from datetime import datetime
from pathlib import Path

import pandas as pd
import streamlit as st


# ── Site constant ─────────────────────────────────────────────────────────────
WAREHOUSE = "001"          # LAFC
WAREHOUSE_LABEL = "LA"


# ── Environment helper ────────────────────────────────────────────────────────

def _load_env() -> None:
    from dotenv import load_dotenv

    for parts in [(".",), ("..",), ("..", "..")]:
        env = Path(*parts) / ".env"
        if env.exists():
            load_dotenv(dotenv_path=env)
            return
    load_dotenv()


# ── Shared MySQL connection helper ────────────────────────────────────────────

def _connect():
    import pymysql

    _load_env()
    return pymysql.connect(
        host=os.getenv("MYSQL_HOST"),
        user=os.getenv("MYSQL_USER"),
        password=os.getenv("MYSQL_PASS"),
        port=int(os.getenv("MYSQL_PORT", "3306")),
        charset="utf8mb4",
        connect_timeout=8,
        read_timeout=90,
        write_timeout=30,
    )


# ── Inventory: current LA stock per SKU ───────────────────────────────────────

@st.cache_data(ttl=1800, show_spinner=False)
def load_inventory():
    """
    Real-time LA sellable inventory quantities from MySQL.

    LA has a single warehouse (no SFC split), so everything is counted as FC.
    Also returns a Stock vs Bin split and volume (qty x unit volume), matching
    the Metrics "Capacity Monitor" volume convention.

    Returns (DataFrame, None) with columns:
        item_number, fc_qty, sfc_qty (=0), qty_stock, qty_bin,
        vol, vol_stock, vol_bin
    or (None, error_str) on failure.
    """
    try:
        conn = _connect()
        with conn.cursor() as cur:
            cur.execute(f"""
                SELECT
                    wsli.item_number,
                    SUM(wit.quantity) AS fc_qty,
                    SUM(CASE WHEN wsl.location_type = 3
                             THEN wit.quantity ELSE 0 END) AS qty_stock,
                    SUM(CASE WHEN wsl.location_type = 4
                             THEN wit.quantity ELSE 0 END) AS qty_bin,
                    SUM(wit.quantity * IFNULL(wwg.volume, 0)) AS vol,
                    SUM(CASE WHEN wsl.location_type = 3
                             THEN wit.quantity * IFNULL(wwg.volume, 0)
                             ELSE 0 END) AS vol_stock,
                    SUM(CASE WHEN wsl.location_type = 4
                             THEN wit.quantity * IFNULL(wwg.volume, 0)
                             ELSE 0 END) AS vol_bin
                FROM yamibuy_wh.wh_storage_location_item wsli
                JOIN yamibuy_wh.wh_inventory_transaction wit
                    ON  wit.item_number      = wsli.item_number
                    AND wit.warehouse_number = wsli.warehouse_number
                    AND wit.location_no      = wsli.location_no
                JOIN yamibuy_wh.wh_storage_location wsl
                    ON  wsl.location_no      = wsli.location_no
                    AND wsl.warehouse_number = wsli.warehouse_number
                LEFT JOIN yamibuy_im.im_item ii
                    ON  ii.item_number = wsli.item_number
                LEFT JOIN yamibuy_master.xysc_wearhouse_goods wwg
                    ON  wwg.goods_id = ii.goods_id
                WHERE wsli.warehouse_number = '{WAREHOUSE}'
                  AND wit.quantity IS NOT NULL
                  AND wit.quantity != 0
                  AND wsl.location_type IN (3, 4)
                  AND wsl.size_id NOT IN (13, 33)
                  AND IFNULL(ii.business_type, 0) != 8
                  AND (wsli.item_number LIKE '1%' OR wsli.item_number LIKE '5%')
                GROUP BY wsli.item_number
                HAVING SUM(wit.quantity) > 0
            """)
            cols = [d[0] for d in cur.description]
            rows = cur.fetchall()
        conn.close()

        df = pd.DataFrame(rows, columns=cols)
        df["item_number"] = df["item_number"].astype(str)
        for c in ["fc_qty", "qty_stock", "qty_bin", "vol", "vol_stock", "vol_bin"]:
            df[c] = pd.to_numeric(df[c], errors="coerce").fillna(0)
        df["sfc_qty"] = 0  # LA has no separate SFC zone
        return df, None

    except Exception as exc:
        return None, str(exc)


# ── Capacity: LA warehouse volume capacity (Stock / Bin) ─────────────────────

@st.cache_data(ttl=1800, show_spinner=False)
def load_capacity():
    """
    LA warehouse volume capacity, following the Metrics "Capacity Monitor" logic:

        allowable_volume = location_size.volume * location_size.fill_rate
        used_volume      = SUM(goods.volume * on-hand qty) per location
        utilization      = used_volume / allowable_volume

    Grouped by location type (Stock = 3, Bin = 4).
    Filters: location_type IN (3,4), size_id NOT IN (13,33),
             business_flag != 1 (match Metrics).

    Returns (DataFrame, None) with columns:
        loc_type, total_locs, allowable_cap, used_volume, occupied_locs
    """
    try:
        conn = _connect()
        with conn.cursor() as cur:
            cur.execute(f"""
                SELECT
                    CASE WHEN wsl.location_type = 4 THEN 'Bin'
                         WHEN wsl.location_type = 3 THEN 'Stock' END AS loc_type,
                    COUNT(DISTINCT wsl.location_no)                AS total_locs,
                    IFNULL(SUM(wls.volume * wls.fill_rate), 0)     AS allowable_cap,
                    IFNULL(SUM(inv.sku_vol), 0)                    AS used_volume,
                    COUNT(DISTINCT CASE WHEN inv.sku_vol > 0
                                        THEN wsl.location_no END)  AS occupied_locs
                FROM yamibuy_wh.wh_storage_location wsl
                LEFT JOIN yamibuy_wh.wh_location_size wls
                    ON wls.size_id = wsl.size_id
                LEFT JOIN (
                    SELECT wit.warehouse_number,
                           wit.location_no,
                           SUM(wwg.volume * wit.quantity) AS sku_vol
                    FROM yamibuy_wh.wh_inventory_transaction wit
                    JOIN yamibuy_im.im_item ii
                        ON ii.item_number = wit.item_number
                    JOIN yamibuy_master.xysc_wearhouse_goods wwg
                        ON wwg.goods_id = ii.goods_id
                    WHERE wit.warehouse_number = '{WAREHOUSE}'
                      AND wit.quantity > 0
                    GROUP BY wit.warehouse_number, wit.location_no
                ) inv
                    ON  inv.warehouse_number = wsl.warehouse_number
                    AND inv.location_no      = wsl.location_no
                WHERE wsl.warehouse_number = '{WAREHOUSE}'
                  AND wsl.location_type IN (3, 4)
                  AND wsl.size_id NOT IN (13, 33)
                  AND IFNULL(wsl.business_flag, 0) != 1
                GROUP BY loc_type
                ORDER BY loc_type
            """)
            cols = [d[0] for d in cur.description]
            rows = cur.fetchall()
        conn.close()

        df = pd.DataFrame(rows, columns=cols)
        for c in ["allowable_cap", "used_volume"]:
            df[c] = pd.to_numeric(df[c], errors="coerce").fillna(0)
        df["occupied_locs"] = pd.to_numeric(df["occupied_locs"], errors="coerce").fillna(0).astype(int)
        df["total_locs"]    = pd.to_numeric(df["total_locs"], errors="coerce").fillna(0).astype(int)
        df["free_volume"]   = df["allowable_cap"] - df["used_volume"]
        df["util_pct"]      = df.apply(
            lambda r: (r["used_volume"] / r["allowable_cap"] * 100)
            if r["allowable_cap"] > 0 else 0.0, axis=1,
        )
        return df, None

    except Exception as exc:
        return None, str(exc)


# ── Sales / segment metrics: Athena, 12h disk cache ──────────────────────────

@st.cache_data(ttl=43200, show_spinner=False)
def load():
    """
    LA segment metrics from Athena, cached on disk for 12h.

    Same query shape as NJ (see docs/hotfix-2026-10-28-data-source-switch.md),
    pointed at warehouse '001'.

    Returns (DataFrame, timestamp_str).
    """
    import boto3
    import configparser
    from zoneinfo import ZoneInfo

    _load_env()

    CACHE_FILE    = Path("results/la_athena_cache.csv")
    CACHE_TS_FILE = Path("results/la_athena_cache_ts.txt")
    CACHE_MAX_AGE_H = 12

    # ── Disk cache check ─────────────────────────────────────
    if CACHE_FILE.exists() and CACHE_TS_FILE.exists():
        try:
            cached_ts = datetime.fromisoformat(CACHE_TS_FILE.read_text().strip())
            now_aware = datetime.now(ZoneInfo("America/Los_Angeles"))
            if cached_ts.tzinfo is None:
                cached_ts = cached_ts.replace(tzinfo=ZoneInfo("America/Los_Angeles"))
            age_h = (now_aware - cached_ts).total_seconds() / 3600
            if age_h < CACHE_MAX_AGE_H:
                df = pd.read_csv(CACHE_FILE)
                ts = cached_ts.astimezone(ZoneInfo("America/Los_Angeles")).strftime(
                    "updated %Y-%m-%d %H:%M PT"
                )
                return df, ts
        except Exception:
            pass

    # ── Athena query ─────────────────────────────────────────
    try:
        aws_profile = os.getenv("AWS_PROFILE")
        if not aws_profile:
            cfg = configparser.ConfigParser()
            cfg.read(os.path.expanduser("~/.aws/config"))
            sections = cfg.sections()
            if any(s in ("profile athena-prod", "athena-prod") for s in sections):
                aws_profile = "athena-prod"
            elif any(s in ("profile prod", "prod") for s in sections):
                aws_profile = "prod"
            elif any("prod-ziyi.fang" in s for s in sections):
                aws_profile = next(s.replace("profile ", "") for s in sections if "prod-ziyi.fang" in s)
            else:
                aws_profile = "default"

        # Always prefer profile-based (SSO) auth — static keys in .env can be
        # stale and would otherwise shadow the refreshed SSO session.
        if os.getenv("AWS_ACCESS_KEY_ID"):
            os.environ.pop("AWS_ACCESS_KEY_ID", None)
            os.environ.pop("AWS_SECRET_ACCESS_KEY", None)

        session  = boto3.Session(profile_name=aws_profile)
        athenac  = session.client("athena", region_name="us-west-2")
        workgroup = os.getenv("ATHENA_WORK_GROUP", "aiagent")
        s3_out    = (
            os.getenv("ATHENA_S3_STAGING", "s3://yami-athena-query-result/")
            + "aiagent/la-allocation/"
        )

        # inv_days CTE — primary uses the WH daily snapshot (sellable locations
        # only). If that table has no LA rows, fall back to the front-end
        # inventory_record snapshot, which definitely covers warehouse '001'.
        INV_CTE_PRIMARY = f"""
        WITH inv_days AS (
            SELECT item_number, day_id AS inv_date,
                   ROW_NUMBER() OVER (PARTITION BY item_number ORDER BY day_id DESC) AS rn
            FROM (
                SELECT DISTINCT t.item_number, t.day_id
                FROM yamibuy_wh.wh_inventory_transaction_by_day t
                JOIN yamibuy_wh.wh_storage_location wsl
                    ON  wsl.location_no      = t.location_no
                    AND wsl.warehouse_number = t.warehouse_number
                WHERE t.warehouse_number = '{WAREHOUSE}'
                  AND t.quantity > 0
                  AND wsl.location_type IN (3, 4)
                  AND (t.item_number LIKE '1%' OR t.item_number LIKE '5%')
            ) t
        ),
        """

        INV_CTE_FALLBACK = f"""
        WITH inv_days AS (
            SELECT item_number, inv_date,
                   ROW_NUMBER() OVER (PARTITION BY item_number ORDER BY inv_date DESC) AS rn
            FROM (
                SELECT DISTINCT item_number,
                       CAST(DATE(FROM_UNIXTIME(record_dtm)) AS VARCHAR) AS inv_date
                FROM yamibuy_inventory.inventory_record
                WHERE warehouse_number = '{WAREHOUSE}'
                  AND available_qty > 0
                  AND IFNULL(virtual_qty, 0) = 0
                  AND (item_number LIKE '1%' OR item_number LIKE '5%')
            ) t
        ),
        """

        SALES_TAIL = f"""
        inv_30 AS (SELECT item_number, inv_date FROM inv_days WHERE rn <= 30),
        sales AS (
            SELECT ii.item_number, oi.order_id,
                   CAST(DATE(DATE_FORMAT(FROM_UNIXTIME(oi.add_time), '%Y-%m-%d')) AS VARCHAR) AS sale_date,
                   og.goods_number AS daily_sales
            FROM yamibuy_wh.wh_order_info oi
            JOIN yamibuy_wh.wh_order_goods og ON og.order_id = oi.order_id
            JOIN yamibuy_im.im_item ii ON og.goods_id = ii.goods_id
            WHERE oi.warehouse_number = '{WAREHOUSE}'
              AND oi.order_status IN (1, 5)
              AND (ii.item_number LIKE '1%' OR ii.item_number LIKE '5%')
        ),
        sales_agg AS (
            SELECT item_number, sale_date,
                   COUNT(DISTINCT order_id) AS daily_orders,
                   SUM(daily_sales)         AS daily_sales
            FROM sales
            GROUP BY item_number, sale_date
        )
        SELECT
            i.item_number,
            COUNT(DISTINCT i.inv_date)                              AS inv_days_30,
            COUNT(DISTINCT s.sale_date)                             AS active_order_days,
            COALESCE(CAST(SUM(s.daily_orders) AS DOUBLE), 0)        AS order_lines_30d,
            COALESCE(CAST(SUM(s.daily_orders) AS DOUBLE) / 30.0, 0) AS avg_daily_orders,
            COALESCE(SUM(s.daily_sales), 0)                         AS sales_units_30d
        FROM inv_30 i
        LEFT JOIN sales_agg s
            ON s.item_number = i.item_number AND s.sale_date = i.inv_date
        GROUP BY i.item_number
        """

        def _run(sql: str) -> pd.DataFrame:
            resp = athenac.start_query_execution(
                QueryString=sql,
                QueryExecutionContext={"Database": "yamibuy_wh"},
                WorkGroup=workgroup,
                ResultConfiguration={"OutputLocation": s3_out},
                ResultReuseConfiguration={"ResultReuseByAgeConfiguration": {"Enabled": False}},
            )
            qid = resp["QueryExecutionId"]
            for _ in range(300):  # poll up to ~10 minutes
                state = (
                    athenac
                    .get_query_execution(QueryExecutionId=qid)
                    ["QueryExecution"]["Status"]["State"]
                )
                if state == "SUCCEEDED":
                    break
                if state in ("FAILED", "CANCELLED"):
                    reason = (
                        athenac
                        .get_query_execution(QueryExecutionId=qid)
                        ["QueryExecution"]["Status"]
                        .get("StateChangeReason", "no reason")
                    )
                    raise RuntimeError(f"Athena {state}: {reason}")
                time.sleep(2)
            else:
                raise TimeoutError("Athena query timed out")

            rows_all: list = []
            for page in athenac.get_paginator("get_query_results").paginate(QueryExecutionId=qid):
                rows_all.extend(page["ResultSet"]["Rows"])
            cols = [c["VarCharValue"] for c in rows_all[0]["Data"]]
            data = [[c.get("VarCharValue", "") for c in r["Data"]] for r in rows_all[1:]]
            return pd.DataFrame(data, columns=cols)

        df_sales = _run(INV_CTE_PRIMARY + SALES_TAIL)
        if df_sales.empty:
            df_sales = _run(INV_CTE_FALLBACK + SALES_TAIL)

        for c in ["inv_days_30", "active_order_days", "order_lines_30d",
                  "avg_daily_orders", "sales_units_30d"]:
            df_sales[c] = pd.to_numeric(df_sales[c], errors="coerce").fillna(0)

        # Unit volume from MySQL
        conn = _connect()
        with conn.cursor() as cur:
            cur.execute("""
                SELECT i.item_number,
                       wwg.volume AS unit_volume_cbm
                FROM yamibuy_im.im_item i
                JOIN yamibuy_master.xysc_wearhouse_goods wwg
                    ON i.goods_id = wwg.goods_id
                WHERE (i.item_number LIKE '1%%' OR i.item_number LIKE '5%%')
                  AND wwg.volume > 0
            """)
            vol_rows = cur.fetchall()
        conn.close()

        df_vol = pd.DataFrame(vol_rows, columns=["item_number", "unit_volume_cbm"])
        df_vol["unit_volume_cbm"] = pd.to_numeric(
            df_vol["unit_volume_cbm"], errors="coerce"
        ).fillna(0)

        df = df_sales.merge(df_vol, on="item_number", how="left")
        df["unit_volume_cbm"] = df["unit_volume_cbm"].fillna(0)
        df["avg_daily_sales"] = df["sales_units_30d"] / 30
        df["daily_sales_cbm"] = df["avg_daily_sales"] * df["unit_volume_cbm"]

        from zoneinfo import ZoneInfo
        now_la = datetime.now(ZoneInfo("America/Los_Angeles"))
        ts = now_la.strftime("updated %Y-%m-%d %H:%M PT")

        try:
            CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
            df.to_csv(CACHE_FILE, index=False)
            CACHE_TS_FILE.write_text(now_la.isoformat())
        except Exception:
            pass

        return df, ts

    except Exception as exc:
        # CSV fallback
        files = sorted(glob.glob("results/la_segment_sku_detail_*.csv"))
        if not files:
            raise FileNotFoundError(
                f"Athena failed ({exc}) and no LA CSV fallback found in results/. "
                f"Run `aws sso login --profile <your-profile>` first."
            )
        latest = files[-1]
        df = pd.read_csv(latest)
        m = re.search(r"(\d{8})_(\d{4})", latest)
        ts = (
            f"{m.group(1)[:4]}-{m.group(1)[4:6]}-{m.group(1)[6:8]} "
            f"{m.group(2)[:2]}:{m.group(2)[2:]} (CSV)"
        ) if m else "CSV"
        return df, ts
