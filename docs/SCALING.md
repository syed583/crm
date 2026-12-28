# Growing past one server: what is ready, what is not

Today the CRM runs on one Windows server (waitress behind Caddy). That is the right size for now. This page says what is already
built for a second server, and what has to change first, so nobody has to find out the hard way.

## Already ready
- Sign-in sessions live in the database, not in the server's memory (any server can read them).
- `/healthz/` answers ok only when the database answers: a load balancer or Caddy can use it to skip a sick server.
- Money actions take a lock and re-read the request (`core/locks.py`): two people or two clicks cannot both approve one request.
- Outside services (RameePay, X-Link, Sumsub) have a pause switch after repeated failures (`core/breaker.py`).
- Redis can be used as the shared memory: put `CRM_REDIS_URL=redis://127.0.0.1:6379/1` in `.env`, run `pip install redis`, restart.
  Off until you do. The one-time keys on deposit pages then work across servers.
- Traces: `OTEL_EXPORTER_OTLP_ENDPOINT` in `.env` plus `pip install opentelemetry-sdk opentelemetry-exporter-otlp-proto-http opentelemetry-instrumentation-django`.

## Not ready (each needs work before a second web server)
1. **The lock files** (`.locks`, `.copier.lock`) work on one computer only. Two servers would each think they hold the lock.
   They must become database locks (PostgreSQL advisory locks) first. This is the main job.
2. **The scheduler** inside the web server (`core/scheduler.py`) and `run_jobs` must run on exactly one machine.
3. **Uploaded documents** live in the local `media` folder. They need a shared disk or object storage.
4. **MT5 Manager connection**: every server opens its own; check the MT5 licence and connection limits first.
5. **The speed numbers on the admin start page** are per server process.

## When the time comes: Caddy in front of two servers
```
stox50.ai {
	encode zstd gzip
	reverse_proxy 10.0.0.11:8000 10.0.0.12:8000 {
		lb_policy least_conn
		health_uri /healthz/
		health_interval 10s
		fail_duration 30s
	}
}
```
(Both servers must list `stox50.ai` in `CRM_ALLOWED_HOSTS`; Caddy sends that name.)
