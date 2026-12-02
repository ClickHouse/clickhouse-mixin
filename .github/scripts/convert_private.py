#!/usr/bin/env python3
"""Convert the ClickHouse Cloud dashboard into a ClickHouse Private dashboard.

ClickHouse Private has no ClickHouse_ServiceInfo metric and no meaningful control plane ID.
Services are identified by their Kubernetes namespace and the `app` pod label
(`c-<service-name>-server` or `c-<service-name>-keeper`). The namespace is selectable because it is not guaranteed
to follow the `ns-<service-name>` convention.

ClickHouse reports S3-compatible and Azure object storage with different metrics, so the BLOB_STORAGE
environment variable (`s3`, the default, or `azure`) selects which object storage row from `blob_storage/`
is appended to the dashboard.
"""

import json
import os
import sys
from dataclasses import dataclass
from pathlib import Path

PANELS_TO_REMOVE = {3, 78, 79, 82, 83}
CLOUD_SELECTOR = 'clickhouse_service="$service_id"'
PRIVATE_SELECTOR = 'namespace="$namespace", app=~"c-$service_name-(server|keeper)"'
LEFTOVER_MARKERS = ("clickhouse_service", "$service_id", "ClickHouse_ServiceInfo")

SERVER_SERIES = 'ClickHouseAsyncMetrics_Uptime{app_kubernetes_io_name="clickhouse-server"}'
NAMESPACED_SERVER_SERIES = (
    'ClickHouseAsyncMetrics_Uptime{app_kubernetes_io_name="clickhouse-server", namespace="$namespace"}'
)
DATASOURCE_REF = {"type": "prometheus", "uid": "${datasource}"}
SNIPPET_DIR = Path(__file__).resolve().parents[2] / "blob_storage"


@dataclass(frozen=True)
class BlobStorage:
    """An object storage variant of the Private dashboard.

    Attributes:
        snippet: Collapsed row in `blob_storage/`, with grid positions relative to the top of the row.
        title_suffix: Appended to the dashboard title.
        uid_suffix: Appended to the dashboard UID.
        expr_replacements: (old, new) rewrites for S3 metrics in queries inherited from the Cloud dashboard.
        foreign_markers: Substrings that must not appear in any query of this variant.
    """

    snippet: Path
    title_suffix: str
    uid_suffix: str
    expr_replacements: tuple[tuple[str, str], ...]
    foreign_markers: tuple[str, ...]


BLOB_STORAGES = {
    "s3": BlobStorage(
        snippet=SNIPPET_DIR / "s3.json",
        title_suffix="",
        uid_suffix="",
        expr_replacements=(),
        foreign_markers=("Azure", "AZURE"),
    ),
    "azure": BlobStorage(
        snippet=SNIPPET_DIR / "azure.json",
        title_suffix=", Azure",
        uid_suffix="-azure",
        expr_replacements=(
            ("ClickHouseProfileEvents_ReadBufferFromS3Bytes{", "ClickHouseProfileEvents_ReadBufferFromAzureBytes{"),
        ),
        foreign_markers=("S3",),
    ),
}


def query_variable(name, label, definition, regex=""):
    """Build a Grafana Prometheus label_values query variable."""
    return {
        "current": {},
        "datasource": DATASOURCE_REF,
        "definition": definition,
        "description": "",
        "label": label,
        "name": name,
        "options": [],
        "query": {
            "qryType": 1,
            "query": definition,
            "refId": "PrometheusVariableQueryEditor-VariableQuery",
        },
        "refresh": 1,
        "regex": regex,
        "sort": 1,
        "type": "query",
    }


PRIVATE_VARIABLES = [
    query_variable("namespace", "Namespace", f"label_values({SERVER_SERIES},namespace)"),
    query_variable(
        "service_name",
        "Service Name",
        f"label_values({NAMESPACED_SERVER_SERIES},app)",
        regex="/^c-(.+)-server$/",
    ),
]


def replace_labels(obj, expr_replacements):
    """Rewrite selectors and `expr_replacements` in expr fields and instance legends in legendFormat fields."""
    if isinstance(obj, dict):
        for key, value in obj.items():
            if key == "expr" and isinstance(value, str):
                value = value.replace(CLOUD_SELECTOR, PRIVATE_SELECTOR)
                for old, new in expr_replacements:
                    value = value.replace(old, new)
                obj[key] = value
            elif key == "legendFormat" and isinstance(value, str):
                obj[key] = value.replace("{{instance}}", "{{pod}}")
            else:
                obj[key] = replace_labels(value, expr_replacements)
    elif isinstance(obj, list):
        return [replace_labels(item, expr_replacements) for item in obj]
    return obj


def replace_variables(templating_list):
    """Swap the Cloud service variables for Private namespace/service variables, keeping the rest."""
    kept = [var for var in templating_list if var.get("name") not in ("service_name", "service_id")]
    return PRIVATE_VARIABLES + kept


def check_no_cloud_leftovers(data):
    """Fail if any Cloud-only label, variable, or metric survived the conversion."""
    serialized = json.dumps(data)
    found = [marker for marker in LEFTOVER_MARKERS if marker in serialized]
    if found:
        sys.exit(
            f"Error: converted dashboard still references Cloud-only identifiers {found}; "
            "update convert_private.py to handle the new dashboard.json content"
        )


def exprs(panels):
    """Return every query expression in `panels`, including panels nested in collapsed rows."""
    nested = [child for panel in panels for child in panel.get("panels", [])]
    return [target["expr"] for panel in panels + nested for target in panel.get("targets", [])]


def check_no_foreign_provider_metrics(panels, blob_storage):
    """Fail if a query references metrics of an object storage provider other than `blob_storage`."""
    found = sorted({marker for expr in exprs(panels) for marker in blob_storage.foreign_markers if marker in expr})
    if found:
        sys.exit(
            f"Error: the {blob_storage.snippet.stem} dashboard queries metrics containing {found}; "
            "fix the query in its blob_storage/ snippet, or add an expr_replacements rewrite in convert_private.py "
            "for the new dashboard.json content"
        )


def check_unique_panel_ids(panels):
    """Fail if two panels, including panels nested in collapsed rows, share an ID."""
    ids = [panel["id"] for panel in panels] + [child["id"] for panel in panels for child in panel.get("panels", [])]
    duplicates = sorted({panel_id for panel_id in ids if ids.count(panel_id) > 1})
    if duplicates:
        sys.exit(
            f"Error: panel IDs {duplicates} are used more than once; "
            "renumber the panels in the blob_storage/ snippets past the IDs used in dashboard.json"
        )


def selected_blob_storage():
    """Return the object storage variant selected by the BLOB_STORAGE environment variable."""
    key = os.environ.get("BLOB_STORAGE", "s3")
    if key not in BLOB_STORAGES:
        sys.exit(f"Error: unsupported BLOB_STORAGE={key!r}; use one of {sorted(BLOB_STORAGES)}")
    return BLOB_STORAGES[key]


def load_row(snippet, top):
    """Load the collapsed row in `snippet` and move it and its panels down to grid row `top`."""
    try:
        row = json.loads(snippet.read_text(encoding="utf-8"))
    except FileNotFoundError:
        sys.exit(f"Error: object storage snippet {snippet} does not exist")
    except json.JSONDecodeError as e:
        sys.exit(f"Error: unable to parse object storage snippet {snippet} as JSON - {e}")
    for panel in [row, *row["panels"]]:
        panel["gridPos"]["y"] += top
    return row


def convert(data, blob_storage):
    """Return the Private variant of a Cloud dashboard dict, with the object storage row of `blob_storage`."""
    data["panels"] = [panel for panel in data["panels"] if panel.get("id") not in PANELS_TO_REMOVE]
    data = replace_labels(data, blob_storage.expr_replacements)
    bottom = max(panel["gridPos"]["y"] + panel["gridPos"]["h"] for panel in data["panels"])
    data["panels"].append(load_row(blob_storage.snippet, bottom))
    check_unique_panel_ids(data["panels"])
    check_no_foreign_provider_metrics(data["panels"], blob_storage)
    data["templating"]["list"] = replace_variables(data["templating"]["list"])
    data["title"] = f"{data['title']} (ClickHouse Private{blob_storage.title_suffix})"
    data["uid"] = f"{data['uid']}-private{blob_storage.uid_suffix}"
    check_no_cloud_leftovers(data)
    return data


def main():
    """Read the Cloud dashboard, convert it, and write the Private dashboard."""
    if len(sys.argv) != 3:
        sys.exit(
            "Usage: [BLOB_STORAGE=s3|azure] python3 convert_private.py <input_file> <output_file>\n"
            "Example: BLOB_STORAGE=azure python3 convert_private.py dashboard.json dashboard_private_azure.json"
        )

    input_file = Path(sys.argv[1])
    output_file = Path(sys.argv[2])

    try:
        data = json.loads(input_file.read_text(encoding="utf-8"))
    except FileNotFoundError:
        sys.exit(f"Error: input file {input_file} does not exist")
    except json.JSONDecodeError as e:
        sys.exit(f"Error: unable to parse {input_file} as JSON - {e}")

    blob_storage = selected_blob_storage()
    data = convert(data, blob_storage)
    output_file.write_text(json.dumps(data, indent=4, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"Converted {input_file} -> {output_file} ({len(data['panels'])} panels, {data['panels'][-1]['title']})")


if __name__ == "__main__":
    main()
