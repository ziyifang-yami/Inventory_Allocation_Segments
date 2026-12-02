"""
LA_Inventory_Allocation/app.py — LA (warehouse 001) segment dashboard

Focus: SKU segment distribution (TOP / MIDDLE / TAIL / TBD) and SKU counts.

Tabs:
  1. Overview        — segment cards + SKU count / share charts
  2. Segment Detail  — per-segment breakdown table + charts

Run: streamlit run app.py --server.port 8509  (from LA_Inventory_Allocation/)
"""

from __future__ import annotations

import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_PARENT = os.path.dirname(_HERE)
for _p in [_HERE, _PARENT]:
    if _p not in sys.path:
        sys.path.insert(0, _p)

import numpy as np
import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from data.loader import load_inventory, load_capacity, load, WAREHOUSE_LABEL
from config import P


# ── Page config ───────────────────────────────────────────────────────────────
st.set_page_config(
    page_title=f"{WAREHOUSE_LABEL} Inventory Segments",
    layout="wide",
    initial_sidebar_state="expanded",
)

st.markdown("""
<style>
  html, body, [class*="css"] { font-family: 'Inter', sans-serif; }
  .block-container { padding-top: 1.5rem; }

  .seg-card {
    border-radius: 12px;
    padding: 20px 24px;
    margin-bottom: 8px;
    color: #fff;
  }
  .seg-card h2 { margin: 0 0 4px 0; font-size: 1rem; font-weight: 500; opacity: .85; }
  .seg-card .big { font-size: 2rem; font-weight: 700; margin: 0; }
  .seg-card .sub { font-size: .85rem; opacity: .8; margin-top: 6px; }
  .seg-card .row { display: flex; gap: 20px; margin-top: 12px; }
  .seg-card .stat { flex: 1; }
  .seg-card .stat-label { font-size: .7rem; opacity: .7; text-transform: uppercase; letter-spacing: .04em; }
  .seg-card .stat-val   { font-size: 1.1rem; font-weight: 600; }

  /* segment detail cards */
  .sd-label { font-size: .72rem; font-weight: 700; color: #aaa; text-transform: uppercase;
              letter-spacing: .06em; margin: 12px 0 4px; border-top: 1px solid #f2f2f2; padding-top: 8px; }
  .sd-row { display: flex; gap: 10px; }
  .sd-row > div { flex: 1; display: flex; flex-direction: column; }
  .sd-k { font-size: .72rem; color: #999; }
  .sd-v { font-size: 1rem; font-weight: 700; color: #222; }
  .sd-cap { margin-top: 12px; border: 1px solid #eee; border-radius: 8px; padding: 6px 10px;
            font-size: .85rem; font-weight: 700; color: #555; text-align: center; background: #fafafa; }
</style>
""", unsafe_allow_html=True)

COLORS = {
    "TOP":    "#E57373",
    "MIDDLE": "#5B8DEF",
    "TAIL":   "#F0A500",
    "TBD":    "#9E9E9E",
}
SEGS = ["TOP", "MIDDLE", "TAIL", "TBD"]


# ── Refresh helper ────────────────────────────────────────────────────────────
def _do_refresh():
    from pathlib import Path
    Path("results/la_athena_cache.csv").unlink(missing_ok=True)
    Path("results/la_athena_cache_ts.txt").unlink(missing_ok=True)
    load.clear()
    load_inventory.clear()
    st.session_state.pop("df_main", None)


# ── Sidebar thresholds ────────────────────────────────────────────────────────
with st.sidebar:
    st.markdown("## 🎛 Segment Thresholds")
    st.markdown("---")
    st.markdown("**TOP** — FC Primary")
    aod_top = st.slider("Active Order Days ≥", 1, 30, value=int(P["aod_top"]), key="aod_top")
    ol_top = st.slider("30D Order Lines ≥", 1, 300, value=int(P["ol_top"]), step=1, key="ol_top")
    st.markdown("---")
    st.markdown("**TAIL** — SFC Primary")
    ol_tail = st.slider("30D Order Lines <", 1, 50, value=int(P["ol_tail"]), key="ol_tail")
    st.markdown("---")
    if st.button("🔄 Refresh Data", use_container_width=True):
        _do_refresh()
        st.rerun()


# ── Load data ─────────────────────────────────────────────────────────────────
with st.spinner("Loading LA sales & inventory data…"):
    try:
        df_sales, DATA_TS = load()
    except FileNotFoundError as exc:
        st.error(str(exc))
        st.info("Athena needs a valid AWS SSO session. Run:\n\n"
                "`aws sso login --profile <your-profile>`")
        st.stop()

if df_sales is None or len(df_sales) == 0:
    st.warning(
        "Athena returned 0 sales rows for LA (warehouse 001). "
        "The snapshot table may not cover this warehouse — try re-running later "
        "or check the data source."
    )

df_inv_rt, inv_err = load_inventory()

if df_inv_rt is not None and len(df_inv_rt):
    df_sales["item_number"] = df_sales["item_number"].astype(str)
    df_inv_rt["item_number"] = df_inv_rt["item_number"].astype(str)
    df = df_inv_rt.merge(
        df_sales.drop(columns=["fc_qty", "sfc_qty"], errors="ignore"),
        on="item_number",
        how="left",
    )
    INV_TS = "live"
else:
    df = df_sales.copy()
    for _c in ["fc_qty", "sfc_qty", "qty_stock", "qty_bin", "vol", "vol_stock", "vol_bin"]:
        if _c not in df.columns:
            df[_c] = 0
    INV_TS = f"sales only ({inv_err})"

# numeric columns
for _col in ["active_order_days", "order_lines_30d", "avg_daily_orders",
             "sales_units_30d", "inv_days_30", "unit_volume_cbm",
             "fc_qty", "qty_stock", "qty_bin", "vol", "vol_stock", "vol_bin"]:
    if _col in df.columns:
        df[_col] = pd.to_numeric(df[_col], errors="coerce").fillna(0)
    else:
        df[_col] = 0

df = df[df["fc_qty"] > 0].copy()

# ── Classify ──────────────────────────────────────────────────────────────────
_aod = df["active_order_days"].to_numpy(dtype=float)
_ol  = df["order_lines_30d"].to_numpy(dtype=float)
df["seg"] = pd.Series(
    np.where(
        (_aod >= aod_top) & (_ol >= ol_top), "TOP",
        np.where(_ol < ol_tail, "TAIL", "MIDDLE"),
    ),
    index=df.index,
)

# TBD override: not enough in-stock history (< 30 in-stock days, or no Athena record)
_ida = df["inv_days_30"]
df.loc[_ida.isna() | (_ida < 30), "seg"] = "TBD"

df["fc_d2s"] = df.apply(
    lambda r: (r["fc_qty"] / r["avg_daily_orders"]) if r["avg_daily_orders"] > 0 else float("nan"),
    axis=1,
)

# ── Aggregate ─────────────────────────────────────────────────────────────────
N = len(df)
TOL = df["order_lines_30d"].sum()
TU = df["sales_units_30d"].sum()


def stats(seg: str) -> dict:
    s = df[df["seg"] == seg]
    n_stock = int((s["qty_stock"] > 0).sum())
    n_bin   = int((s["qty_bin"] > 0).sum())
    n_ov    = int(((s["qty_stock"] > 0) & (s["qty_bin"] > 0)).sum())
    return dict(
        n=len(s),
        psku=len(s) / N * 100 if N else 0,
        pol=s["order_lines_30d"].sum() / TOL * 100 if TOL else 0,
        pu=s["sales_units_30d"].sum() / TU * 100 if TU else 0,
        fc=int(s["fc_qty"].sum()),
        ol=int(s["order_lines_30d"].sum()),
        units=int(s["sales_units_30d"].sum()),
        adl=round(float(s["avg_daily_orders"].sum()), 1),
        qty_stock=int(s["qty_stock"].sum()),
        qty_bin=int(s["qty_bin"].sum()),
        vol=float(s["vol"].sum()),
        vol_stock=float(s["vol_stock"].sum()),
        vol_bin=float(s["vol_bin"].sum()),
        n_stock=n_stock,
        n_bin=n_bin,
        n_ov=n_ov,
    )


STATS = {seg: stats(seg) for seg in SEGS}

# ── Capacity (Metrics "Capacity Monitor" convention) ─────────────────────────
df_cap, cap_err = load_capacity()
if df_cap is not None and len(df_cap):
    CAP_ALLOW = float(df_cap["allowable_cap"].sum())
    CAP_USED  = float(df_cap["used_volume"].sum())
    CAP_FREE  = CAP_ALLOW - CAP_USED
    CAP_UTIL  = CAP_USED / CAP_ALLOW * 100 if CAP_ALLOW else 0.0
else:
    df_cap = pd.DataFrame(columns=["loc_type", "allowable_cap", "used_volume",
                                   "free_volume", "util_pct", "total_locs", "occupied_locs"])
    CAP_ALLOW = CAP_USED = CAP_FREE = CAP_UTIL = 0.0

TOTAL_VOL = float(df["vol"].sum())

# ── Header ────────────────────────────────────────────────────────────────────
st.markdown(f"## {WAREHOUSE_LABEL} Inventory Segment Distribution")
st.markdown(
    f"<span style='color:#999;font-size:.9rem'>"
    f"In-stock SKUs: {N:,} &nbsp;{'🟢 Live' if INV_TS == 'live' else '🟡 ' + INV_TS}"
    f" &nbsp;|&nbsp; Sales Segment: {DATA_TS}"
    f" &nbsp;|&nbsp; Warehouse: {WAREHOUSE_LABEL}"
    f"</span>",
    unsafe_allow_html=True,
)
st.write("")

tab_overview, tab_detail = st.tabs(["📊 Overview", "📋 Segment Detail"])


# ═══════════════════════════════════════════════════════════════════════════════
# TAB 1 — Overview
# ═══════════════════════════════════════════════════════════════════════════════
with tab_overview:
    def card(col, label, d, color):
        with col:
            st.markdown(f"""
            <div class="seg-card" style="background:{color}">
              <h2>{label}</h2>
              <p class="big">{d['n']:,}</p>
              <p class="sub">{d['psku']:.1f}% of total SKUs</p>
              <div class="row">
                <div class="stat">
                  <div class="stat-label">Order Lines</div>
                  <div class="stat-val">{d['pol']:.1f}%</div>
                </div>
                <div class="stat">
                  <div class="stat-label">Sales Units</div>
                  <div class="stat-val">{d['pu']:.1f}%</div>
                </div>
                <div class="stat">
                  <div class="stat-label">FC Qty</div>
                  <div class="stat-val">{d['fc']:,}</div>
                </div>
              </div>
            </div>
            """, unsafe_allow_html=True)

    c1, c2, c3, c4 = st.columns(4)
    card(c1, "TOP — FC Primary",   STATS["TOP"],    COLORS["TOP"])
    card(c2, "MIDDLE — Dual WH",   STATS["MIDDLE"], COLORS["MIDDLE"])
    card(c3, "TAIL — DC Primary",  STATS["TAIL"],   COLORS["TAIL"])
    card(c4, "TBD — New Products", STATS["TBD"],    COLORS["TBD"])

    st.divider()

    ch1, ch2 = st.columns(2)

    with ch1:
        fig = go.Figure(go.Bar(
            x=SEGS,
            y=[STATS[s]["n"] for s in SEGS],
            marker_color=[COLORS[s] for s in SEGS],
            text=[f"{STATS[s]['n']:,}" for s in SEGS],
            textposition="outside",
        ))
        fig.update_layout(
            title="SKU Count by Segment",
            height=360, margin=dict(t=50, b=10, l=10, r=10),
            yaxis=dict(title="SKUs", showgrid=True, gridcolor="#f0f0f0"),
            xaxis=dict(showgrid=False), plot_bgcolor="white",
        )
        st.plotly_chart(fig, use_container_width=True)

    with ch2:
        fig = go.Figure(go.Bar(
            x=SEGS,
            y=[STATS[s]["psku"] for s in SEGS],
            marker_color=[COLORS[s] for s in SEGS],
            text=[f"{STATS[s]['psku']:.1f}%" for s in SEGS],
            textposition="outside",
        ))
        fig.update_layout(
            title="Share of SKUs by Segment",
            height=360, margin=dict(t=50, b=10, l=10, r=10),
            yaxis=dict(title="% of SKUs", ticksuffix="%", showgrid=True, gridcolor="#f0f0f0"),
            xaxis=dict(showgrid=False), plot_bgcolor="white",
        )
        st.plotly_chart(fig, use_container_width=True)


# ═══════════════════════════════════════════════════════════════════════════════
# TAB 2 — Segment Detail (Inventory by Segment, before-only + Capacity)
# ═══════════════════════════════════════════════════════════════════════════════

def _fv(v: float) -> str:
    """Format a volume number as K / M."""
    if abs(v) >= 1_000_000:
        return f"{v/1_000_000:.2f}M"
    if abs(v) >= 1_000:
        return f"{v/1_000:.0f}K"
    return f"{v:,.0f}"


TOTAL_QTY = float(df["fc_qty"].sum())


with tab_detail:
    st.markdown("#### Inventory by Segment (Current — Before)")
    st.caption(
        f"TOP: AOD≥{aod_top} & OL≥{ol_top} · TAIL: OL<{ol_tail} · "
        f"{N:,} in-stock SKUs at {WAREHOUSE_LABEL} · volume = qty × unit volume (in³)"
    )

    # ── Per-segment cards (before only: Stock / Bin / Both) ──────────────
    seg_cols = st.columns(4)
    for col, seg, color in [
        (seg_cols[0], "TOP",    COLORS["TOP"]),
        (seg_cols[1], "MIDDLE", COLORS["MIDDLE"]),
        (seg_cols[2], "TAIL",   COLORS["TAIL"]),
        (seg_cols[3], "TBD",    COLORS["TBD"]),
    ]:
        d = STATS[seg]
        cap_share = (d["vol"] / CAP_ALLOW * 100) if CAP_ALLOW else 0.0
        col.markdown(f"""
        <div style="border:2px solid {color};border-radius:12px;padding:16px 18px;height:100%">
          <div style="display:flex;align-items:center;gap:8px;margin-bottom:8px">
            <span style="background:{color};color:#fff;border-radius:6px;
                  padding:3px 12px;font-size:1rem;font-weight:700">{seg}</span>
            <span style="color:#555;font-size:1rem;font-weight:600">{d['n']:,} SKUs</span>
          </div>
          <div style="font-size:.9rem;color:#999;margin-bottom:2px">{d['psku']:.1f}% of SKUs</div>

          <div class="sd-label">SKU Location</div>
          <div class="sd-row">
            <div><span class="sd-k">🏭 Stock</span><span class="sd-v">{d['n_stock']:,}</span></div>
            <div><span class="sd-k">📦 Bin</span><span class="sd-v">{d['n_bin']:,}</span></div>
            <div><span class="sd-k">🔄 Both</span><span class="sd-v">{d['n_ov']:,}</span></div>
          </div>

          <div class="sd-label">Inventory Qty</div>
          <div class="sd-row">
            <div><span class="sd-k">Stock</span><span class="sd-v">{d['qty_stock']:,}</span></div>
            <div><span class="sd-k">Bin</span><span class="sd-v">{d['qty_bin']:,}</span></div>
            <div><span class="sd-k">Total</span><span class="sd-v">{d['fc']:,}</span></div>
          </div>

          <div class="sd-label">Volume in³</div>
          <div class="sd-row">
            <div><span class="sd-k">Stock</span><span class="sd-v">{_fv(d['vol_stock'])}</span></div>
            <div><span class="sd-k">Bin</span><span class="sd-v">{_fv(d['vol_bin'])}</span></div>
            <div><span class="sd-k">Total</span><span class="sd-v">{_fv(d['vol'])}</span></div>
          </div>

          <div class="sd-cap">{cap_share:.1f}% of LA capacity</div>
        </div>
        """, unsafe_allow_html=True)

    st.write("")
    st.divider()

    # ── Capacity ────────────────────────────────────────────────────────
    st.markdown("#### 🏭 LA Capacity")
    st.caption(
        "Metrics *Capacity Monitor* logic — "
        "allowable = Σ(location size × fill_rate) · used = Σ(goods volume × on-hand qty) · "
        "utilization = used / allowable"
    )

    if df_cap is None or df_cap.empty:
        st.warning(f"Capacity unavailable: {cap_err}")
    else:
        mc1, mc2, mc3, mc4 = st.columns(4)
        mc1.metric("Allowable Capacity", f"{_fv(CAP_ALLOW)} in³")
        mc2.metric("Currently Used", f"{_fv(CAP_USED)} in³",
                   f"{CAP_UTIL:.1f}% utilized", delta_color="off")
        mc3.metric("Free Capacity", f"{_fv(CAP_FREE)} in³")
        mc4.metric("Occupied Locations",
                   f"{int(df_cap['occupied_locs'].sum()):,} / {int(df_cap['total_locs'].sum()):,}")

        cc1, cc2 = st.columns([3, 2])
        with cc1:
            fig = go.Figure()
            fig.add_trace(go.Bar(
                name="Allowable", x=df_cap["loc_type"], y=df_cap["allowable_cap"],
                marker_color="#c9d6ef", text=[_fv(v) for v in df_cap["allowable_cap"]],
                textposition="outside",
            ))
            fig.add_trace(go.Bar(
                name="Used", x=df_cap["loc_type"], y=df_cap["used_volume"],
                marker_color="#5B8DEF", text=[_fv(v) for v in df_cap["used_volume"]],
                textposition="outside",
            ))
            fig.update_layout(
                title="Allowable vs Used Volume by Location Type",
                barmode="group", height=340, margin=dict(t=50, b=10, l=10, r=10),
                yaxis=dict(title="in³", tickformat=",.0f", showgrid=True, gridcolor="#f0f0f0"),
                xaxis=dict(showgrid=False), plot_bgcolor="white",
                legend=dict(orientation="h", x=1, xanchor="right", y=1.12),
            )
            st.plotly_chart(fig, use_container_width=True)

        with cc2:
            cap_tbl = pd.DataFrame({
                "Type": df_cap["loc_type"],
                "Allowable": [_fv(v) for v in df_cap["allowable_cap"]],
                "Used": [_fv(v) for v in df_cap["used_volume"]],
                "Free": [_fv(v) for v in df_cap["free_volume"]],
                "Util": [f"{v:.1f}%" for v in df_cap["util_pct"]],
                "Locs": [f"{o:,}/{t:,}" for o, t in
                         zip(df_cap["occupied_locs"], df_cap["total_locs"])],
            })
            st.markdown("**Capacity by Location Type**")
            st.dataframe(cap_tbl, use_container_width=True, hide_index=True)

        # utilization bar
        fig_u = go.Figure(go.Bar(
            x=df_cap["loc_type"], y=df_cap["util_pct"],
            marker_color=["#5B8DEF", "#34C4A4"][:len(df_cap)],
            text=[f"{v:.1f}%" for v in df_cap["util_pct"]], textposition="outside",
        ))
        fig_u.update_layout(
            title="Volume Utilization % by Location Type",
            height=300, margin=dict(t=50, b=10, l=10, r=10),
            yaxis=dict(title="%", ticksuffix="%", range=[0, 100], showgrid=True, gridcolor="#f0f0f0"),
            xaxis=dict(showgrid=False), plot_bgcolor="white",
        )
        st.plotly_chart(fig_u, use_container_width=True)

    st.divider()

    # ── Detail distribution table ───────────────────────────────────────
    st.markdown("#### 📊 Detail Distribution by Segment")

    det_rows = []
    for s in SEGS:
        d = STATS[s]
        det_rows.append({
            "Segment": s,
            "SKUs": f"{d['n']:,}",
            "% SKUs": f"{d['psku']:.1f}%",
            "Qty Stock": f"{d['qty_stock']:,}",
            "Qty Bin": f"{d['qty_bin']:,}",
            "Total Qty": f"{d['fc']:,}",
            "% Qty": f"{(d['fc']/TOTAL_QTY*100 if TOTAL_QTY else 0):.1f}%",
            "Vol Stock": _fv(d["vol_stock"]),
            "Vol Bin": _fv(d["vol_bin"]),
            "Total Vol": _fv(d["vol"]),
            "% Vol": f"{(d['vol']/TOTAL_VOL*100 if TOTAL_VOL else 0):.1f}%",
            "% Capacity": f"{(d['vol']/CAP_ALLOW*100 if CAP_ALLOW else 0):.1f}%",
            "Avg Vol/SKU": _fv(d["vol"]/d["n"] if d["n"] else 0),
            "% Order Lines": f"{d['pol']:.1f}%",
        })
    det_rows.append({
        "Segment": "TOTAL",
        "SKUs": f"{N:,}",
        "% SKUs": "100.0%",
        "Qty Stock": f"{int(df['qty_stock'].sum()):,}",
        "Qty Bin": f"{int(df['qty_bin'].sum()):,}",
        "Total Qty": f"{int(TOTAL_QTY):,}",
        "% Qty": "100.0%",
        "Vol Stock": _fv(df["vol_stock"].sum()),
        "Vol Bin": _fv(df["vol_bin"].sum()),
        "Total Vol": _fv(TOTAL_VOL),
        "% Vol": "100.0%",
        "% Capacity": f"{(TOTAL_VOL/CAP_ALLOW*100 if CAP_ALLOW else 0):.1f}%",
        "Avg Vol/SKU": _fv(TOTAL_VOL/N if N else 0),
        "% Order Lines": "100.0%",
    })
    det = pd.DataFrame(det_rows)
    st.dataframe(det, use_container_width=True, hide_index=True)
    st.caption(f"Total inventory volume: {_fv(TOTAL_VOL)} in³ · "
               f"LA allowable capacity: {_fv(CAP_ALLOW)} in³ · "
               f"headroom: {_fv(CAP_ALLOW - TOTAL_VOL)} in³")

    # ── Distribution charts ─────────────────────────────────────────────
    cq1, cq2 = st.columns(2)

    with cq1:
        fig = go.Figure()
        fig.add_trace(go.Bar(name="Stock", x=SEGS,
                             y=[STATS[s]["qty_stock"] for s in SEGS],
                             marker_color="#5B8DEF"))
        fig.add_trace(go.Bar(name="Bin", x=SEGS,
                             y=[STATS[s]["qty_bin"] for s in SEGS],
                             marker_color="#34C4A4"))
        fig.update_layout(
            title="Inventory Qty by Segment (Stock vs Bin)",
            barmode="stack", height=380, margin=dict(t=50, b=10, l=10, r=10),
            yaxis=dict(title="Qty", tickformat=",.0f", showgrid=True, gridcolor="#f0f0f0"),
            xaxis=dict(showgrid=False), plot_bgcolor="white",
            legend=dict(orientation="h", x=1, xanchor="right", y=1.12),
        )
        st.plotly_chart(fig, use_container_width=True)

    with cq2:
        fig = go.Figure()
        fig.add_trace(go.Bar(name="Stock", x=SEGS,
                             y=[STATS[s]["vol_stock"] for s in SEGS],
                             marker_color="#5B8DEF"))
        fig.add_trace(go.Bar(name="Bin", x=SEGS,
                             y=[STATS[s]["vol_bin"] for s in SEGS],
                             marker_color="#34C4A4"))
        fig.update_layout(
            title="Inventory Volume in³ by Segment (Stock vs Bin)",
            barmode="stack", height=380, margin=dict(t=50, b=10, l=10, r=10),
            yaxis=dict(title="in³", tickformat=",.0f", showgrid=True, gridcolor="#f0f0f0"),
            xaxis=dict(showgrid=False), plot_bgcolor="white",
            legend=dict(orientation="h", x=1, xanchor="right", y=1.12),
        )
        st.plotly_chart(fig, use_container_width=True)

    # capacity share of each segment (100% stacked vs total allowable)
    fig = go.Figure()
    fig.add_trace(go.Bar(
        x=SEGS, y=[(STATS[s]["vol"] / CAP_ALLOW * 100 if CAP_ALLOW else 0) for s in SEGS],
        marker_color=[COLORS[s] for s in SEGS],
        text=[f"{(STATS[s]['vol']/CAP_ALLOW*100 if CAP_ALLOW else 0):.1f}%" for s in SEGS],
        textposition="outside",
    ))
    fig.update_layout(
        title="Share of LA Capacity Consumed by Segment (volume ÷ allowable)",
        height=340, margin=dict(t=50, b=10, l=10, r=10),
        yaxis=dict(title="% of capacity", ticksuffix="%", showgrid=True, gridcolor="#f0f0f0"),
        xaxis=dict(showgrid=False), plot_bgcolor="white",
    )
    st.plotly_chart(fig, use_container_width=True)
