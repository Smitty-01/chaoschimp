# ResilienceLab | Instructions for coding agents

Build a Python platform that tests whether a flight service stays useful when an application server disappears. Treat this repository as a design until implementation and tests establish otherwise. The first deliverable is a **local, reproducible experiment** with no cloud credentials.

## Read before editing

1. **Project purpose and scope** defines the learning goal and what counts as success.
2. **Architecture** defines ownership, dependencies and deployment.
3. **Experiment flow** defines the state machine, recovery calculations and worked examples.
4. **Python contracts** defines API payloads, storage and adapters.
5. **Build plan and runbook** sets the implementation order and acceptance tests.

## Working agreement

- Inspect the existing tree and tests first. Preserve user changes. If starting from these docs alone, implement milestone 1 only on the first pass unless the user requests more.
- Use Python 3.12, FastAPI, Pydantic v2, SQLAlchemy 2, Alembic, pytest and Ruff. Use boto3 behind adapters. Write Python for the coordinator and workload. Terraform describes AWS resources. k6 scripts use JavaScript. Prefer a small server-rendered UI.
- Keep evaluation pure and deterministic. Inject a clock and providers. Keep AWS imports and network calls out of module initialization. Unit tests must run offline.
- Default to synthetic data, fake providers and local URLs. Never infer AWS mode from credentials. Never terminate a resource, start a live experiment, provision billable infrastructure or destroy a stack as part of generating code or running default tests.
- Keep the worker separate from the web process. Persist transitions before external effects. A retry must not launch a second experiment.
- Keep thresholds in versioned profiles. Report unavailable observations as unknown. Label simulations and illustrative numbers. Never turn a missing sample into a successful request.
- Do not store credentials, Terraform state, database dumps, raw passenger data or real customer records in Git. Commit a redacted environment example and lock dependencies.
- After each milestone, document how to reproduce it, run focused tests and the existing suite, and report commands actually run, results and remaining gaps. Keep these docs consistent with implementation.

## First prompt for an IDE

> Read AGENTS.md and the five design documents in order. Inspect my workspace. Implement milestone 1 in Python using a deterministic fake clock, fixture data and pytest. Include a small CLI that writes a JSON report. Demonstrate a pass, a failure and an inconclusive run. Run the tests and explain the results. Keep all operations offline and stop before milestone 2.


---

# 01 | Purpose and scope

## The question behind the project

A passenger searches for a flight while one of three application servers disappears. Can they still get a correct answer within a reasonable time? How long does it take for the service to regain its original capacity?

These questions have different answers. Two remaining servers might handle all the traffic immediately, while a replacement takes two minutes to boot. A dashboard showing three healthy instances can also hide an application that returns empty results. ResilienceLab measures both the passenger experience and the infrastructure.

The airline scenario is fictional. Losing one EC2 instance tests a narrower failure than a shared cloud storage incident. A successful run says nothing about surviving a regional outage or a common software defect.

## Who uses it

- A developer runs a repeatable test before changing health checks, startup logic or capacity.
- An SRE compares two runs under the same demand and investigates what delayed recovery.
- A reviewer can replay the evidence offline and verify the verdict without an AWS account.

## What the platform contributes

AWS Fault Injection Service (FIS) executes an approved fault. The platform owns the hypothesis, baseline checks, experiment lifecycle, user-facing probes, recovery analysis, evidence and comparison across revisions. EC2 Auto Scaling replaces instances. The controller observes that process and never creates a replacement to make a test pass.

## First experiment card

| Decision | Initial choice |
|---|---|
| Profile | single-instance-loss-v1 |
| Workload | GET /flights?origin=BOM&destination=DEL against a seeded route |
| Initial capacity | Three healthy application replicas behind one load balancer |
| Fault | Lose exactly one eligible replica, once |
| Demand | 20 scheduled searches per second at a constant arrival rate |
| Baseline | 60 seconds of stable demand before injection |
| Customer objective | Under 1% failed searches across the observation period |
| Latency objective | Successful-search p95 at most 500 ms across that period |
| Recovery objective | Both service and capacity recover within 120 seconds |
| Evidence | Raw probe outcomes, health samples, fault receipt, timeline and a JSON verdict |

These are starter hypotheses chosen for a small lab. Calibrate load against the healthy system before freezing a profile. Version any change and keep previous reports intact.

## Product boundaries

**First release.** Run one profile at a time. Support offline replay, a local replica-loss demonstration and a separately enabled AWS sandbox. Provide run history, status, stop and downloadable evidence. Seed only synthetic flight records. Searching is the measured path.

**Later releases.** Add a transactional booking path, CPU stress, dependency delay and database failover as separate experiments. Each requires its own failure model, safety limits, evidence and hypothesis. A booking test should verify exactly one reservation per idempotency key and no negative seat count, including when responses time out.

**Outside the first release.** Real airline data, payments, production targets, arbitrary shell commands, autonomous repair, cross-region failover and multiple simultaneous faults. Kubernetes and a separate React frontend can wait until the experiment is reproducible.

## What to show in an interview

Present the original hypothesis, a timeline with measured values, one unexpected result, a change you made and the repeat run. Keep the workload, thresholds, instance shape and observation method constant across runs. Include negative results. Compare several repetitions before claiming an improvement. An individual recovery duration is one observation. Mean time to recovery requires multiple comparable recovery events.


---

# 02 | Architecture and ownership

## Separate the observer from the system under test

Run the controller, load generator and evidence store outside the group of machines that may disappear. Otherwise the experiment could remove its own observer. In the first AWS demonstration, run the controller and k6 on the operator workstation with a stable connection. Treat a workstation outage as a measurement gap.

```mermaid
flowchart TD
    UI["Operator dashboard"] --> API["FastAPI control API"]
    API --> DB[("Run ledger")]
    W["Python worker"] <--> DB
    W --> F["AWS FIS"]
    W --> K["k6 load generator"]
    K --> ALB["Application Load Balancer"]
    ALB --> A["AZ A · flight replicas"]
    ALB --> B["AZ B · flight replicas"]
    F --> T["One tagged EC2 instance"]
    T -.-> A
    T -.-> B
    A --> P[("PostgreSQL")]
    B --> P
    W --> H["Target health and ASG APIs"]
    K --> E["Request evidence"]
    H --> E
    E --> V["Python evaluator"]
    V --> DB
    C["CloudWatch alarm"] --> F
```

The dotted paths show alternative placements of the one selected instance. A single Auto Scaling group spans both zones. The diagram shows logical dependencies. The worker collects health observations and feeds the evaluator.

## Component responsibilities

| Component | Owns | Failure behaviour |
|---|---|---|
| Control API | Validate a profile, create a run, expose status and record stop requests | Restart without losing accepted work |
| Worker | Claim runs, check prerequisites, coordinate providers and persist evidence | Resume using the last durable checkpoint |
| Flight API | Search a seeded route and expose health endpoints | Return bounded errors on database failure |
| k6 | Schedule traffic independently of response speed and record outcomes | Flag dropped iterations and missing output |
| Health sampler | Poll target health and group membership every five seconds | Record unknown values and timestamps on errors |
| Evaluator | Convert evidence into metrics and a verdict | Explain missing evidence and every breached objective |
| Dashboard | Read the ledger and render run history, timelines and comparisons | Show stale data and the last update time |
| CloudWatch | Independent stop alarm and additional infrastructure metrics | Block new live runs if the alarm is unhealthy |

## Deployment choices

| Concern | Offline replay | Local integration | AWS sandbox |
|---|---|---|---|
| Clock | Deterministic fixture | Real time | Real time |
| Traffic | Recorded samples | k6 to local proxy | k6 to restricted ALB |
| Flight service | Fixture | Three FastAPI containers | Three EC2 instances across two AZs |
| Fault | Simulated receipt | Stop one named replica in the test harness | Approved FIS template |
| Recovery | Scripted observations | Test harness recreates the replica after a documented delay | Auto Scaling group replaces it |
| Health | Fixture | Proxy health plus replica identity | ELBv2 and Auto Scaling APIs |
| Run ledger | SQLite | SQLite, one worker | SQLite on persistent operator storage for a single operator |
| Flight data | Fixture | PostgreSQL container | Private RDS PostgreSQL lab database |

Local recovery is scripted and cannot validate AWS replacement times. Keep the local harness separate from the web server and avoid giving the server a Docker socket. If deploying multiple workers later, migrate the run ledger to PostgreSQL with transactional claims or implement conditional writes in DynamoDB. Keep the ledger independent of the flight database.

## AWS network and permissions

1. Use one sandbox account and one configured region, for example Mumbai, ap-south-1. Terraform creates a VPC with two zones, public ALB subnets, private application subnets and private database subnets.
2. Limit ALB ingress to the runner's permitted address over HTTPS with a valid certificate. Alternatively run the probes inside the VPC against an internal ALB. The application accepts traffic only from the ALB security group. PostgreSQL accepts traffic only from the application security group.
3. Use an immutable machine image with the app installed, or plan private connectivity for boot dependencies. A private subnet alone cannot fetch packages from the public internet. Account for NAT or endpoint charges when choosing a design.
4. Configure a launch template and a fixed group size of three for the first experiment. Enable load balancer health checks for the group and choose a grace period based on measured startup time. Disable demand scaling for this profile so capacity changes have a clear cause.
5. Give the flight instance role only its required runtime access. The operator uses temporary AWS credentials. Separate the Terraform provisioning role, controller role and FIS execution role. Restrict the controller to the approved template and required read/stop operations. Constrain the FIS role to lab instances through resource tags and account boundaries.
6. Use a single database for the first EC2 test. Record this dependency as a remaining failure point. A later database failover experiment requires a suitable Multi-AZ deployment and its own budget.

## Three distinct health signals

- **Liveness** at /health/live reports whether the process can answer. No dependency calls.
- **Readiness** at /health/ready reports whether this replica finished booting and can accept traffic. Avoid replacing every replica because of a shared database failure. Test the selected health policy explicitly.
- **User probe** calls the real search endpoint and validates its response. It catches errors that return HTTP 200 with the wrong data.

Use request evidence for customer impact and AWS health APIs for capacity timing. CloudWatch graphs can arrive later and provide supporting context. Prometheus and Grafana are optional views once raw evidence is trustworthy.


---

# 03 | Experiment lifecycle and measurement

## What happens when the operator clicks Run

```mermaid
sequenceDiagram
    participant O as Operator
    participant A as Control API
    participant W as Worker
    participant P as Probes
    participant F as Fault provider
    O->>A: Submit profile and idempotency key
    A->>A: Save immutable profile and queued run
    A-->>O: 202 and run ID
    W->>A: Claim through shared ledger
    W->>P: Start constant traffic and health sampling
    P-->>W: Baseline evidence
    alt Baseline unsafe or incomplete
        W->>P: Stop traffic
        W->>A: Record blocked run
    else Checks pass
        W->>F: Start once with saved token
        F-->>W: Provider experiment ID
        W->>P: Continue sampling through recovery
        W->>F: Reconcile status and selected target
        P-->>W: Request outcomes and healthy IDs
        W->>A: Persist evidence and verdict
    end
    O->>A: Read report
```

Worker and API communicate through the run ledger. The worker does not require an HTTP callback to the API. The sequence omits continuous stop checks for readability.

## State transitions

| Phase | Required work and exit condition |
|---|---|
| QUEUED | Store request and immutable profile. Return the run ID immediately. |
| PREFLIGHT | Acquire the environment lock. Check provider mode, identity, target scope, alarm status, traffic destination and available storage. |
| BASELINING | Start probes. Require 60 complete seconds, three healthy IDs and passing service windows. Block before injection on failure. |
| INJECTING | Recheck target scope and cancellation. Commit the token and intent. Call the provider once and persist its ID. |
| OBSERVING | Keep traffic and health sampling active for 180 seconds from the fault anchor. Poll provider status even if the action finishes early. |
| EVALUATING | Flush pending requests, verify sample completeness, compute metrics and record reasons. |
| FINALIZING | Stop the load generator, reconcile live resources, preserve evidence and release the lock only when safe. |
| FINISHED | Expose an immutable report. Include cleanup status separately from the verdict. |

Every exit passes through FINALIZING. A stop request during a live action asks the provider to stop, ends generated load and continues passive health checks. A terminated server cannot be restored by stopping FIS. Record any unresolved provider action or missing capacity as NEEDS_ATTENTION and quarantine that environment until reconciled.

## Before the fault

1. Read the three original healthy target IDs and confirm each belongs to the expected group. Store the IDs in restricted evidence and use aliases in screenshots.
2. Generate one search per iteration. Validate HTTP 200, a parseable body and the seeded flight ID for BOM to DEL. A timeout, wrong route or empty payload counts as a failed search. Disable automatic retries and set a two-second request timeout.
3. Use consecutive ten-second windows. At 20 requests per second, each has 200 scheduled searches. Require complete evidence, error rate below 1% and successful-request p95 at most 500 ms in each baseline window. All six windows must pass.
4. Continue sampling during provider startup. Use the provider's confirmed action start timestamp as t0. For fixtures use the scripted fault time. Store submission time separately. Align timestamps to UTC and record clock uncertainty. If action timing or target identity cannot be established, mark the run inconclusive. Bound the wait for provider start to 60 seconds, then reconcile and request a stop if still active.

## How to calculate the result

Use the half-open interval from t0 inclusive to t0 plus 180 seconds exclusive. Assign requests to a window by their scheduled start time. Allow outstanding requests to settle after the last window. Never silently discard slow responses.

| Measurement | Rule |
|---|---|
| Error rate | Failed completed outcomes including known timeouts divided by attempts with known outcomes. Store as a fraction. |
| p95 | Sort successful durations and take rank ceil(0.95 × count), starting at rank one. No successes means no passing latency result. |
| Customer recovery | Find the last failing ten-second window. Require at least three consecutive passing windows immediately after it. Use the start of that stable stretch as recovery time. If every window passes, record zero observed degradation. |
| Capacity recovery | After confirmed loss, require three healthy in-service targets including a new identity and excluding the lost one for three consecutive five-second samples. Use the first sample in that sequence. |
| Overall recovery | Take the later of customer and capacity recovery. Record when recovery was confirmed separately. |
| Completeness | Expect 3,600 scheduled searches and 36 health samples at offsets 0 through 175 seconds. Track dropped iterations, missing IDs and missing samples explicitly. |

A short loss can occur between health polls. Confirm removal using provider evidence and original versus replacement IDs. If the target did not change, distinguish a confirmed failure to replace from an unverified fault. A service that never stabilizes in a complete observation period fails its recovery objective. If a final failure occurs too late to prove stability, record that the objective was missed when its 120-second deadline has already passed. Do not extrapolate a recovery time.

### Verdict precedence

1. **BLOCKED** when prerequisites fail before a fault is attempted.
2. **ABORTED** when the operator or a safety alarm ends the experiment. Preserve the reason and partial metrics.
3. **INCONCLUSIVE** when a provider error, missing telemetry, dropped traffic or uncertain timing prevents a reliable conclusion. Preserve any observed violations.
4. **FAIL** when evidence is complete and an objective is breached. Exactly 1% errors fails. Exactly 500 ms p95 and exactly 120 seconds recovery pass.
5. **PASS** only when the fault is verified, evidence is complete and every objective holds.

An execution exception belongs in a separate diagnostic field. A completed FIS experiment alone cannot establish a PASS.

## Worked example | Synthetic data

Three replicas A, B and C serve 1,200 successful baseline searches. B disappears at t0. During the next 180 seconds the generator records 3,600 searches, 18 failures and a successful-search p95 of 260 ms.

| Time after injection | Observation |
|---|---|
| 0–10 s | 18 out of 200 searches fail. This window fails. |
| 10–40 s | Three passing windows confirm service recovery starting at 10 s. All later windows pass. |
| 85 s | A, C and new replica D are healthy. |
| 90 and 95 s | Two more healthy observations confirm capacity recovery starting at 85 s. |
| 180 s | Observation ends. The worker flushes outcomes and evaluates the run. |

The overall error rate is 18 ÷ 3,600 = 0.5%. Overall recovery is max(10, 85) = 85 seconds. The result is **PASS** under this profile. Still display the 9% first-window error spike. A product that cannot tolerate that spike needs a separate peak-error objective.

Change only the replacement time to 135 seconds and the verdict becomes **FAIL**. Remove a health sample instead and the verdict becomes **INCONCLUSIVE**. These three fixtures make the first offline acceptance test.


---

# 04 | Python implementation contracts

## Suggested repository layout

| Path | Contents |
|---|---|
| AGENTS.md and docs/ | Design context and working agreement |
| pyproject.toml | Dependencies, CLI entry point, test and lint configuration |
| src/resiliencelab/domain/ | Typed events, objectives, windowing and pure evaluator |
| src/resiliencelab/api/ | FastAPI routes, validation and dashboard templates |
| src/resiliencelab/worker/ | State transitions, lease, reconciliation and cleanup |
| src/resiliencelab/providers/ | Fake, Compose and AWS adapters |
| src/resiliencelab/storage/ | SQLAlchemy models, repositories and migrations |
| src/flight_api/ | Independent FastAPI workload, PostgreSQL queries and seed data |
| profiles/ | Reviewed, versioned experiment definitions |
| load/ | k6 search script and raw result parser |
| infra/ | Docker Compose and Terraform modules for the sandbox |
| tests/ | Unit, contract, integration and explicitly enabled sandbox tests |
| artifacts/ | Ignored run folders containing evidence and reports |

Start with the domain, fixtures and CLI. Add packages only as their milestone begins.

## Control API

Bind to loopback for the single-user MVP. Require authentication, authorization, CSRF protection for cookie sessions and TLS before any remote exposure. Keep cloud mode disabled in browser-triggered runs until a protected operator workflow exists.

| Method and route | Behaviour |
|---|---|
| GET /profiles | Return approved profile names, versions and objective summaries |
| POST /runs | Validate input, persist and return 202 with run ID and status URL |
| GET /runs | List recent runs with mode, revision, date and verdict |
| GET /runs/{run_id} | Return phase, last heartbeat, current metrics and cleanup status |
| GET /runs/{run_id}/events | Return ordered events after an optional sequence number |
| POST /runs/{run_id}/stop | Persist a stop request. Repeated calls are safe. |
| GET /runs/{run_id}/report | Return final JSON or 409 while evaluation is pending |

Example POST /runs with header `Idempotency-Key: demo-001`

```json
{
  "profile": "single-instance-loss-v1",
  "mode": "replay",
  "fixture": "pass"
}
```

```json
{
  "run_id": "run_001",
  "phase": "QUEUED",
  "status_url": "/runs/run_001"
}
```

Allowed modes are replay, local and aws. A fixture is required only in replay mode. Forbid unknown fields. Resolve target identifiers, template IDs, allowed hosts and thresholds from trusted server configuration. Reject arbitrary URLs, commands, cloud resource IDs and credentials in requests. Map the same key and normalized body to the original run. Return 409 for key reuse with a different body or a conflicting active run, 422 for invalid input and 404 for an unknown run.

## Flight API

GET /flights?origin=BOM&destination=DEL returns a deterministic result for the seeded route.

```json
{"flights":[{"id":"LAB101","origin":"BOM","destination":"DEL","available_seats":42}]}
```

Make origin and destination uppercase three-letter codes. Use parameterized queries, connection limits and explicit timeouts. Return a valid empty list for an unseeded route. The specific probe for LAB101 must treat an empty list as a failure. Keep passenger identities out of this service.

## Interfaces to implement

```python
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

@dataclass(frozen=True)
class HealthSample:
    at: datetime
    healthy_ids: frozenset[str] | None

@dataclass(frozen=True)
class Probe:
    request_id: str
    scheduled_at: datetime
    elapsed_ms: float | None
    result: str  # ok, timeout, http_error, invalid_body, missing

class FaultProvider(Protocol):
    def preflight(self, profile: str) -> list[str]: ...
    def start(self, profile: str, token: str) -> str: ...
    def describe(self, external_id: str) -> dict: ...
    def stop(self, external_id: str) -> None: ...

class HealthProvider(Protocol):
    def sample(self) -> HealthSample: ...

class LoadProvider(Protocol):
    def start(self, run_id: str, profile: str) -> None: ...
    def stop(self, run_id: str) -> None: ...
    def read(self, run_id: str) -> list[Probe]: ...
```

Use timezone-aware UTC for persisted timestamps and a monotonic clock for local deadlines. Validate provider responses into typed domain events at the adapter boundary. A health sample with an empty set means zero healthy targets. None means the measurement failed. Keep boto3 calls in the worker with bounded timeouts. Do not block the FastAPI event loop on an experiment.

## Persistence and restart behaviour

| Record | Required fields and constraints |
|---|---|
| runs | ID, unique request key, body digest, environment, mode, profile snapshot, Git SHA, phase, verdict, stop flag, heartbeat, created/finished times |
| environment_leases | Unique environment, owner run, expiry, fencing version and quarantine flag |
| actions | Unique run and action ordinal, durable provider token, external ID, target alias, timestamps and last status |
| events | Unique run and sequence number, timestamp, event type and sanitized payload |
| evidence | Run ID, file path, schema version, checksum, item count and collection errors |
| reports | Unique run ID, evaluation version, objectives, actuals, reasons and cleanup status |

Commit the action intent and stable token before the AWS request. Pass the token as boto3 clientToken with the pinned experimentTemplateId. A worker that crashes after submission must reconcile the same action and token. Never mint a second token to resolve an ambiguous result. A stale lease requires inspection of existing actions before another worker can inject. Reject writes from a worker whose lease version has expired.

Keep probes and health samples in append-only JSON Lines files per run. Write the final report atomically. Store only relative paths beneath the artifact root. Mark partial files explicitly. Keep raw identifiers private and sanitize exported bundles.

## Illustrative report excerpt

```json
{
  "schema_version": 1,
  "run_id": "run_001",
  "mode": "replay",
  "profile": "single-instance-loss-v1",
  "verdict": "PASS",
  "fault_verified": true,
  "scheduled": 3600,
  "failed": 18,
  "missing": 0,
  "error_rate": 0.005,
  "p95_ms": 260,
  "service_recovery_s": 10,
  "capacity_recovery_s": 85,
  "recovery_s": 85,
  "reasons": [],
  "cleanup": "COMPLETE"
}
```

A complete report also includes observation boundaries, profile digest, provider status, evidence references, per-window summaries and diagnostic warnings. Use null for unknown durations with an explicit reason. Keep the original evidence so the same run can be reevaluated after a calculation bug is fixed.


---

# 05 | Build plan and operator runbook

## Milestone 1 — Offline evaluator

Implement a small Python package and CLI. Generate deterministic probe and health fixtures from the worked example. Use three original target IDs and one replacement. Make each successful search take 260 ms in the simplest fixture. Represent the 18 errors as known HTTP failures in the first window. Write a report to a caller-selected output directory.

Proposed command interface once implemented

```bash
python -m resiliencelab replay --fixture pass --out artifacts/pass
python -m resiliencelab replay --fixture slow-replacement --out artifacts/fail
python -m resiliencelab replay --fixture missing-health --out artifacts/unknown
python -m pytest -q
ruff check .
```

**Done when** replaying identical inputs yields identical metrics and verdicts without credentials, Docker or network access. Include tests for the following cases.

| Fixture | Expected decision |
|---|---|
| Worked example | PASS at 85 seconds |
| Replacement first healthy at 135 seconds | FAIL even with fast searches |
| Missing health sample | INCONCLUSIVE |
| 36 failures in 3,600 searches | FAIL at exactly 1% |
| 120-second recovery, 500 ms p95, all other checks healthy | PASS |
| No visible customer degradation with confirmed target loss | Customer recovery 0 seconds |
| No fault confirmation despite healthy metrics | INCONCLUSIVE |
| Failed baseline | BLOCKED and zero provider starts |
| Operator stop | ABORTED and partial results retained |

## Milestone 2 — Local application

Create the seeded PostgreSQL schema and flight API. Use Docker Compose with three explicitly named replicas behind HAProxy or another health-aware proxy. Add a separate k6 process with a constant-arrival-rate scenario, one search per iteration and sufficient virtual users. Emit one final outcome per request with a unique ID. Reconcile outcomes with scheduled demand and dropped iteration counts.

**Done when** a correct search, an empty response, a dependency timeout and a failed readiness check can be distinguished. Demonstrate a healthy 60-second baseline before adding a fault. Verify that the proxy discovers a recreated container even if its IP changes.

## Milestone 3 — Controller and worker

Implement the run ledger, state machine, stop path and first API routes. Start with fake providers. Add a local adapter through a narrowly scoped test harness that can stop and recreate only a named lab replica. Log the artificial replacement delay. Reuse the offline evaluator.

**Done when** duplicate submissions create one action, restarting the worker does not repeat a fault, stop works during baseline and observation, and the resulting local evidence can be replayed offline. Test the crash window between provider acceptance and saving its response.

## Milestone 4 — AWS sandbox

Provision the network, load balancer, launch template, group, database, roles, alarms and a reviewed FIS template through Terraform. Separate infrastructure creation from experiment execution. Validate formatting, configuration and the proposed plan before provisioning. First run a read-only preflight.

### Live readiness checklist

- Verify caller identity, account, region, approved template ID and expected group against a local allowlist. Refuse a mismatched environment.
- Require propagated instance tags such as Project=ResilienceLab, Environment=sandbox and ChaosEligible=true. Compare the eligible set with the three healthy group members. Block extra matches, no matches, unexpected IDs and concurrent deployments.
- Pin a reviewed FIS template with one aws:ec2:terminate-instances action, an aws:ec2:instance target and COUNT(1). This randomly chooses one matching resource. Record the actual target through provider evidence or correlated AWS events. Do not promise a particular target.
- Inspect the template and its role before use. Reject additional actions, broader filters and missing alarm references. Use a role that can affect only disposable tagged instances. Keep the controller, database and load generator outside the eligible set.
- Configure a CloudWatch stop condition, for example healthy target count below two. Ensure the alarm is OK and receiving data. Also stop locally if fewer than two targets remain or probe failures exceed 10% in a complete ten-second window. Alarm evaluation can lag. A completed termination is irreversible.
- Verify the group can launch a replacement, the image boots without manual steps, quota is available and no valuable state exists on instance disks.
- Review expected costs for EC2, ALB, RDS, networking, FIS, logs and storage. Set billing alerts and an expiry reminder. Alerts do not cap spending. Keep live execution an explicit operator action.

**Done when** the report identifies the lost replica and its replacement, confirms observed recovery, accounts for all requests and records any missing telemetry. A failed hypothesis is a valid result.

### If something goes wrong

| Symptom | Response |
|---|---|
| Fault request times out | Keep the lease, reconcile using the saved token and provider records, and prevent a second injection |
| Replacement never becomes healthy | Stop traffic, review scaling activity, image startup logs and target health reasons |
| Healthy target count falls below two | Request stop, halt load and verify remaining capacity before releasing the environment |
| Worker disappears | Check the experiment directly in FIS, stop any active work if required and reconcile the ledger |
| Metrics disappear | Mark evidence incomplete, end unsafe work and investigate the collector |
| Database becomes unavailable | Halt the run and diagnose the shared dependency separately |

### Cleanup

Stop the generator and confirm that no experiment remains active. Verify the expected healthy capacity or leave a visible incident record. Export sanitized evidence before removing infrastructure. For a temporary lab, review the Terraform destroy plan for the dedicated workspace and remove only the intended lab stack after operator approval. Check for retained snapshots, NAT gateways, public IPs, volumes and log groups. Preserve the evidence and any shared state backend.

## Milestone 5 — Dashboard and portfolio

Build a run list, a single-run timeline and a comparison page with server-rendered FastAPI templates. Show service recovery and capacity recovery separately. Mark the fault timestamp, last good sample, peak error window and telemetry gaps. Use status text alongside colour. Add a download link for sanitized JSON.

Run offline replay and contract tests in GitHub Actions on each change. Keep real experiments behind a separate manually triggered sandbox workflow. Block promotion when an explicitly required test fails or has insufficient evidence. Never give untrusted pull requests live credentials.

**Portfolio demonstration**

1. Show a healthy search and state your hypothesis.
2. Replay a failed run. Point to the exact window or target transition responsible.
3. Explain one change, such as prebuilding the application image to shorten startup.
4. Compare repeated matched trials. Report sample count, individual recovery times and error rates.
5. State which failure modes remain untested. Distinguish replay, local and AWS results in the README and résumé.

## Official implementation references

- [AWS FIS actions](https://docs.aws.amazon.com/fis/latest/userguide/fis-actions-reference.html)
- [FIS target selection](https://docs.aws.amazon.com/fis/latest/userguide/targets.html)
- [FIS stop conditions](https://docs.aws.amazon.com/fis/latest/userguide/stop-conditions.html)
- [Boto3 start_experiment](https://docs.aws.amazon.com/boto3/latest/reference/services/fis/client/start_experiment.html)
- [EC2 Auto Scaling health checks](https://docs.aws.amazon.com/autoscaling/ec2/userguide/health-checks-overview.html)
- [k6 constant arrival rate](https://grafana.com/docs/k6/latest/using-k6/scenarios/executors/constant-arrival-rate/)
