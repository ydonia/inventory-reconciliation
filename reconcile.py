import pandas as pd
import re
import json
from pathlib import Path

# ── Constants ────────────────────────────────────────────────────────────────

SNAPSHOT_1 = "data/snapshot_1.csv"
SNAPSHOT_2 = "data/snapshot_2.csv"
OUTPUT_PATH = "output/report.json"

# Canonical column names we normalize both snapshots to
CANONICAL_COLUMNS = {
    # snapshot_1 names → canonical
    "name": "product_name",
    "quantity": "qty",
    "location": "warehouse",
    "last_counted": "updated_at",
}


# ── SKU Normalization ─────────────────────────────────────────────────────────

def normalize_sku(sku: str) -> str:
    """
    Normalize a SKU string to a consistent format: uppercase, with hyphen
    after the prefix (e.g. 'sku-008' → 'SKU-008', 'SKU005' → 'SKU-005').
    """
    sku = sku.strip().upper()

    # If the hyphen is missing between the letter prefix and digits, insert it
    # e.g. 'SKU005' → 'SKU-005'
    sku = re.sub(r"^([A-Z]+)(\d+)$", r"\1-\2", sku)

    return sku


# ── Date Normalization ────────────────────────────────────────────────────────

def normalize_date(date_str: str) -> str:
    """
    Normalize date strings to ISO format (YYYY-MM-DD).
    Handles both '2024-01-15' and '01/15/2024' formats.
    Returns the original string with a warning flag if unparseable.
    """
    try:
        return pd.to_datetime(date_str).strftime("%Y-%m-%d")
    except Exception:
        return date_str  # return as-is; will be caught as a data quality issue


# ── Data Loading & Normalization ──────────────────────────────────────────────

def load_and_normalize(path: str, issues: list) -> pd.DataFrame:
    """
    Load a CSV snapshot and normalize it:
      - Standardize column names to canonical form
      - Normalize SKU formatting
      - Strip whitespace from string fields
      - Coerce quantities to integers
      - Normalize date formats
      - Detect and log data quality issues into the shared `issues` list
    """
    df = pd.read_csv(path)

    # Rename columns to canonical names where needed
    df.rename(columns=CANONICAL_COLUMNS, inplace=True)

    # Strip whitespace from all string columns
    for col in df.select_dtypes(include="object").columns:
        df[col] = df[col].str.strip()

    # Normalize SKU format
    df["sku"] = df["sku"].apply(normalize_sku)

    # ── Data quality checks ───────────────────────────────────────────────────

    # Flag duplicate SKUs within this snapshot
    duplicates = df[df.duplicated(subset="sku", keep=False)]
    if not duplicates.empty:
        for sku in duplicates["sku"].unique():
            issues.append({
                "issue": "duplicate_sku",
                "sku": sku,
                "source": path,
                "detail": f"SKU '{sku}' appears {len(duplicates[duplicates['sku'] == sku])} times in {path}"
            })
        # Keep the first occurrence, drop the rest
        df = df.drop_duplicates(subset="sku", keep="first")

    # Flag quantities that were explicitly written as floats in the raw CSV
    # (e.g. '70.0' or '80.00'). Reading the CSV with dtype=str because otherwise pandas 
    # will convert it to float64
    raw_df = pd.read_csv(path, dtype=str)
    raw_df.rename(columns=CANONICAL_COLUMNS, inplace=True)
    raw_df["sku"] = raw_df["sku"].apply(lambda x: normalize_sku(str(x).strip()))
    raw_df = raw_df.drop_duplicates(subset="sku", keep="first")

    raw_qty = raw_df.set_index("sku")["qty"]
    for sku, raw_val in raw_qty.items():
        raw_val = str(raw_val).strip()
        if "." in raw_val:
            issues.append({
                "issue": "float_quantity",
                "sku": sku,
                "source": path,
                "detail": f"Quantity '{raw_val}' is a float, expected integer"
            })

    # Coerce qty to numeric then integer (handles both float strings and ints)
    df["qty"] = pd.to_numeric(df["qty"], errors="coerce").astype("Int64")

    # Flag negative quantities
    negative_mask = df["qty"] < 0
    for _, row in df[negative_mask].iterrows():
        issues.append({
            "issue": "negative_quantity",
            "sku": row["sku"],
            "source": path,
            "detail": f"Quantity is {row['qty']}, which is not a valid inventory count"
        })

    # Normalize date formats and flag non-standard ones
    def check_and_normalize_date(row):
        raw = row["updated_at"]
        normalized = normalize_date(raw)
        # Flag if the original wasn't already in ISO format
        if raw != normalized:
            issues.append({
                "issue": "non_standard_date_format",
                "sku": row["sku"],
                "source": path,
                "detail": f"Date '{raw}' is not ISO format (YYYY-MM-DD), normalized to '{normalized}'"
            })
        return normalized

    df["updated_at"] = df.apply(check_and_normalize_date, axis=1)

    return df


# ── Reconciliation Logic ──────────────────────────────────────────────────────

def reconcile(df1: pd.DataFrame, df2: pd.DataFrame, issues: list) -> dict:
    """
    Compare two normalized inventory snapshots and classify every SKU into
    one of four categories:
      - quantity_changed: present in both, quantity differs
      - unchanged:        present in both, quantity is the same
      - removed:          only in snapshot_1 (sold out or delisted)
      - added:            only in snapshot_2 (new product)

    Also flags name drift (same SKU, different product name across snapshots).
    """

    # Merge on SKU with an outer join to capture all cases
    merged = pd.merge(
        df1, df2,
        on="sku",
        how="outer",
        suffixes=("_s1", "_s2"),
        indicator=True  # adds a '_merge' column: 'left_only', 'right_only', 'both'
    )

    quantity_changed = []
    unchanged = []
    removed = []
    added = []

    for _, row in merged.iterrows():
        presence = row["_merge"]

        if presence == "left_only":
            # SKU exists in snapshot_1 only — removed or sold out
            removed.append({
                "sku": row["sku"],
                "product_name": row["product_name_s1"],
                "last_known_qty": int(row["qty_s1"]) if pd.notna(row["qty_s1"]) else None,
                "warehouse": row["warehouse_s1"],
                "last_counted": row["updated_at_s1"],
            })

        elif presence == "right_only":
            # SKU exists in snapshot_2 only — newly added
            added.append({
                "sku": row["sku"],
                "product_name": row["product_name_s2"],
                "qty": int(row["qty_s2"]) if pd.notna(row["qty_s2"]) else None,
                "warehouse": row["warehouse_s2"],
                "first_seen": row["updated_at_s2"],
            })

        elif presence == "both":
            qty_s1 = int(row["qty_s1"]) if pd.notna(row["qty_s1"]) else None
            qty_s2 = int(row["qty_s2"]) if pd.notna(row["qty_s2"]) else None

            # Flag name drift: same SKU but product name changed between snapshots
            name_s1 = str(row["product_name_s1"]).strip()
            name_s2 = str(row["product_name_s2"]).strip()
            if name_s1 != name_s2:
                issues.append({
                    "issue": "name_drift",
                    "sku": row["sku"],
                    "source": "both snapshots",
                    "detail": f"Name changed from '{name_s1}' to '{name_s2}'"
                })

            entry = {
                "sku": row["sku"],
                "product_name": name_s2,  # use the more recent name
                "qty_snapshot_1": qty_s1,
                "qty_snapshot_2": qty_s2,
                "qty_delta": (qty_s2 - qty_s1) if (qty_s1 is not None and qty_s2 is not None) else None,
                "warehouse": row["warehouse_s2"],
            }

            if qty_s1 != qty_s2:
                quantity_changed.append(entry)
            else:
                unchanged.append(entry)

    return {
        "quantity_changed": quantity_changed,
        "unchanged": unchanged,
        "removed": removed,
        "added": added,
    }


# ── Output Generation ─────────────────────────────────────────────────────────

def generate_report(reconciliation: dict, issues: list) -> dict:
    """
    Combine reconciliation results and data quality issues into a single
    structured report, and write it to output/report.json.
    """
    report = {
        "summary": {
            "quantity_changed": len(reconciliation["quantity_changed"]),
            "unchanged": len(reconciliation["unchanged"]),
            "removed": len(reconciliation["removed"]),
            "added": len(reconciliation["added"]),
            "data_quality_issues": len(issues),
        },
        **reconciliation,
        "data_quality_issues": issues,
    }

    # Ensure output directory exists
    Path("output").mkdir(exist_ok=True)

    with open(OUTPUT_PATH, "w") as f:
        json.dump(report, f, indent=2)

    print(f"Report written to {OUTPUT_PATH}")
    print(f"Summary: {report['summary']}")

    return report


# ── Entrypoint ────────────────────────────────────────────────────────────────

def main():
    # Shared list that all stages append data quality issues into
    issues = []

    print("Loading and normalizing snapshot 1...")
    df1 = load_and_normalize(SNAPSHOT_1, issues)

    print("Loading and normalizing snapshot 2...")
    df2 = load_and_normalize(SNAPSHOT_2, issues)

    print("Reconciling snapshots...")
    reconciliation = reconcile(df1, df2, issues)

    print("Generating report...")
    generate_report(reconciliation, issues)


if __name__ == "__main__":
    main()
