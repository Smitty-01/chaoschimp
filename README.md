# ResilienceLab

## Milestone 5 | Dashboard, CI & Portfolio

### Server-rendered dashboard (loopback only)

Start the API and worker locally to browse run history, inspect single-run timelines (separate service vs. capacity recovery, fault timestamp `t0`, last good sample, peak error window, telemetry gaps, and status text alongside colour badges), compare runs, and download sanitized JSON reports (`GET /runs/{run_id}/report/sanitized`). Browser-triggered runs allow safe `replay` fixtures only; `aws` mode stays disabled unless explicitly opted in.

```powershell
.venv\Scripts\python -m uvicorn resiliencelab.api:create_app --factory --host 127.0.0.1 --port 8011
# Open http://127.0.0.1:8011/dashboard
.venv\Scripts\python -m resiliencelab.worker --once
```

### Continuous integration

- [Offline CI](.github/workflows/ci.yml) runs `ruff check .`, `ruff format --check`, `pytest -q`, offline CLI replay (`pass`, `slow-replacement`, `missing-health`), `cfn-lint`, and mock-provider `terraform test` on every push and pull request with zero cloud credentials.
- [Manual Sandbox Preflight](.github/workflows/sandbox.yml) runs only on `workflow_dispatch` with explicit confirmation (`RUN_SANDBOX_PREFLIGHT`) inside a protected `aws-sandbox` environment.

### Portfolio Evidence & Results (Replay vs. Local vs. AWS)

1. **Hypothesis & healthy baseline:** Under `single-instance-loss-v1` (3 replicas) and `two-instance-loss-v1` (2 replicas), losing one replica under constant `20 req/s` `BOM→DEL` searches should stay below `1%` errors, `<= 500 ms` p95, and recover within `120 s`. Healthy baselines passed across offline replay (`1,200/1,200`), local Docker (`1,200/1,200`, `4.55–4.57 ms` p95), and live Mumbai HTTPS ALB (`1,200/1,200`, `12.04–12.21 ms` p95).
2. **Failed / aborted runs & exact causes:**
   - *Offline `slow-replacement`:* Fails (`FAIL`) when replacement health arrives at `135 s` (> `120 s` deadline), even with `260 ms` search latency.
   - *Local Docker `run_7ae1d60da5634500938df43aafb1c492`:* Safety-aborted (`ABORTED`) after `24/200` (`12%`) requests timed out in `[0, 10 s)` while HAProxy waited on its `1 s` Layer 4 check timeout.
   - *Live AWS `run_eb52a9d297804333b568da8a9609ae3f`:* Safety-aborted (`ABORTED`) after `97/200` (`48.5%`) requests failed in `[0, 10 s)` and `13/53` in `[10, 20 s)` (`p95 = 16.26 ms` on successes to surviving replica). Because AWS ALB target health checks cannot run faster than `interval = 5 s, unhealthy_threshold = 2`, ungraceful EC2 termination leaves the dead replica in rotation for ~11 s (~50% of 2-replica traffic).
3. **Configuration change & repeat trial:** In local Docker, reducing HAProxy `/health/ready` check interval from `1 s` to `250 ms` and disabling connection retries eliminated the timeout spike. Repeat run `run_ea15b234acfc4b558977a5670d6ba4b2` passed (`3,600/3,600` searches, `0` drops, `3.85 ms` p95, `0 s` service degradation, capacity confirmed at `30 s` with a scripted `15 s` container recreation delay).
4. **Cross-mode comparison (single-trial observations, not statistical MTTR):**

| Environment | Run / Fixture | Verdict | Error Rate | p95 | Service / Capacity Recovery | Notes |
|---|---|---|---|---|---|---|
| Offline Replay | `pass` | `PASS` | `0.50%` (18/3,600) | `260 ms` | `10 s` / `85 s` (conf. `95 s`) | Deterministic synthetic fixture |
| Local Docker | `run_7ae1d60da5634500938df43aafb1c492` | `ABORTED` | `12.0%` in `[0, 10 s)` | — | Safety stop triggered | `1 s` HAProxy check + retries |
| Local Docker | `run_ea15b234acfc4b558977a5670d6ba4b2` | `PASS` | `0.00%` (0/3,600) | `3.85 ms` | `0 s` / `20 s` (conf. `30 s`) | `250 ms` check; scripted `15 s` delay |
| Live AWS (`ap-south-1`) | `run_eb52a9d297804333b568da8a9609ae3f` | `ABORTED` | `48.5%` in `[0, 10 s)` | `16.26 ms` | Aborted on `>10%` spike | ALB `5 s × 2` eviction lag; ASG launched replacement at `+40 s` |

5. **Untested failure modes & boundaries:** Multi-replica simultaneous loss, Multi-AZ RDS database failover, full Availability Zone outage, transactional booking idempotency under timeouts, CPU/network delay injection, cross-region failover, and multi-trial mean time to recovery (MTTR) remain outside this first release.

## Milestone 4 | AWS sandbox (completed)

Built private Flight AMI **`ami-064ef06d4d3636d9c`** via the [temporary AMI builder](infra/builder/README.md), validated the two-instance Mumbai sandbox (`infra/aws`) via `resiliencelab.preflight`, executed live FIS experiment `run_eb52a9d297804333b568da8a9609ae3f`, replayed evidence offline via `python -S -m resiliencelab.evidence`, and destroyed all 25 provisioned AWS resources. See [infra/aws/README.md](infra/aws/README.md) for the runbook and offline rehearsal commands:

```powershell
python -m resiliencelab.sandbox_replay --out artifacts/aws-example
python -m resiliencelab.evidence artifacts/aws-example
```

## Milestone 3 | Controller and worker

The operator runs two Python 3.12 processes from the same checkout. FastAPI queues requests and serves reports. A single worker claims runs from an independent SQLite ledger. Only the explicitly enabled local worker invokes Docker. The web process has no Docker adapter or socket mount. Use a trusted workstation and bind only to loopback. The API has no user authentication.

### Set up and test in PowerShell

```powershell
uv venv --python 3.12 .venv
uv pip install -r requirements-control.txt
docker build -f Dockerfile.control -t resiliencelab:control .
docker run --rm --network none -v "${PWD}:/lab" resiliencelab:control python -m pytest -q
docker run --rm --network none -v "${PWD}:/lab" resiliencelab:control ruff check .
```

The tests use temporary ledgers, fixtures and mocked container responses. They cannot reach Docker or AWS. The first builds and dependency installation require downloads. Once installed, replay works offline.

Start the API in one terminal and keep it running. The schema initializes on startup through a versioned Alembic migration.

```powershell
.venv\Scripts\python -m uvicorn resiliencelab.api:create_app --factory --host 127.0.0.1 --port 8011
```

In another terminal, submit a simulated experiment and run the replay worker once.

```powershell
$base = 'http://127.0.0.1:8011'
$key = [guid]::NewGuid().ToString()
$headers = @{'Idempotency-Key'=$key}
$body = @{profile='single-instance-loss-v1'; mode='replay'; fixture='pass'} | ConvertTo-Json
$run = Invoke-RestMethod "$base/runs" -Method Post -Headers $headers -ContentType application/json -Body $body
.venv\Scripts\python -m resiliencelab.worker --once
Invoke-RestMethod "$base$($run.status_url)/report"
```

Reuse the key and body to retrieve the same run. A changed request with that key or another active run returns 409. The API rejects arbitrary targets, commands, URLs and AWS mode. A fixture is required for replay and forbidden in local mode. Omit --once to keep polling.

### Explicit local loss experiment

Use only the disposable Compose project in this checkout. The following commands start the lab, submit a new run and enable the worker to stop the verified flight-b container once. A local request stays queued until a worker starts with --local.

```powershell
docker compose build flight-a
docker compose up -d --wait
$base = 'http://127.0.0.1:8011'
$headers = @{'Idempotency-Key'=[guid]::NewGuid().ToString()}
$body = @{profile='single-instance-loss-v1'; mode='local'} | ConvertTo-Json
$run = Invoke-RestMethod "$base/runs" -Method Post -Headers $headers -ContentType application/json -Body $body
.venv\Scripts\python -m resiliencelab.worker --local --once
```

Use a separate terminal during the run to monitor or stop it.

```powershell
$base = 'http://127.0.0.1:8011'
$latest = (Invoke-RestMethod "$base/runs")[0]
$url = "$base$($latest.status_url)"
Invoke-RestMethod $url
Invoke-RestMethod "$url/events?after=0"
# To request cancellation, uncomment this line.
# Invoke-RestMethod "$url/stop" -Method Post
```

The service also exposes GET /profiles, GET /runs and GET /runs/{id}/report. Reports return 409 until finalization. Stop is idempotent. A baseline stop prevents injection. An observation stop ends load and brings forward the scripted replacement when needed. Wait for FINISHED and check cleanup before shutting down the lab.

### Timing, safety and replay

1. k6 schedules 20 searches per second through the proxy and samples membership every second. The worker checks all six baseline windows and 12 health slots. Traffic continues while the final scheduled requests settle and the worker rechecks scope.
2. SQLite records the token and original container identity before Docker stops flight-b. Docker's FinishedAt anchors the 180-second observation. After a scripted 15-second delay the harness recreates only flight-b. Replacement time includes startup and health-check delay.
3. The evaluator uses the first scheduled search at or after loss and the first available scheduled health slot at or after loss, then every fifth slot. Normalized files use relative slots aligned to the anchor. The raw k6 file retains original timestamps. Health alignment has up to one second of uncertainty. Incomplete telemetry cannot pass. Fewer than two healthy replicas or more than 10% errors in a complete ten-second window aborts the local experiment.
4. Each run stores probes.jsonl, health.jsonl, fault.json and report.json under artifacts/control/RUN_ID. Keep these private. Raw k6 evidence is in artifacts/local/RUN_ID.jsonl. Recompute the verdict using just Python and the four files. Existing report checksums are verified before evaluation.

```powershell
Invoke-RestMethod "$base$($run.status_url)/report"
python -m resiliencelab.evidence "artifacts/control/$($run.run_id)"
docker compose down
```

The ledger lives in artifacts/control/ledger.sqlite. Restart a crashed worker with the same mode and directory. The replacement waits for the 90-second lease to expire. A continuously polling worker retries automatically. A one-shot invocation exits if the lease is busy. An interrupted injection is reconciled by inspecting the saved identity. An ambiguous outcome never triggers a second injection. NEEDS_ATTENTION quarantines the environment. Inspect the run, generator and replica health before manual reconciliation. There is no automatic quarantine reset.

## Milestone 2 | Local flight service

Run in PowerShell from the repository root with Docker Desktop in Linux container mode. Build the shared image first. Wait for the proxy to start before running traffic.

```powershell
docker compose build flight-a
docker compose up -d --wait
Invoke-RestMethod 'http://127.0.0.1:8080/flights?origin=BOM&destination=DEL'
docker compose run --rm k6
```

k6 prints a unique evidence filename under /artifacts. On the host this maps to artifacts/local. Substitute that filename below. The parser writes a sibling .report.json and exits nonzero on incomplete or unhealthy evidence. Use --out with a fresh path when reevaluating a previous run.

```powershell
python -m load.baseline artifacts/local/<filename>.jsonl
docker run --rm --network none --user 0 -v "${PWD}:/lab" resiliencelab:local python -m pytest -q tests/test_flight.py tests/test_local.py
docker run --rm --network none --user 0 -v "${PWD}:/lab" resiliencelab:local ruff check .
```

### Request path and evidence

- HAProxy listens on loopback port 8080 and round-robins searches across flight-a, flight-b and flight-c. It resolves their names through Docker DNS and polls /health/ready every 250 ms. /health/live only checks that the process responds.
- Each FastAPI process uses a four-connection SQLAlchemy pool and PostgreSQL statement timeout of 750 ms. Readiness tracks startup independently of the shared database. An unseeded route returns an empty list. The BOM to DEL probe requires LAB101.
- k6 runs separate search and health schedules. It records a unique slot per search, start time, actual dispatch time, elapsed duration, outcome and responding container ID. Each five-second health point records HAProxy's healthy server aliases. Raw points stay in JSON Lines. The parser reuses the Python evaluator for six ten-second windows at 20 searches/s and 12 health polls.
- Each stream uses its own scheduled offsets. The parser records their start skew and blocks at one request interval (50 ms) or more. Drops block the run because k6 iteration numbers alone cannot reconstruct skipped slots. A baseline pass measures healthy operation only.

### Local integration checks

After a passing baseline, with k6 stopped, run the following against this disposable stack only. The check briefly locks the synthetic table to verify a 504 response and recovery. It also checks the seeded and empty routes and all three replica IDs.

```powershell
Get-Content -Raw infra/check_local.py | docker compose exec -T flight-a python -
docker compose up -d --no-deps --force-recreate --wait flight-b
Start-Sleep 4
Get-Content -Raw infra/check_local.py | docker compose exec -T flight-a python -
docker compose down
```

Docker may reuse a container IP. For the changed-IP check, reserve flight-b's previous frontend address with a temporary idle container after disconnecting flight-b, then recreate flight-b. Compare the addresses with docker inspect and check the new X-Replica value through the existing proxy. Release the temporary container afterward.

The PostgreSQL service uses trust authentication on the isolated storage network with no published port. Its in-memory data resets on shutdown. This is a local synthetic lab only. k6 runs as container root with all capabilities dropped for Windows bind-mount compatibility. Its only writable host mount is artifacts/local.

## Milestone 1 | Offline replay

Milestone 1 replays synthetic BOM to DEL flight searches offline. It never sends traffic or changes a server. A verdict describes the fixture only.

## Run from PowerShell

The first build downloads Python 3.12 and pinned development tools. The container mounts the checkout at /lab. Subsequent tests and replays run with networking disabled.

```powershell
docker build -t resiliencelab:m1 .
docker run --rm --network none -v "${PWD}:/lab" resiliencelab:m1 python -m pytest -q tests/test_replay.py
docker run --rm --network none -v "${PWD}:/lab" resiliencelab:m1 ruff check .
docker run --rm --network none -v "${PWD}:/lab" resiliencelab:m1 python -m resiliencelab replay --fixture pass --out artifacts/demo
```

With Python 3.12 installed, replay also works directly from the checkout using only the standard library. Choose fresh output directories to preserve prior evidence.

```powershell
python -m resiliencelab replay --fixture pass --out artifacts/example-pass
python -m resiliencelab replay --fixture slow-replacement --out artifacts/example-fail
python -m resiliencelab replay --fixture missing-health --out artifacts/example-unknown
python -m resiliencelab replay --help
```

A successful CLI invocation writes a verdict even when the hypothesis fails. Inspect report.json for the decision, reasons, profile digest, observation boundaries and time windows. The adjacent probes.jsonl, health.jsonl and fault.json preserve synthetic evidence. Aborted streams have a .partial suffix. A null recovery means it could not be established.

## How replay works

1. In resiliencelab/fixtures.py an injected UTC clock schedules one search every 50 ms. Six complete ten-second baseline windows and healthy A, B and C are required before the fake provider can record loss of B.
2. In resiliencelab/domain.py the immutable single-instance-loss-v1 profile defines the thresholds. The pure evaluator groups attempts by scheduled start in [0, 180) seconds. It checks all 3,600 slots and 36 health polls. Known failures count toward error rate. Only successful durations contribute to nearest-rank p95.
3. The final failing window must be followed by at least three passing windows. Capacity requires A, C and the same replacement at three consecutive five-second polls. Overall recovery uses the later recovery start. Confirmation times record when the required evidence became available.
4. In resiliencelab/__main__.py the CLI writes evidence and atomically publishes report.json. The fixture name identifies a reproducible scenario. Each output folder preserves one execution.

The worked example has 18 HTTP failures in the first 200 searches (9%) but only 0.5% overall. Service recovers at 10 s. Replacement D appears at 85 s and is confirmed at 95 s. Moving D to 135 s breaches the 120 s objective. Omitting the 90 s poll leaves capacity uncertain.
