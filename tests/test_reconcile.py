import pytest
import pandas as pd
from reconcile import normalize_sku, normalize_date, load_and_normalize, reconcile

# ── SKU Normalization Tests ───────────────────────────────────────────────────

def test_normalize_sku_lowercase():
    """SKUs should always be uppercased."""
    assert normalize_sku("sku-008") == "SKU-008"

def test_normalize_sku_missing_hyphen():
    """SKUs missing the hyphen between prefix and digits should have it inserted."""
    assert normalize_sku("SKU005") == "SKU-005"
    assert normalize_sku("SKU018") == "SKU-018"

def test_normalize_sku_strips_whitespace():
    """Leading and trailing whitespace should be removed from SKUs."""
    assert normalize_sku("  SKU-001  ") == "SKU-001"

def test_normalize_sku_already_valid():
    """A properly formatted SKU should pass through unchanged."""
    assert normalize_sku("SKU-042") == "SKU-042"

def test_normalize_sku_lowercase_and_missing_hyphen():
    """Handles both lowercase and missing hyphen at the same time."""
    assert normalize_sku("sku008") == "SKU-008"


# ── Date Normalization Tests ──────────────────────────────────────────────────

def test_normalize_date_iso_format():
    """ISO dates should pass through unchanged."""
    assert normalize_date("2024-01-15") == "2024-01-15"

def test_normalize_date_slash_format():
    """MM/DD/YYYY format should be converted to ISO."""
    assert normalize_date("01/15/2024") == "2024-01-15"

def test_normalize_date_unparseable():
    """Unparseable dates should be returned as-is without crashing."""
    assert normalize_date("not-a-date") == "not-a-date"


# ── Reconciliation Category Tests ─────────────────────────────────────────────

def make_df(rows):
    """Helper to create a minimal normalized DataFrame for testing."""
    return pd.DataFrame(rows, columns=["sku", "product_name", "qty", "warehouse", "updated_at"])

def test_reconcile_quantity_changed():
    """Items present in both snapshots with different quantities go into quantity_changed."""
    df1 = make_df([("SKU-001", "Widget A", 150, "Warehouse A", "2024-01-08")])
    df2 = make_df([("SKU-001", "Widget A", 140, "Warehouse A", "2024-01-15")])
    issues = []
    result = reconcile(df1, df2, issues)
    assert len(result["quantity_changed"]) == 1
    assert result["quantity_changed"][0]["qty_delta"] == -10

def test_reconcile_unchanged():
    """Items present in both snapshots with identical quantities go into unchanged."""
    df1 = make_df([("SKU-006", "Connector Cable 10ft", 350, "Warehouse C", "2024-01-08")])
    df2 = make_df([("SKU-006", "Connector Cable 10ft", 350, "Warehouse C", "2024-01-15")])
    issues = []
    result = reconcile(df1, df2, issues)
    assert len(result["unchanged"]) == 1
    assert len(result["quantity_changed"]) == 0

def test_reconcile_removed():
    """Items only in snapshot_1 should be classified as removed."""
    df1 = make_df([("SKU-025", "VGA Cable", 50, "Warehouse B", "2024-01-08")])
    df2 = make_df([])
    issues = []
    result = reconcile(df1, df2, issues)
    assert len(result["removed"]) == 1
    assert result["removed"][0]["sku"] == "SKU-025"

def test_reconcile_added():
    """Items only in snapshot_2 should be classified as added."""
    df1 = make_df([])
    df2 = make_df([("SKU-076", "Stream Deck Mini", 15, "Warehouse A", "2024-01-15")])
    issues = []
    result = reconcile(df1, df2, issues)
    assert len(result["added"]) == 1
    assert result["added"][0]["sku"] == "SKU-076"

def test_reconcile_qty_delta_is_correct():
    """The qty_delta field should accurately reflect the change in quantity."""
    df1 = make_df([("SKU-001", "Widget A", 200, "Warehouse A", "2024-01-08")])
    df2 = make_df([("SKU-001", "Widget A", 175, "Warehouse A", "2024-01-15")])
    issues = []
    result = reconcile(df1, df2, issues)
    assert result["quantity_changed"][0]["qty_delta"] == -25


# ── Data Quality Flag Tests ───────────────────────────────────────────────────

def test_flag_name_drift():
    """A SKU with different product names across snapshots should be flagged as name_drift."""
    df1 = make_df([("SKU-045", "Multimeter Pro", 25, "Warehouse A", "2024-01-08")])
    df2 = make_df([("SKU-045", "Multimeter Professional", 23, "Warehouse A", "2024-01-15")])
    issues = []
    reconcile(df1, df2, issues)
    drift_issues = [i for i in issues if i["issue"] == "name_drift"]
    assert len(drift_issues) == 1
    assert drift_issues[0]["sku"] == "SKU-045"

def test_flag_negative_quantity(tmp_path):
    """A negative quantity in a snapshot should be flagged as a data quality issue."""
    csv_content = "sku,name,quantity,location,last_counted\nSKU-045,Multimeter Pro,-5,Warehouse B,2024-01-15\n"
    p = tmp_path / "bad_snapshot.csv"
    p.write_text(csv_content)
    issues = []
    load_and_normalize(str(p), issues)
    neg_issues = [i for i in issues if i["issue"] == "negative_quantity"]
    assert len(neg_issues) == 1
    assert neg_issues[0]["sku"] == "SKU-045"

def test_flag_float_quantity(tmp_path):
    """A quantity written as a float (e.g. 70.0) should be flagged."""
    csv_content = "sku,name,quantity,location,last_counted\nSKU-002,Widget B,70.0,Warehouse A,2024-01-15\n"
    p = tmp_path / "float_snapshot.csv"
    p.write_text(csv_content)
    issues = []
    load_and_normalize(str(p), issues)
    float_issues = [i for i in issues if i["issue"] == "float_quantity"]
    assert len(float_issues) == 1

def test_flag_duplicate_sku(tmp_path):
    """A SKU that appears more than once in a snapshot should be flagged."""
    csv_content = (
        "sku,name,quantity,location,last_counted\n"
        "SKU-045,Multimeter Pro,23,Warehouse A,2024-01-15\n"
        "SKU-045,Multimeter Pro,-5,Warehouse B,2024-01-15\n"
    )
    p = tmp_path / "dup_snapshot.csv"
    p.write_text(csv_content)
    issues = []
    load_and_normalize(str(p), issues)
    dup_issues = [i for i in issues if i["issue"] == "duplicate_sku"]
    assert len(dup_issues) == 1

def test_flag_non_standard_date(tmp_path):
    """A date in MM/DD/YYYY format should be flagged and normalized."""
    csv_content = "sku,name,quantity,location,last_counted\nSKU-035,Cable Ties 100pk,1420,Warehouse C,01/15/2024\n"
    p = tmp_path / "date_snapshot.csv"
    p.write_text(csv_content)
    issues = []
    df = load_and_normalize(str(p), issues)
    date_issues = [i for i in issues if i["issue"] == "non_standard_date_format"]
    assert len(date_issues) == 1
    # Confirm the date was also normalized in the DataFrame
    assert df.loc[df["sku"] == "SKU-035", "updated_at"].values[0] == "2024-01-15"


# ── Edge Case Tests ───────────────────────────────────────────────────────────

def test_reconcile_both_empty():
    """Two empty snapshots should produce an empty report with no issues."""
    df1 = make_df([])
    df2 = make_df([])
    issues = []
    result = reconcile(df1, df2, issues)
    assert result["quantity_changed"] == []
    assert result["unchanged"] == []
    assert result["removed"] == []
    assert result["added"] == []

def test_reconcile_identical_snapshots():
    """Identical snapshots should produce only unchanged items and no issues."""
    rows = [
        ("SKU-001", "Widget A", 150, "Warehouse A", "2024-01-08"),
        ("SKU-002", "Widget B", 75, "Warehouse A", "2024-01-08"),
    ]
    df1 = make_df(rows)
    df2 = make_df(rows)
    issues = []
    result = reconcile(df1, df2, issues)
    assert len(result["unchanged"]) == 2
    assert result["quantity_changed"] == []
    assert result["removed"] == []
    assert result["added"] == []
