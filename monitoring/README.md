# Monitoring

## Prometheus

Scrapes the API's `/metrics` and the PostgreSQL and Redis exporters (all in
`docker-compose.yml`). Config in `prometheus/prometheus.yml`. It reaches the API at `api:8000`,
its address inside Compose (`make up`); with the API on the host (`make dev-api`) the API panels
stay empty.

Access at: http://localhost:9090

## Grafana

The datasource and the dashboard are provisioned from `grafana/provisioning/`.

Access at: http://localhost:3001 (user `admin`, password from `GRAFANA_ADMIN_PASSWORD`).

### Starter dashboard

`grafana/provisioning/dashboards/overview.json` has panels for:
- API request rate and latency (p95)
- Active WebSocket connections
- Poll cycles of the API's background pollers
- PostgreSQL: up, active connections and database size
- Redis: up, memory used and connected clients
