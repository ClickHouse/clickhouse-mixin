#!/usr/bin/env python3
"""Convert the ClickHouse Cloud dashboard into a ClickHouse Private dashboard.

ClickHouse Private has no ClickHouse_ServiceInfo metric and no meaningful control plane ID.
Services are identified by their Kubernetes namespace and the `app` pod label
(`c-<service-name>-server` or `c-<service-name>-keeper`). The namespace is selectable because it is not guaranteed
to follow the `ns-<service-name>` convention.

ClickHouse reports S3-compatible and Azure object storage with different metrics, so the BLOB_STORAGE
environment variable (`s3`, the default, or `azure`) selects which object storage row the dashboard gets.
"""

import json
import os
import sys
from pathlib import Path

from blob_storage import PROVIDERS, section

PANELS_TO_REMOVE = {3, 78, 79, 82, 83}
CLOUD_SELECTOR = 'clickhouse_service="$service_id"'
PRIVATE_SELECTOR = 'namespace="$namespace", app=~"c-$service_name-(server|keeper)"'
LEFTOVER_MARKERS = ("clickhouse_service", "$service_id", "ClickHouse_ServiceInfo")

SERVER_SERIES = 'ClickHouseAsyncMetrics_Uptime{app_kubernetes_io_name="clickhouse-server"}'
NAMESPACED_SERVER_SERIES = (
    'ClickHouseAsyncMetrics_Uptime{app_kubernetes_io_name="clickhouse-server", namespace="$namespace"}'
)
DATASOURCE_REF = {"type": "prometheus", "uid": "${datasource}"}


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


def check_no_foreign_provider_metrics(panels, provider):
    """Fail if a query references metrics of an object storage provider other than `provider`."""
    found = sorted({marker for expr in exprs(panels) for marker in provider.foreign_markers if marker in expr})
    if found:
        sys.exit(
            f"Error: the {provider.display_name} dashboard queries metrics containing {found}; "
            "add a rewrite to expr_replacements in blob_storage.py for the new dashboard.json content"
        )


def check_unique_panel_ids(panels):
    """Fail if two panels, including panels nested in collapsed rows, share an ID."""
    ids = [panel["id"] for panel in panels] + [child["id"] for panel in panels for child in panel.get("panels", [])]
    duplicates = sorted({panel_id for panel_id in ids if ids.count(panel_id) > 1})
    if duplicates:
        sys.exit(
            f"Error: panel IDs {duplicates} are used more than once; "
            "move blob_storage.FIRST_PANEL_ID past the IDs used in dashboard.json"
        )


def blob_storage_provider():
    """Return the object storage provider selected by the BLOB_STORAGE environment variable."""
    key = os.environ.get("BLOB_STORAGE", "s3")
    if key not in PROVIDERS:
        sys.exit(f"Error: unsupported BLOB_STORAGE={key!r}; use one of {sorted(PROVIDERS)}")
    return PROVIDERS[key]


def convert(data, provider):
    """Return the Private variant of a Cloud dashboard dict, with an object storage row for `provider`."""
    data["panels"] = [panel for panel in data["panels"] if panel.get("id") not in PANELS_TO_REMOVE]
    data = replace_labels(data, provider.expr_replacements)
    bottom = max(panel["gridPos"]["y"] + panel["gridPos"]["h"] for panel in data["panels"])
    data["panels"].append(section(provider, bottom))
    check_unique_panel_ids(data["panels"])
    check_no_foreign_provider_metrics(data["panels"], provider)
    data["templating"]["list"] = replace_variables(data["templating"]["list"])
    data["title"] = f"{data['title']} (ClickHouse Private{provider.title_suffix})"
    data["uid"] = f"{data['uid']}-private{provider.uid_suffix}"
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

    provider = blob_storage_provider()
    data = convert(data, provider)
    output_file.write_text(json.dumps(data, indent=4, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"Converted {input_file} -> {output_file} ({len(data['panels'])} panels, {provider.display_name} row)")


if __name__ == "__main__":
    main()
