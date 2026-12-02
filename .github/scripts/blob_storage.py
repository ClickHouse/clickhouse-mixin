"""Object storage row for the ClickHouse Private dashboard.

ClickHouse reports S3-compatible storage and Azure Blob Storage through separate ProfileEvents
(`S3*` versus `Azure*`), so each provider gets its own variant of the row instead of panels that are
half "No data".

`DiskS3*` and `DiskAzure*` counters are a subset of `S3*` and `Azure*`: ClickHouse increments both for
requests made by object storage disks (MergeTree data), and only the plain counter for table functions,
backups and other clients. Panels therefore never add the two together.
"""

from dataclasses import dataclass

SERVER_SELECTOR = 'namespace="$namespace", app="c-$service_name-server"'
DATASOURCE = {"type": "prometheus", "uid": "${datasource}"}
FIRST_PANEL_ID = 1000
PANEL_WIDTH = 12
PANEL_HEIGHT = 10
OPERATIONS_PANEL_HEIGHT = 12


@dataclass(frozen=True)
class Provider:
    """Naming differences between object storage providers.

    Attributes:
        key: Value of the BLOB_STORAGE environment variable that selects this provider.
        display_name: Human-readable provider name used in titles and descriptions.
        prefix: ProfileEvents prefix, e.g. `S3` for `S3ReadRequestsCount` and `DiskS3ReadRequestsCount`.
        error_code: ClickHouse error code raised for provider errors.
        buffer_exceptions: Read/write buffer exception counters, as (ProfileEvent, legend) pairs.
        operations: API operations with a `<prefix><operation>` counter.
        throughput_note: Version caveat appended to the throughput panel description, if any.
        expr_replacements: (old, new) rewrites for S3 metrics in queries inherited from the Cloud dashboard.
        foreign_markers: Substrings that must not appear in any query of this variant.
        title_suffix: Appended to the dashboard title.
        uid_suffix: Appended to the dashboard UID.
    """

    key: str
    display_name: str
    prefix: str
    error_code: str
    buffer_exceptions: tuple[tuple[str, str], ...]
    operations: tuple[str, ...]
    throughput_note: str
    expr_replacements: tuple[tuple[str, str], ...]
    foreign_markers: tuple[str, ...]
    title_suffix: str
    uid_suffix: str


S3 = Provider(
    key="s3",
    display_name="S3",
    prefix="S3",
    error_code="S3_ERROR",
    buffer_exceptions=(
        ("ReadBufferFromS3RequestsErrors", "read"),
        ("WriteBufferFromS3RequestsErrors", "write"),
    ),
    operations=(
        "GetObject",
        "HeadObject",
        "ListObjects",
        "PutObject",
        "CreateMultipartUpload",
        "UploadPart",
        "UploadPartCopy",
        "CompleteMultipartUpload",
        "AbortMultipartUpload",
        "CopyObject",
        "DeleteObjects",
    ),
    throughput_note="",
    expr_replacements=(),
    foreign_markers=("Azure", "AZURE"),
    title_suffix="",
    uid_suffix="",
)

AZURE = Provider(
    key="azure",
    display_name="Azure Blob Storage",
    prefix="Azure",
    error_code="AZURE_BLOB_STORAGE_ERROR",
    buffer_exceptions=(("ReadBufferFromAzureRequestsErrors", "read"),),
    operations=(
        "GetObject",
        "GetProperties",
        "ListObjects",
        "Upload",
        "StageBlock",
        "CommitBlockList",
        "CopyObject",
        "DeleteObjects",
        "CreateContainer",
    ),
    throughput_note=" ClickHouse reports Azure write bytes only in versions newer than 26.12.",
    expr_replacements=(
        ("ClickHouseProfileEvents_ReadBufferFromS3Bytes{", "ClickHouseProfileEvents_ReadBufferFromAzureBytes{"),
    ),
    foreign_markers=("S3",),
    title_suffix=", Azure",
    uid_suffix="-azure",
)

PROVIDERS = {provider.key: provider for provider in (S3, AZURE)}


def rate(series):
    """Return the per-second rate of a series, filtered to the selected service's server pods."""
    return f"rate({series}{{{SERVER_SELECTOR}}}[$__rate_interval])"


def event_rate(event, by="pod"):
    """Return the rate of a ProfileEvents counter, summed per pod or, with by=None, over the service."""
    grouping = f" by ({by})" if by else ""
    return f"sum{grouping} ({rate(f'ClickHouseProfileEvents_{event}')})"


def target(ref_id, expr, legend):
    """Build a Prometheus query target."""
    return {
        "datasource": DATASOURCE,
        "editorMode": "code",
        "expr": expr,
        "legendFormat": legend,
        "range": True,
        "refId": ref_id,
    }


def targets(queries):
    """Build targets from (expr, legend) pairs, assigning refIds A, B, C, ..."""
    return [target(chr(ord("A") + index), expr, legend) for index, (expr, legend) in enumerate(queries)]


def timeseries(title, description, unit, queries, legend_placement="bottom"):
    """Build a time series panel in the style of the Cloud dashboard. IDs and positions are set by `section`."""
    return {
        "datasource": DATASOURCE,
        "description": description,
        "fieldConfig": {
            "defaults": {
                "color": {"mode": "palette-classic-by-name"},
                "custom": {
                    "axisBorderShow": False,
                    "axisCenteredZero": False,
                    "axisColorMode": "text",
                    "axisLabel": "",
                    "axisPlacement": "auto",
                    "barAlignment": 0,
                    "barWidthFactor": 0.6,
                    "drawStyle": "line",
                    "fillOpacity": 0,
                    "gradientMode": "none",
                    "hideFrom": {"legend": False, "tooltip": False, "viz": False},
                    "insertNulls": False,
                    "lineInterpolation": "linear",
                    "lineWidth": 1,
                    "pointSize": 5,
                    "scaleDistribution": {"type": "linear"},
                    "showPoints": "never",
                    "spanNulls": 300000,
                    "stacking": {"group": "A", "mode": "none"},
                    "thresholdsStyle": {"mode": "off"},
                },
                "mappings": [],
                "min": 0,
                "thresholds": {"mode": "absolute", "steps": [{"color": "green"}]},
                "unit": unit,
            },
            "overrides": [],
        },
        "interval": "1m",
        "options": {
            "legend": {
                "calcs": ["mean", "max", "lastNotNull"],
                "displayMode": "table",
                "placement": legend_placement,
                "showLegend": True,
            },
            "tooltip": {"mode": "multi", "sort": "desc"},
        },
        "targets": targets(queries),
        "title": title,
        "type": "timeseries",
    }


def read_write(provider, counter):
    """Return per-pod read and write queries for a `<prefix>Read<counter>` / `<prefix>Write<counter>` pair."""
    return [
        (event_rate(f"{provider.prefix}Read{counter}"), "read {{pod}}"),
        (event_rate(f"{provider.prefix}Write{counter}"), "write {{pod}}"),
    ]


def average_latency(provider, direction):
    """Return the per-pod average request latency in µs; pods without requests yield no value instead of NaN."""
    time_spent = event_rate(f"{provider.prefix}{direction}Microseconds")
    requests = event_rate(f"{provider.prefix}{direction}RequestsCount")
    return f"{time_spent} / ({requests} > 0)"


def health_panels(p):
    """Return panels that show whether object storage requests succeed and how fast they are."""
    exceptions = [(event_rate(event), f"{legend} buffer {{{{pod}}}}") for event, legend in p.buffer_exceptions]
    error_code = f"sum by (pod) ({rate(f'ClickHouseErrorMetric_{p.error_code}')})"
    exceptions.append((error_code, f"{p.error_code} {{{{pod}}}}"))
    return [
        timeseries(
            "Request errors",
            f"Requests to {p.display_name} that failed with an HTTP error other than throttling, from all "
            "clients (disks, table functions, backups). Includes requests that succeeded on retry.",
            "reqps",
            read_write(p, "RequestsErrors"),
        ),
        timeseries(
            "Throttled requests",
            f"Requests that {p.display_name} rejected with HTTP 429 or 503. Sustained throttling means "
            "ClickHouse sends more requests than the bucket or storage account allows.",
            "reqps",
            read_write(p, "RequestsThrottling"),
        ),
        timeseries(
            "Exceptions",
            f"Exceptions while reading or writing objects (after the SDK's own retries), and how often ClickHouse "
            f"raised the {p.error_code} error code. The error code needs <errors>true</errors> in the "
            "<prometheus> server setting.",
            "ops",
            exceptions,
        ),
        timeseries(
            "Request latency (average)",
            "Time spent waiting for responses divided by the number of requests. Counters only give averages; "
            "query system.blob_storage_log for percentiles.",
            "µs",
            [
                (average_latency(p, "Read"), "read {{pod}}"),
                (average_latency(p, "Write"), "write {{pod}}"),
            ],
        ),
    ]


def load_panels(p):
    """Return panels that show how much work ClickHouse sends to object storage."""
    disk_prefix = f"Disk{p.prefix}"
    by_client = []
    for direction in ("Read", "Write"):
        total = event_rate(f"{p.prefix}{direction}RequestsCount", by=None)
        disk = event_rate(f"{disk_prefix}{direction}RequestsCount", by=None)
        by_client.append((disk, f"disks {direction.lower()}"))
        by_client.append((f"{total} - {disk}", f"other {direction.lower()}"))
    return [
        timeseries(
            "Requests",
            f"Requests to {p.display_name} from all clients (disks, table functions, backups).",
            "reqps",
            read_write(p, "RequestsCount"),
        ),
        timeseries(
            "Requests by client",
            "Requests from object storage disks (MergeTree data) compared to other clients such as table "
            "functions and backups, summed over all server pods.",
            "reqps",
            by_client,
        ),
        timeseries(
            "Throughput",
            f"Bytes read from and written to {p.display_name} by ClickHouse read and write buffers.{p.throughput_note}",
            "Bps",
            [
                (event_rate(f"ReadBufferFrom{p.prefix}Bytes"), "read {{pod}}"),
                (event_rate(f"WriteBufferFrom{p.prefix}Bytes"), "write {{pod}}"),
            ],
        ),
        timeseries(
            "Requests in flight (average)",
            "Average number of concurrent requests: time spent waiting for responses per second of wall-clock "
            "time. Rising concurrency at the same request rate means responses are getting slower.",
            "short",
            [(f"{expr} / 1000000", legend) for expr, legend in read_write(p, "Microseconds")],
        ),
    ]


def operations_panel(p):
    """Return a full-width panel with the request rate of each API operation, summed over all server pods."""
    return timeseries(
        "Requests by API operation",
        f"{p.display_name} API calls per operation from all clients, summed over all server pods. "
        "A high list or metadata call rate usually comes from merges, part loading or server startup.",
        "reqps",
        [(event_rate(f"{p.prefix}{operation}", by=None), operation) for operation in p.operations],
        legend_placement="right",
    )


def section(provider, top):
    """Return a collapsed row with the object storage panels for `provider`, placed at grid row `top`."""
    panels = health_panels(provider) + load_panels(provider)
    for index, panel in enumerate(panels):
        panel["gridPos"] = {
            "h": PANEL_HEIGHT,
            "w": PANEL_WIDTH,
            "x": (index % 2) * PANEL_WIDTH,
            "y": top + 1 + (index // 2) * PANEL_HEIGHT,
        }
    operations = operations_panel(provider)
    operations["gridPos"] = {
        "h": OPERATIONS_PANEL_HEIGHT,
        "w": 2 * PANEL_WIDTH,
        "x": 0,
        "y": top + 1 + (len(panels) + 1) // 2 * PANEL_HEIGHT,
    }
    panels.append(operations)

    for offset, panel in enumerate(panels, start=1):
        panel["id"] = FIRST_PANEL_ID + offset
    return {
        "collapsed": True,
        "gridPos": {"h": 1, "w": 2 * PANEL_WIDTH, "x": 0, "y": top},
        "id": FIRST_PANEL_ID,
        "panels": panels,
        "title": f"Object Storage ({provider.display_name})",
        "type": "row",
    }
