# ClickHouse Cloud Prometheus/Grafana mix-in

Pre-configured Grafana dashboard for monitoring ClickHouse Cloud services via the ClickHouse Cloud
[Prometheus API endpoint](https://clickhouse.com/docs/integrations/prometheus).

It also supports
[native ClickHouse Prometheus exporter](https://clickhouse.com/docs/operations/server-configuration-parameters/settings#prometheus).

## Links
- Dashboard in [Grafana dashboards marketplace](https://grafana.com/grafana/dashboards/23415-prom-exporter-instance-dashboard-v2/)
- Getting started guide in our [blog post](https://clickhouse.com/blog/monitor-with-new-prometheus-grafana-mix-in)

## BYOC Dashboard

The BYOC (Bring Your Own Cloud) & Private (self-hosted enterprise ClickHouse) dashboards are automatically generated from `dashboard.json` via GitHub Actions whenever changes are pushed to either `dashboard.json` or the converter scripts.

The CI workflow will:
- Convert `dashboard.json` to `dashboard_byoc.json` & `dashboard_private.json`
- Automatically commit and push the generated file back to the repository
- Upload the generated dashboard as a workflow artifact for download

To manually generate the BYOC dashboard locally, run:

```shell
python3 .github/scripts/convert.py dashboard.json dashboard_byoc.json
```

### Private object storage variants

ClickHouse reports S3-compatible object storage and Azure Blob Storage with different metrics, so the Private
dashboard comes in two variants. The converter appends the collapsed "Object Storage" row from
`blob_storage/s3.json` or `blob_storage/azure.json`, depending on `BLOB_STORAGE`. Apart from that row, the variants
differ only in the page cache hit rate panel, which counts Azure reads in the Azure variant.

To change the row, edit the snippet (for example, export a row from Grafana). Keep grid positions relative to the
top of the row: the row at `y: 0`, its panels from `y: 1`. The converter moves the row below the other panels.

| File | Object storage | Generated with |
|------|----------------|----------------|
| `dashboard_private.json` | S3-compatible (default) | `BLOB_STORAGE=s3` |
| `dashboard_private_azure.json` | Azure Blob Storage | `BLOB_STORAGE=azure` |

The Azure request, error, throttling and latency panels need ClickHouse 25.8 or later. Azure write throughput is
reported only by versions newer than 26.12. The exceptions panel uses `ClickHouseErrorMetric_*`, which the server
exports when `<errors>true</errors>` is set in the `<prometheus>` server setting.

To manually generate the Private dashboards locally, run:

```shell
BLOB_STORAGE=s3 python3 .github/scripts/convert_private.py dashboard.json dashboard_private.json
BLOB_STORAGE=azure python3 .github/scripts/convert_private.py dashboard.json dashboard_private_azure.json
```

To test the Private converter, run:

```shell
uvx pytest -q
```
