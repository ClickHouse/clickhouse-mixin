"""Tests for the ClickHouse Private dashboard conversion and its object storage row."""

import copy
import dataclasses
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

from convert_private import BLOB_STORAGES, convert, exprs, selected_blob_storage

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / ".github" / "scripts" / "convert_private.py"
CLOUD_DASHBOARD = json.loads((ROOT / "dashboard.json").read_text(encoding="utf-8"))
S3 = BLOB_STORAGES["s3"]
AZURE = BLOB_STORAGES["azure"]
SERVER_SELECTOR = 'namespace="$namespace", app="c-$service_name-server"'

S3_METRIC = re.compile(r"ClickHouse\w+_(Disk)?S3|BufferFromS3|S3_ERROR")
AZURE_METRIC = re.compile(r"Azure|AZURE")


def converted(provider):
    """Convert a fresh copy of the Cloud dashboard for `provider`."""
    return convert(copy.deepcopy(CLOUD_DASHBOARD), provider)


def object_storage_row(dashboard):
    """Return the object storage row of a converted dashboard."""
    rows = [panel for panel in dashboard["panels"] if panel["title"].startswith("Object Storage")]
    assert len(rows) == 1
    return rows[0]


@pytest.mark.parametrize(
    ("provider", "own_metric", "other_metric"),
    [(S3, S3_METRIC, AZURE_METRIC), (AZURE, AZURE_METRIC, S3_METRIC)],
)
def test_variant_queries_only_its_own_provider(provider, own_metric, other_metric):
    dashboard = converted(provider)
    row_exprs = exprs([object_storage_row(dashboard)])

    assert all(own_metric.search(expr) for expr in row_exprs)
    assert not [expr for expr in exprs(dashboard["panels"]) if other_metric.search(expr)]


@pytest.mark.parametrize("provider", [S3, AZURE])
def test_object_storage_queries_select_server_pods_of_the_service(provider):
    row_exprs = exprs([object_storage_row(converted(provider))])

    selectors = [selector for expr in row_exprs for selector in re.findall(r"\{([^}]*)\}\[", expr)]
    assert selectors
    assert set(selectors) == {SERVER_SELECTOR}


@pytest.mark.parametrize("provider", [S3, AZURE])
def test_disk_counters_are_never_added_to_their_superset(provider):
    for expr in exprs([object_storage_row(converted(provider))]):
        assert " + " not in expr


@pytest.mark.parametrize("provider", [S3, AZURE])
def test_object_storage_row_is_collapsed_below_all_panels(provider):
    dashboard = converted(provider)
    row = object_storage_row(dashboard)
    others = [panel for panel in dashboard["panels"] if panel is not row]

    assert dashboard["panels"][-1] is row
    assert row["collapsed"] is True
    assert row["gridPos"]["y"] == max(panel["gridPos"]["y"] + panel["gridPos"]["h"] for panel in others)


@pytest.mark.parametrize("provider", [S3, AZURE])
def test_object_storage_panels_tile_without_overlap(provider):
    row = object_storage_row(converted(provider))
    cells = set()
    for panel in row["panels"]:
        grid = panel["gridPos"]
        assert grid["x"] + grid["w"] <= 24
        assert grid["y"] > row["gridPos"]["y"]
        panel_cells = {
            (x, y) for x in range(grid["x"], grid["x"] + grid["w"]) for y in range(grid["y"], grid["y"] + grid["h"])
        }
        assert not cells & panel_cells, f"{panel['title']} overlaps another panel"
        cells |= panel_cells


@pytest.mark.parametrize("provider", [S3, AZURE])
def test_panel_ids_are_unique(provider):
    panels = converted(provider)["panels"]
    ids = [panel["id"] for panel in panels] + [child["id"] for panel in panels for child in panel.get("panels", [])]

    assert len(ids) == len(set(ids))


def test_s3_variant_keeps_the_existing_private_identity():
    dashboard = converted(S3)

    assert dashboard["uid"] == f"{CLOUD_DASHBOARD['uid']}-private"
    assert dashboard["title"] == f"{CLOUD_DASHBOARD['title']} (ClickHouse Private)"


def test_azure_variant_has_its_own_identity():
    dashboard = converted(AZURE)

    assert dashboard["uid"] == f"{CLOUD_DASHBOARD['uid']}-private-azure"
    assert dashboard["title"] == f"{CLOUD_DASHBOARD['title']} (ClickHouse Private, Azure)"
    assert len(dashboard["uid"]) <= 40


def test_azure_page_cache_hit_rate_counts_azure_reads():
    hit_rate = next(
        panel
        for row in converted(AZURE)["panels"]
        for panel in row.get("panels", [])
        if panel["title"] == "Local instance page cache hit rate"
    )

    assert "ReadBufferFromAzureBytes" in hit_rate["targets"][0]["expr"]


def test_unhandled_foreign_metric_fails_with_hint():
    dashboard = copy.deepcopy(CLOUD_DASHBOARD)
    dashboard["panels"][-1]["targets"] = [{"expr": "rate(ClickHouseProfileEvents_WriteBufferFromS3Bytes[1m])"}]

    with pytest.raises(SystemExit, match="expr_replacements"):
        convert(dashboard, AZURE)


def test_panel_id_collision_fails_with_hint():
    dashboard = copy.deepcopy(CLOUD_DASHBOARD)
    dashboard["panels"][0]["id"] = 1000

    with pytest.raises(SystemExit, match="renumber the panels"):
        convert(dashboard, S3)


@pytest.mark.parametrize("provider", [S3, AZURE])
def test_snippet_is_a_collapsed_row_starting_at_the_top(provider):
    row = json.loads(provider.snippet.read_text(encoding="utf-8"))

    assert row["type"] == "row"
    assert row["gridPos"]["y"] == 0
    assert min(panel["gridPos"]["y"] for panel in row["panels"]) == 1


def test_missing_snippet_fails(tmp_path):
    missing = dataclasses.replace(S3, snippet=tmp_path / "missing.json")

    with pytest.raises(SystemExit, match="does not exist"):
        convert(copy.deepcopy(CLOUD_DASHBOARD), missing)


def test_invalid_snippet_fails(tmp_path):
    invalid = tmp_path / "invalid.json"
    invalid.write_text("{", encoding="utf-8")

    with pytest.raises(SystemExit, match="unable to parse"):
        convert(copy.deepcopy(CLOUD_DASHBOARD), dataclasses.replace(S3, snippet=invalid))


@pytest.mark.parametrize(("value", "expected"), [(None, S3), ("s3", S3), ("azure", AZURE)])
def test_blob_storage_env_selects_provider(monkeypatch, value, expected):
    if value is None:
        monkeypatch.delenv("BLOB_STORAGE", raising=False)
    else:
        monkeypatch.setenv("BLOB_STORAGE", value)

    assert selected_blob_storage() is expected


@pytest.mark.parametrize("value", ["", "gcs", "Azure"])
def test_unknown_blob_storage_env_fails(monkeypatch, value):
    monkeypatch.setenv("BLOB_STORAGE", value)

    with pytest.raises(SystemExit, match="unsupported BLOB_STORAGE"):
        selected_blob_storage()


def test_cli_writes_azure_dashboard(tmp_path):
    output = tmp_path / "dashboard_private_azure.json"

    subprocess.run(
        [sys.executable, SCRIPT, ROOT / "dashboard.json", output],
        check=True,
        env={"BLOB_STORAGE": "azure"},
        capture_output=True,
    )

    assert object_storage_row(json.loads(output.read_text(encoding="utf-8")))["title"] == (
        "Object Storage (Azure Blob Storage)"
    )
