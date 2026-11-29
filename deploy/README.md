# Production deployment

The agent itself speaks HTTP. Terminate TLS at Caddy or Nginx and expose only
the HTTPS port; keep port 8000 on a private network.

## 0. Image

The full-tools image is built by GitHub Actions and pushed to GHCR:

```text
ghcr.io/<github-owner>/rwctf-harness:latest
```

CI enforces a hard limit of **3,000,000,000 uncompressed bytes**
(`docker save`), which is stricter than the compressed registry size.
Pull it directly:

```bash
docker pull ghcr.io/<github-owner>/rwctf-harness:latest
```

Then set:

```bash
export AGENT_IMAGE=ghcr.io/<github-owner>/rwctf-harness:latest
```

For air-gapped platforms, upload the `docker save` archive instead and load it
on the host:

```bash
docker load -i rwctf-harness-<sha>.tar.gz
export AGENT_IMAGE=rwctf-harness:latest
```

The data volume must be writable by UID/GID `10001`:

```bash
mkdir -p data
sudo chown -R 10001:10001 data
```

The GHCR package is **private by default**. Either make it public
(package settings → Change visibility) or give the platform a pull secret:

```bash
# fine-grained PAT with read:packages, used as the registry password
echo "$GHCR_TOKEN" | docker login ghcr.io -u <github-user> --password-stdin
```

## 1. Configure secrets

```bash
cp .env.production.example .env.production
# edit DOMAIN, PLATFORM_SHARED_SECRET, METRICS_TOKEN, model settings
```

Prefer Docker/secret files over inline secrets:

```yaml
# docker-compose.prod.yml overrides
environment:
  PLATFORM_SHARED_SECRET_FILE: /run/secrets/platform_secret
  MODEL_API_KEY_FILE: /run/secrets/model_api_key
secrets:
  platform_secret:
    file: ./secrets/platform_secret
  model_api_key:
    file: ./secrets/model_api_key
```

## 2. TLS with Caddy

```bash
DOMAIN=agent.example.com \
docker compose -f deploy/docker-compose.prod.yml up -d --build
```

Caddy obtains a certificate automatically. The provided Caddyfile hides
`/metrics`; if you need metrics, expose them only to your monitoring network.

## 3. TLS with Nginx

Use `deploy/nginx.conf` as a template:

```bash
sudo cp deploy/nginx.conf /etc/nginx/conf.d/rwctf-agent.conf
sudo nginx -t && sudo systemctl reload nginx
```

The config sets a 1 MB body limit, 120 s proxy timeouts, an edge rate limit,
and restricts `/metrics` to private networks.

## 4. Verify

```bash
curl -fsS https://agent.example.com/healthz
python3 scripts/smoke_contract.py --base-url https://agent.example.com
```

If `AUTH_MODE=bearer`, pass the secret:

```bash
python3 scripts/smoke_contract.py \
  --base-url https://agent.example.com \
  --secret "$PLATFORM_SHARED_SECRET"
```

## 5. Container hardening

`deploy/docker-compose.prod.yml` sets:

- read-only root filesystem
- `cap_drop: ALL`
- `no-new-privileges`
- PID, memory and CPU limits
- writable `/tmp` tmpfs
- read-only `tools.yaml`

The `data/` volume must be writable by the container user.

The production example defaults to `SANDBOX_BACKEND=local` (process groups +
rlimits). To enable the stronger `bwrap` mount/PID/net namespace sandbox, set
`SANDBOX_BACKEND=bwrap` and verify it works inside the hardened container. If
the runtime blocks user namespaces, keep `local` or enable the required
namespace support explicitly. Do not add broad capabilities just to make bwrap
work.

## 6. Observability

- Scrape `GET /metrics` (protect with `METRICS_TOKEN` or network policy).
- Alert on `agent_rate_limited_total`, `agent_auth_failures_total`,
  `agent_errors_total`, `agent_request_latency_ms{quantile="0.95"}`, and
  `agent_turns_total{status="gave_up"}`.
- Ship `data/logs/agent.jsonl` (rotated by `LOG_MAX_BYTES` /
  `LOG_BACKUP_COUNT`).

## 7. Validation before registration

- [ ] `AUTH_MODE=bearer` or `hmac`, strong secret, no `none`
- [ ] HTTPS certificate valid, HTTP redirects to HTTPS
- [ ] `/healthz` returns 200
- [ ] challenge nonce echo works over HTTPS
- [ ] turn returns before `deadline_ms`
- [ ] duplicate `Idempotency-Key` returns the cached response
- [ ] `/metrics` is private or token-protected
- [ ] rate limiting returns 429 under load
- [ ] `data/` and `logs/` rotation/retention configured
- [ ] 1-hour and 5-hour soak tests passed (`scripts/soak.py`)