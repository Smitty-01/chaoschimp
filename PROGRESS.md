# ResilienceLab progress

## Milestone 5 completed | 2026-12-16

- Built the server-rendered FastAPI dashboard in [resiliencelab/dashboard.py](resiliencelab/dashboard.py) and wired routes into [resiliencelab/api.py](resiliencelab/api.py): run list + offline replay launcher (`GET /`, `GET /dashboard`, `POST /dashboard/replay`), single-run timeline (`GET /dashboard/runs/{run_id}` showing separate service vs. capacity recovery, fault timestamp `t0`, last good sample, peak error window, telemetry gaps, 5 s health strip, ordered events, and status text alongside colour), run comparison (`GET /dashboard/compare` with sample count and mode/profile mismatch warning), and sanitized JSON export (`GET /runs/{run_id}/report/sanitized` scrubbing raw instance/container IDs).
- Added [Offline CI](.github/workflows/ci.yml) (`ruff`, `pytest`, offline CLI replay gate, `cfn-lint`, and offline Terraform validation/tests) and [Manual Sandbox Preflight](.github/workflows/sandbox.yml) (`workflow_dispatch` only inside protected `aws-sandbox` environment).
- Updated [README.md](README.md) with dashboard usage, CI details, and the 5-part portfolio comparison across offline replay, local Docker, and live Mumbai AWS runs, explicitly noting untested failure modes.
- Added 3 dashboard/sanitization tests in [tests/test_dashboard.py](tests/test_dashboard.py). Ran `.venv\Scripts\python.exe -m pytest -q`, `ruff check .`, and `ruff format --check resiliencelab tests load`.

## Milestone 4 completed | 2026-12-16

### Live AWS sandbox provisioning, FIS experiment & teardown (`ap-south-1`)

- Generated local `flights.test` CA/leaf TLS certs (`artifacts/tls/`) and imported the cert (`990d9465-092e-4d30-94c9-f8bf45f0272b`) into Mumbai ACM. Deployed [infra/bootstrap/sandbox-permissions.json](infra/bootstrap/sandbox-permissions.json) (`resiliencelab-operator` + `ResilienceLabSandboxDeploy`).
- Applied [infra/aws/main.tf](infra/aws/main.tf) (`25` resources) with `ami_id = ami-064ef06d4d3636d9c`, `operator_cidr = 202.134.189.157/32`, `operator_role = resiliencelab-operator`, and `enable_fis = true`. Passed `resiliencelab.preflight` (`READ_ONLY_CHECKS_PASSED`, `replicas = 2`, `fis_reviewed = true`) and live `https://flights.test` k6 probes against both AZs.
- **Initial run `run_c8f3b2278f484e4aa0fd422a406aec03`:** Passed the 60 s baseline (`1,200/1,200` searches, `0` dropped, `p95 = 12.04 ms`, `12/12` healthy samples) and stopped cleanly in `INJECTING` (`INCONCLUSIVE`, `cleanup: COMPLETE`) when `fis:StartExperiment` lacked the one-time `AWSServiceRoleForFIS` service-linked role. Created `AWSServiceRoleForFIS`.
- **Live FIS run `run_eb52a9d297804333b568da8a9609ae3f`:** Passed the 60 s baseline (`1,200/1,200` searches, `p95 = 12.21 ms`). AWS FIS (`EXT2UjA9M34Wf3MJ`) terminated `i-07d56eb241cc136fb` (`ap-south-1a`) at `t0 = 2026-12-16T01:48:00.622+05:30` (`fault_verified = true`). Because AWS ALB health checks (`interval = 5 s`, `unhealthy_threshold = 2`, the platform minimum) took ~11 s to evict the dead target after ungraceful EC2 termination, `97/200` searches failed in `[0, 10 s)` (`48.5%` error spike, `16.26 ms` p95 on successes to `i-0d912bd4eb978f07b`) and `13/53` in `[10, 20 s)` before the `> 10%` safety abort triggered (`verdict = ABORTED`, `cleanup = NEEDS_ATTENTION` at abort time).
- Auto Scaling launched replacement `i-09faf3c4219b46bbb` (`ap-south-1a`) at `t0 + 40 s`, which subsequently became healthy on the ALB (`serving_ids = ['i-09faf3c4219b46bbb', 'i-0d912bd4eb978f07b']`). Both live run folders replayed identically via `python -S -m resiliencelab.evidence`.
- Executed `infra/aws/.terraform/destroy.tfplan` (`25` resources destroyed). Verified zero active/stopped EC2 instances, zero EBS volumes, zero Elastic IPs, zero ALBs, zero ASGs, and zero CloudWatch alarms in `ap-south-1` (only private Flight AMI `ami-064ef06d4d3636d9c` / `snap-0b3a42f2484c4472f` remain if needed for future trials). Delete `resiliencelab-sandbox-permissions` and any leftover `resiliencelab-builder-staging` CloudFormation stacks in Console to finish account permission cleanup. Milestone 5 (Dashboard & portfolio) remains pending.

### Private Flight AMI built and verified (`ap-south-1`)

- Deployed `resiliencelab-builder-staging` (Mumbai) and ran an account-backed `infra/builder` plan/apply via `resiliencelab-terraform`. `aws_s3_object.bundle` (`05c87b6b4b4cae7acf26d709c85937a2772551b185a25db49adf58daae81aacf`) and private `t3.micro` builder `i-0977d0404feb01304` launched (`aws_instance.builder` errored post-create on `ec2:ModifyInstanceAttribute` for `instance_initiated_shutdown_behavior`, which was already `stop` by default).
- `i-0977d0404feb01304` verified the bundle post-reboot, self-stopped (`Client.InstanceInitiatedShutdown`), emitted `RESILIENCELAB_IMAGE_OK 05c87b6b4b4cae7acf26d709c85937a2772551b185a25db49adf58daae81aacf` on console output, and passed [infra/builder/capture.py](infra/builder/capture.py).
- Captured private Flight AMI **`ami-064ef06d4d3636d9c`** (`resiliencelab-flight-05c87b6b4b4c-i-0977d0404feb01304`, encrypted 8 GiB `gp3` snapshot `snap-0b3a42f2484c4472f`, `Public: False`, `Project=ResilienceLab`, `Purpose=FlightImage`) and verified `State: available`.
- Ran `terraform destroy` in `infra/builder` (`2 destroyed`): confirmed `i-0977d0404feb01304` is `terminated` with `0` attached block devices and `flight.tar.gz` deleted. Only `resiliencelab-builder-staging` (VPC/subnet/S3 gateway/empty bucket/temporary inline policy) awaits stack deletion in CloudFormation Console.

### AWS worker integration & Ubuntu AMI discovery

- Ran a read-only `ec2:DescribeImages` lookup in `ap-south-1` as `sanji` assuming `resiliencelab-terraform`. Identified 31 Canonical (`099720109477`) Ubuntu 24.04 `amd64` `gp3` images; the latest candidate is `ami-07a348a62693d5f3f` (`ubuntu/images/hvm-ssd-gp3/ubuntu-noble-24.04-amd64-server-20261211`, single `8 GiB` `gp3` root disk on `/dev/sda1`, deprecation `2028-12-11T10:50:42.000Z`).
- Implemented the offline-tested AWS sandbox execution path: [resiliencelab/aws.py](resiliencelab/aws.py) (`AwsSettings`, `DockerK6`, `AwsSandbox`, `align_health`, `find_lost_instance`), `two-instance-loss-v1` and gated `aws` mode routing in [resiliencelab/domain.py](resiliencelab/domain.py), [resiliencelab/api.py](resiliencelab/api.py) (`allow_aws=False` by default), [resiliencelab/storage.py](resiliencelab/storage.py) (`claim(local=..., aws=...)`), [resiliencelab/worker.py](resiliencelab/worker.py) (`--aws` opt-in), nullable `started` handling in [resiliencelab/evidence.py](resiliencelab/evidence.py), and HTTPS/host-override/health-skip options in [load/search.js](load/search.js) + [resiliencelab/local.py](resiliencelab/local.py).
- Added 10 offline mocked tests in [tests/test_aws_worker.py](tests/test_aws_worker.py) covering opt-in API/claim gating, HTTPS/FIS allowlist validation, full `PASS` run with offline `replay` parity, crash recovery after `start_experiment` without a second injection, 60 s start timeout -> `INCONCLUSIVE`, safety aborts (0 healthy replicas, > 10% window failures, CloudWatch `ALARM`), missing health telemetry, and cleanup quarantine.
- Ran `.venv\Scripts\python.exe -m pytest -q` (90 passed, 1 existing Starlette/AnyIO warning) and `ruff check .` (clean). No AWS infrastructure, IAM changes, certificates, AMIs, or live FIS runs were created.

### AMI builder prepared locally

- Added the [temporary CloudFormation staging template](infra/bootstrap/builder-staging.json) and [independent Terraform builder](infra/builder/README.md). The proposed temporary policy attaches to resiliencelab-terraform only for the build. The existing permanent role template is unchanged. No account calls or AWS changes were made during this preparation.
- Chose a pinned Canonical Ubuntu 24.04 amd64 image, one private t3.micro, no SSH or instance credentials, an encrypted 8 GiB gp3 root and a single bundle delivered over a dedicated S3 gateway endpoint. The template pins the build scope to the staging subnet. No NAT Gateway or RDS is involved.
- Added a Python bootstrap with checksum verification, a post-reboot probe and shutdown, plus an offline capture request generator that requires a stopped, correctly tagged instance and a matching console marker. Image capture and cleanup remain separate approval steps.
- Ran cfn-lint for Mumbai, Terraform fmt -check, validate and three mock plan tests, Ruff and the network-disabled Docker tests. All 11 builder tests and 80 total tests passed. One existing Starlette/AnyIO warning remains. The archive with SHA-256 05c87b6b4b4cae7acf26d709c85937a2772551b185a25db49adf58daae81aacf passed two isolated service starts with readiness, seeded and empty-route checks.
- Pending approval and real validation of the base image, staging stack, effective IAM permissions, S3 delivery, actual reboot, image capture, private launch and cleanup. The Docker smoke test verifies the workload, not an EC2 boot. No AMI or snapshot was created.

### Terraform role and domain decision

- The operator reported CREATE_COMPLETE for the bootstrap stack. Verified that sanji could assume resiliencelab-terraform using the Terraform session name, then confirmed the assumed identity with STS. The temporary credentials successfully queried Mumbai EC2 images. Zero available, account-owned x86-64 AMIs matched Project=ResilienceLab. The role check is complete. A reviewed flight AMI is still required for the account-backed plan.

- The requested role creation returned AccessDenied for iam:CreateRole. No role was created by this attempt. Prepared infra/bootstrap/terraform-role.json for administrator deployment and validated it with cfn-lint. Terraform now assumes resiliencelab-terraform. The initial role only reads Mumbai image metadata for the first plan. Deployment permissions remain pending.
- No domain is owned. Proposed flights.test with client-local DNS and a private test certificate imported into ACM after approval. No DNS or certificate changes were made.

**Local preparation complete. AWS readiness review partially blocked.** Only read-only AWS calls were made. No provisioning, live fault, billing setup, IAM changes or destruction occurred. See [AWS runbook](infra/aws/README.md).

### Read-only account review | 2026-12-15

**Latest billing recheck** — All three previously denied billing checks succeeded. AWS reported an active paid plan with a positive credit balance. The Free Tier API returned six usage records. A monthly cost budget excludes credits and refunds and has email subscribers for 85% and 100% actual spend and 100% forecast spend. All three notifications were OK. This supersedes earlier access failures. Credit expiration, eligibility for individual charges and email delivery remain unverified. Budget notifications can lag. No provisioning or configuration changes occurred.

**Follow-up after the policy change** — The same IAM user authenticated again. The Mumbai Standard On-Demand vCPU quota is 16, with zero running or pending EC2 instances at check time. The pair requires 4 vCPUs. ACM returned zero issued certificates across all key types. IAM returned NoSuchEntity for the planned observer role. These results supersede the initial quota, certificate and role access errors below.

Free Tier plan, usage and Budgets checks still failed on retry. AWS reported no applicable identity-based allow for freetier:GetAccountPlanState, freetier:GetFreeTierUsage and budgets:ViewBudget. The named inline policy could not be inspected. Have the administrator verify the billing statement separately from the Mumbai-only region condition. Credits and budget protection remain unknown. No AWS changes were made.

- STS authenticated the default IAM user. Its configured region is us-east-1. All Mumbai inventory queries explicitly selected ap-south-1 without modifying the profile. The identity is not the dedicated sandbox observer. Account isolation has not been confirmed.
- Both proposed zones were available and offered t3.micro. EC2 returned FreeTierEligible=true and 2 vCPUs per instance. The pair requires 4 Standard On-Demand vCPUs. Account-specific credits, coverage and quota remain unknown.
- Mumbai had no running or pending EC2 instances, no matching lab ASG and no owned AMI tagged Project=ResilienceLab. There was one VPC. No exact primary CIDR match to 10.86.0.0/16 was found.
- No AWS/Billing metric alarms were visible in us-east-1. EstimatedCharges for USD had no datapoints over 24 hours. This does not establish zero spend or the absence of AWS Budgets.
- AWS denied plan state, usage, budget, quota, certificate and named observer role lookups. Prepared a local [read-only policy example](infra/aws/readiness-access.example.json) for a sandbox administrator to review. It intentionally omits IAM role inspection. No permissions were granted. Confirm the sandbox account and safeguards before any deployment decision.

### Completed work and technical decisions

- Selected Mumbai as the proposed region. Defined two private t3.micro instances across two zones, fixed Auto Scaling capacity, an HTTPS ALB limited to one operator /32, a read-only observer role and a CloudWatch alarm. No NAT Gateway, RDS, public instance addresses or EC2 access keys. Optional FIS adds three resources and is disabled by default.
- Built a Linux Python 3.12 FastAPI bundle with an immutable per-instance SQLite catalog. Tested the service in a read-only, network-disabled Docker container. Readiness, seeded search and empty reverse route passed. The archive at artifacts/image/flight.tar.gz is not a registered AMI.
- Added a separate two-instance profile with one survivor, one new healthy identity, three five-second samples, a 120-second recovery limit and a minimum of one healthy replica. The simulated run in artifacts/two-instance reported 3,600 scheduled, 18 failed, service recovery at 10 s, replacement at 85 s and confirmation at 95 s. These values are synthetic.
- Added an explicit boto3 preflight CLI that checks account, role, region, scaling activity, eligible IDs, health, recent alarm data and optional FIS scope. It grants no execution permission. The API and worker remain limited to replay and local operation.
- The indicative Mumbai running subtotal is $0.0583/hour before additional usage, taxes and credits. See the runbook for inputs and exclusions. Actual account-specific costs remain unverified.

### Verification

- Ran Terraform 1.12.2 in Docker with AWS provider 6.10.0. After provider installation, ran fmt -check -recursive, validate and test with networking disabled. Four plan tests passed. Reviewed the default plan (22 creates) and optional FIS plan (25 creates). Saved illustrative changes in artifacts/default_sandbox.mock.json and artifacts/optional_fis.mock.json.
- Built Dockerfile.aws and ran python -m pytest -q tests/test_sandbox.py (21 passed), python -m pytest -q (69 passed) and ruff check . (clean) with networking disabled. One existing Starlette/AnyIO deprecation warning remains. Verified offline report replay with python -S -m resiliencelab.evidence artifacts/two-instance.

### Remaining work and known limits

- Confirm the sandbox account, remaining credits, billing alerts, expiry time, quotas, operator role, /32, hostname, certificate and prebuilt AMI. Run an account-backed plan and review its costs before requesting explicit approval to provision. No live preflight has run.
- Check TLS, boot time and capacity under load. Live monitoring, provider integration, actual loss and replacement evidence, safe cleanup and replay still need separate operator authorization and verification. No conclusions about AWS recovery can be drawn from the rehearsal.
- Milestone 5 remains pending.

## Milestone 3 completed | 2026-12-15

### Implementation

- Added a loopback FastAPI controller, a separate Python worker, an Alembic-initialized SQLite ledger, uniquely keyed requests, profile snapshots, ordered events and fenced leases. The workspace has no Git revision to record, so git_sha remains null.
- The worker saves one action intent before injection. Recovery inspects the saved identity and token. The simulated crash test exits after provider acceptance, reopens the database, rejects the stale writer and completes with one action.
- Extended k6 to maintain scheduled traffic through the full experiment. The worker validates Docker project, checkout, image and container IDs. Only flight-b is eligible. A separate k6 container collects traffic and replica identity. Local policy v1 schedules recreation after 15 seconds.
- Recorded raw k6 output, normalized JSON Lines, a fault receipt, checksums and an atomic final report. Read the README for commands and the distinction between raw and aligned timestamps.

### Experiment history

- Initial local run run_7ae1d60da5634500938df43aafb1c492 passed baseline. 24 of the first 200 searches timed out after loss (12%). The safety stop aborted the run and restored the replica. Cleanup completed. The original partial evidence remains available.
- HAProxy logged a one-second Layer 4 check timeout. Reduced the health-check interval from 1 s to 250 ms and disabled connection retries. The traffic profile and stop conditions stayed fixed. These two changes and the small sample size limit causal conclusions.
- Repeat run run_ea15b234acfc4b558977a5670d6ba4b2 passed after a healthy baseline and 180 seconds of observation. All 3,600 searches succeeded with no drops, missing probes or health gaps. Successful-search p95 was 3.847681 ms. Service showed no observed degradation. The first qualifying capacity sample was at 20 s, confirmed at 30 s. The original B identity was 2721764c4013 and the new one was 24e1c8597080.
- During observation, a separate loopback Uvicorn server returned the same run for a repeated POST with the original key. The report endpoint correctly returned 409 before finalization. The run log shows one injection and one replacement.

### Verification and limitations

- 20 focused tests and 48 total tests passed. Ruff lint and formatting checks passed. Compose validation passed.
- Sent two stop requests in each of two additional local runs. Each recorded one stop event. Baseline cancellation preserved 79 probes with zero actions. Observation cancellation preserved the baseline and 29 observation probes, stopped k6 and recreated flight-b early. Both finished ABORTED with COMPLETE cleanup.
- Replayed all four Docker evidence folders using `python -S` without installed packages. Each result matched its stored report and SQLite record exactly. Verified all three replicas healthy, no remaining generator, no lease owner and no quarantine before `docker compose down`. No Compose containers remain. AWS was untouched.

- Built with `docker build -f Dockerfile.control -t resiliencelab:control .`. Ran focused controller and harness tests, then `python -m pytest -q` and `ruff check .` with networking disabled. Used Python 3.12 on the workstation for orchestration, leaving Docker access out of the API and test containers.
- The API and worker share artifacts/control/ledger.sqlite. The system is for one trusted local operator. There is no remote authentication or automatic release of a quarantined environment. The test client still reports one Starlette/AnyIO deprecation warning.
- The artificial delay is local only. The worker uses one-second membership observations to choose five-second health slots after loss. Alignment adds up to one second of uncertainty. The measured times make no claim about AWS timings.

## Milestone 2 completed | 2026-12-15

- Built Python 3.12 FastAPI replicas with Pydantic v2, SQLAlchemy 2 and psycopg. Added a disposable PostgreSQL seed, Docker Compose, HAProxy DNS discovery, k6 schedules and a Python baseline parser. README.md contains reproduction steps.
- Ran `docker compose build flight-a`, `docker compose up -d --wait`, `docker compose run --rm k6` and `python -m load.baseline`. Both accepted 60-second runs recorded 1,200 searches, 400 per replica, six passing windows, 12 healthy samples and zero errors, missing outcomes or drops.
- Before replacement, artifacts/local/verified.report.json records 4.566 ms p95 from healthy.jsonl. After replacement, artifacts/local/b4b38e080061.report.json records 4.550 ms p95. These are local observations only.
- After the first verified baseline, ran infra/check_local.py inside flight-a. Confirmed LAB101, an empty unseeded route, a PostgreSQL lock timeout (504 in 0.753 s), continued readiness and a successful subsequent search. The offline TestClient check separately verified readiness 503 while liveness remained 200.
- Reserved the old frontend address temporarily with an Alpine container. Recreated only flight-b via Compose. Its IP changed from 172.22.0.2 to 172.22.0.6 and its ID from 938841dec42d to 6b8fef3d7880. HAProxy served the replacement without restarting. Removed the temporary reservation.
- Ran `python -m pytest -q tests/test_flight.py tests/test_local.py` (11 passed), `python -m pytest -q` (28 passed) and `ruff check .` (clean) in network-disabled Docker. Compose configuration validated. No cloud activity.

### Decisions and known issues

- First run blocked on extra k6 iterations at the exclusive 60-second boundary. Added explicit slot limits. The second raw run exposed 1 ms between executor starts. Kept the initial blocked reports and reevaluated the same evidence with separate schedule origins, recording skew and blocking at 50 ms. Added regression tests.
- Windows bind permissions required container root for k6 with capabilities dropped and a dedicated evidence mount. Database trust authentication and temporary storage are local only. Starlette TestClient emits one AnyIO deprecation warning.
- The changed-IP check demonstrated discovery. Milestone 3 subsequently measured recovery under continuous traffic.

## Milestone 1 completed | 2026-12-15

- Read ResilienceLab-Context.md in full. The workspace copy contex.md matches the Downloads source after whitespace normalization. Both were left unchanged.
- Implemented Python replay, deterministic clock, simulated provider, versioned profile, baseline gate, evidence reconciliation, recovery calculations and JSON CLI.
- Generated artifacts/pass, artifacts/fail and artifacts/unknown in network-disabled Docker containers. See README.md for reproduction.

| Synthetic fixture | Verdict | Service | Capacity | Overall confirmed |
| --- | --- | --- | --- | --- |
| pass | PASS | 10 s | 85 s | 95 s |
| slow-replacement | FAIL | 10 s | 135 s | 145 s |
| missing-health | INCONCLUSIVE | 10 s | unknown | unknown |

## Verification

Docker Desktop ran the Python 3.12 development image built with `docker build -t resiliencelab:m1 .`. Commands in the mounted checkout used `--network none`.

- `python -m pytest -q -k acceptance` passed all 9 required cases.
- `python -m pytest -q` passed 17 tests including identical output bytes, dropped and duplicate traffic, late regression and unknown versus empty health.
- `ruff check .` passed.
- `python -m resiliencelab replay --fixture NAME --out DIR` ran for the three rows above.
- A separate host Python 3.14 smoke check with site packages disabled returned PASS.

## Technical decisions

- Keep the reference three-replica simulation for reproducibility. The evaluator is independent of storage, wall time, Docker and cloud SDKs. Python handles backend logic. Add framework dependencies only when needed.
- Future initial AWS profile requires exactly two healthy eligible EC2 instances before starting, at most one loss, and an immediate stop below one healthy target or above 10% errors in a complete ten-second window. Halt on missing safety observations. Require the survivor and a new healthy in-service ID excluding the lost ID for three consecutive five-second polls. Keep the 120 s objective pending calibration.
- Prioritize Free Tier and review costs before approval. No initial NAT Gateway or RDS. Keep FIS optional. No AWS provisioning without explicit approval.

## Pending

- Milestone 4 preparation is recorded above. The dashboard remains pending.

## Known limitations

- Synthetic inputs do not measure real flight responses or AWS replacement times. The CLI generates fixtures and retains evidence. Importing an arbitrary evidence directory is outside this milestone.
- The development image requires an initial download. Offline replay itself needs no packages or credentials.
- A two-instance sandbox leaves one serving replica during loss. Validate demand and boot time locally before any live test. AWS networking, data storage and budget remain undecided.
