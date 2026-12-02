"""
Build / refresh the LA Athena sales cache without opening the Streamlit UI.

Usage (from LA_Inventory_Allocation/):
    aws sso login --profile <your-profile>   # once, if SSO token expired
    python refresh_cache.py

The app (app.py) will then load from results/la_athena_cache.csv instantly.
"""

import os
import sys
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
os.chdir(HERE)
sys.path.insert(0, HERE)

# Force a fresh Athena pull by removing the disk cache first.
for f in ["results/la_athena_cache.csv", "results/la_athena_cache_ts.txt"]:
    Path(f).unlink(missing_ok=True)

from data.loader import load, load_inventory  # noqa: E402


def main() -> None:
    inv, inv_err = load_inventory()
    print(f"[inventory] rows={0 if inv is None else len(inv)}  err={inv_err}")

    sales, ts = load()
    print(f"[sales] rows={len(sales)}  {ts}")

    # quick segment preview
    import numpy as np
    import pandas as pd
    from config import P

    if inv is not None and len(inv):
        sales = sales.copy()
        sales["item_number"] = sales["item_number"].astype(str)
        inv = inv.copy()
        inv["item_number"] = inv["item_number"].astype(str)
        df = inv.merge(sales, on="item_number", how="left")
        for c in ["active_order_days", "order_lines_30d", "inv_days_30"]:
            df[c] = pd.to_numeric(df.get(c), errors="coerce").fillna(0)
        aod = df["active_order_days"].to_numpy(float)
        ol = df["order_lines_30d"].to_numpy(float)
        seg = np.where(
            (aod >= P["aod_top"]) & (ol >= P["ol_top"]), "TOP",
            np.where(ol < P["ol_tail"], "TAIL", "MIDDLE"),
        )
        seg = np.where(df["inv_days_30"].to_numpy(float) < 30, "TBD", seg)
        df["seg"] = seg
        print("\nSegment distribution (in-stock SKUs):")
        print(df["seg"].value_counts().to_string())


if __name__ == "__main__":
    main()
