# Inventory Reconciliation — Notes

## Approach

My first step was to thoroughly examine both CSV files before writing any code. This revealed that the two snapshots had different column names, inconsistent SKU formatting, and several data quality issues intentionally (or unintentionally) embedded in the data. I made the decision early on to separate concerns cleanly into three stages: **normalize**, **reconcile**, then **report** — so that each layer could be reasoned about and tested independently.

The core identity key for matching items across snapshots is the **SKU**, not the product name. Names can drift over time (and did — see SKU-045 below), whereas SKUs are the stable identifier in a warehouse management system.

---

## Data Quality Issues Found

### 1. Inconsistent Column Names
The two snapshots used different column names for the same fields (`name` vs `product_name`, `quantity` vs `qty`, `location` vs `warehouse`, `last_counted` vs `updated_at`). These were normalized to a canonical schema before any comparison was made.

### 2. SKU Formatting Inconsistencies (snapshot_2)
Three SKUs were malformed and would have failed to join correctly without normalization:
- `SKU005` — missing hyphen, should be `SKU-005`
- `SKU018` — missing hyphen, should be `SKU-018`
- `sku-008` — lowercase prefix, should be `SKU-008`

All SKUs were normalized to uppercase with a hyphen inserted between the letter prefix and numeric suffix using a regex pattern.

### 3. Whitespace in Names and SKUs
Several product names contained leading or trailing whitespace (e.g. ` Widget B`, ` HDMI Cable 3ft `, `Mounting Bracket Large `). One product name in snapshot_1 had a leading space as well (`Compressed Air Can`). All string fields were stripped on load.

### 4. Float Quantities (snapshot_2)
Two rows had quantities written as floats rather than integers:
- `SKU-002`: `70.0`
- `SKU-007`: `80.00`

These were flagged and coerced to integers. Detecting this required reading the raw CSV with `dtype=str` before pandas could silently convert the column to float64, which would have caused false positives across all rows.

### 5. Negative Quantity (snapshot_2)
`SKU-045` appeared with a quantity of `-5`, which is not a valid inventory count. This was flagged as a data quality issue. The row was also a duplicate (see below), so it was dropped after flagging.

### 6. Duplicate SKU (snapshot_2)
`SKU-045` appeared twice in snapshot_2 — once as "Multimeter Professional" with quantity 23, and once as "Multimeter Pro" with quantity -5. Both the duplicate and the negative quantity were flagged independently. The first occurrence was kept and the second dropped before reconciliation.

### 7. Non-Standard Date Format (snapshot_2)
`SKU-035` had its `updated_at` date written as `01/15/2024` instead of the ISO standard `2024-01-15` used by all other rows. This was flagged and normalized using `pd.to_datetime`.

### 8. Name Drift (across snapshots)
`SKU-045` is called "Multimeter Pro" in snapshot_1 and "Multimeter Professional" in snapshot_2. Since SKU is the identity key, these are treated as the same item, but the name change is flagged as a `name_drift` issue for the attention of whoever maintains the product catalog.

---

## Assumptions Made

- **SKU is the canonical identity key.** If a SKU exists in both snapshots, it is the same product regardless of name differences.
- **On duplicate SKUs within a snapshot, the first occurrence is kept.** Without additional context (e.g. a timestamp or confidence score per row), first-seen is the safest default.
- **Quantities should be non-negative integers.** Floats and negatives are treated as data entry errors and flagged accordingly.
- **SKU-025 (VGA Cable) and SKU-026 (DVI Cable) are genuinely removed**, not malformed. They have clean SKUs and are simply absent from snapshot_2.
- **SKU-076 through SKU-080 are genuinely new items**, not misformatted versions of existing ones.

---

## What I Would Add Given More Time

- **Warehouse location change detection** — the current reconciliation flags quantity changes but not cases where a SKU moved between warehouses. This could matter operationally.
- **Confidence scoring on SKU normalization** — the regex that inserts missing hyphens is a heuristic. A more robust system would cross-reference a known SKU registry and flag normalization guesses for human review rather than silently applying them.
- **Name drift alerting beyond flagging** — currently name drift is logged as a data quality issue. In a production system this might trigger a catalog review workflow.
- **Parameterized CLI inputs** — `reconcile.py` currently uses hardcoded file paths. A production version would accept snapshot paths as CLI arguments using `argparse`.
- **Support for additional output formats** — the report is JSON only. CSV output per category would make it easier to hand off to non-technical stakeholders.
