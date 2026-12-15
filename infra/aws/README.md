# Milestone 4 | AWS sandbox review

**Status on 2026-12-15** — locally validated design. Read-only checks confirmed a paid plan with remaining credits, a monthly budget with email notifications, sufficient Standard On-Demand vCPU quota and no issued Mumbai ACM certificate. Credit expiry and coverage remain unverified. No infrastructure was provisioned. No application path can start an AWS experiment. The two Terraform plans produced with a mock provider are illustrative and cannot authorize a deployment.

## Architecture and scope

The operator workstation retains the API, worker, load generator, SQLite run ledger and evidence. The proposed Mumbai sandbox uses a public HTTPS Application Load Balancer in two subnets. Inbound access is restricted to the operator's IPv4 /32. Two private subnets use the VPC local route only. The flight security group accepts TCP 8000 from the ALB group. No SSH, public instance addresses, NAT Gateway, VPC endpoints, RDS, instance credentials or boot-time package downloads are required.

The Auto Scaling group has minimum, desired and maximum capacity of two. ELB readiness uses /health/ready. The 90-second startup grace period is an initial assumption to calibrate after deployment. Each t3.micro uses standard CPU credits and an encrypted 8 GiB gp3 root volume. Verify the image has exactly one matching root disk. Both replicas carry the same immutable SQLite copy of the synthetic flight catalog. This choice works for read-only searches. Writes and shared database failover are outside this profile. Local Compose keeps PostgreSQL.

The default stack includes an observer role for a named existing sandbox IAM role. Its permissions are read-only. The optional enable_fis flag adds an FIS execution role, a scoped inline policy and an experiment template. The template selects one eligible instance at random. It cannot promise an A or B target. No controller role can launch a fault here. Keep all mutations and experiments behind separate explicit operator approval.

## Local validation from PowerShell

Run in the repository root. Initial downloads need network access. No AWS credentials or home directories are mounted.

```powershell
docker build -f Dockerfile.aws -t resiliencelab:aws-test .
docker run --rm --network none -v "${PWD}:/lab" resiliencelab:aws-test python -m pytest -q
docker run --rm --network none -v "${PWD}:/lab" resiliencelab:aws-test ruff check .
$tf = @('-v', "${PWD}/infra/aws:/work", '-w', '/work', 'hashicorp/terraform:1.12.2')
docker run --rm @tf init -backend=false -input=false
docker run --rm --network none @tf fmt -check -recursive
docker run --rm --network none @tf validate
docker run --rm --network none @tf test
python -m resiliencelab.sandbox_replay --out artifacts/my-two-replica-test
python -m resiliencelab.evidence artifacts/my-two-replica-test
```

Use a fresh evidence directory. The rehearsal always uses synthetic identities and times. Two originals must be healthy throughout baseline. After loss, the surviving ID and one new ID must be healthy and InService together for three consecutive five-second samples. The first qualifying sample defines recovery. The 120-second limit still applies. Zero healthy targets or more than 10% failed searches in a complete ten-second window trigger the rehearsal safety decision. Missing telemetry prevents a pass. A live worker must enforce these conditions while sampling. The separate CloudWatch minimum HealthyHostCount alarm trips below one and treats missing data as breaching. Its one-minute period can lag an irreversible action.

## Prepare the workload offline

The [builder runbook](../builder/README.md) documents the proposed staging network and temporary role permissions, the independent Terraform root and local verification. The permanent bootstrap role has already been created and verified by the operator. No temporary builder permissions have been attached.

```powershell
docker build --platform linux/amd64 -f infra/image/Dockerfile --target smoke -t resiliencelab:flight-ami .
docker build --platform linux/amd64 -f infra/image/Dockerfile --target bundle --output type=local,dest=artifacts/image .
Get-FileHash artifacts/image/flight.tar.gz -Algorithm SHA256
```

The tarball is a workload bundle, not an AMI. For an approved image build, use a clean x86-64 Linux image with glibc compatible with the Python wheels, systemd and /usr/bin/python3.12. Extract the verified bundle into /opt/flight as root, install the included resiliencelab.service under /etc/systemd/system and enable it. Check the service starts after reboot without internet, LAB101 is returned, the reverse route is empty and the root disk is disposable. Remove any builder credentials and personal data before image capture. Use a private image owned by the sandbox, tagged Project=ResilienceLab. Image creation, snapshots and any temporary builder require prior approval and a separate cost review.

## Estimated running costs

Indicative USD before credits or tax for ap-south-1, checked December 15, 2026. These are planning inputs, not a bill.

| Item | Calculation | Approximate hourly cost |
| --- | --- | ---: |
| Two shared Linux t3.micro | 2 × $0.0112 | $0.0224 |
| Application Load Balancer | $0.0239 per hour or partial hour | $0.0239 |
| Public IPv4 assumption | 2 × $0.005 | $0.0100 |
| Two gp3 volumes | 16 × $0.0912 per GB-month ÷ 730 h | $0.0020 |
| Subtotal | About $42.56 per 730 hours | $0.0583 |

Add ALB capacity units ($0.008 per LCU-hour), any extra addresses, image snapshots, alarms, logs, data transfer, DNS, optional FIS and any temporary resources. A partial-hour test can cost more than simple prorating suggests. Use the current billable service plan and actual remaining credits. Account eligibility is unknown. Billing notifications do not cap spending.

Price inputs come from the [AWS Mumbai EC2 and gp3 catalog, large CSV](https://pricing.us-east-1.amazonaws.com/offers/v1.0/aws/AmazonEC2/current/ap-south-1/index.csv), [Mumbai ALB catalog](https://pricing.us-east-1.amazonaws.com/offers/v1.0/aws/AWSELB/current/ap-south-1/index.json), [public IPv4 pricing](https://aws.amazon.com/vpc/pricing/), [FIS pricing](https://aws.amazon.com/fis/pricing/) and [Free Tier terms](https://aws.amazon.com/free/).

## Before an account-backed plan

### Separate Terraform role

An administrator in the same account as sanji can upload [the bootstrap template](../bootstrap/terraform-role.json) in CloudFormation using Create stack with new resources. Name the stack resiliencelab-bootstrap. Review the single named IAM role and acknowledge named IAM creation. The template grants only sanji permission to assume the role through its trust policy. The initial inline policy permits only ec2:DescribeImages in Mumbai for the empty-state plan. Do not attach administrative access. Later refreshes or deployment require separately reviewed permissions. Terraform assumes the role automatically using the configured source credentials. The existing operator_role input controls the observer trust separately.

### TLS without buying a domain

The proposed hostname is flights.test. Use a private lab certificate with this subject alternative name and a local test CA. After approval, import the leaf certificate and key into ACM in Mumbai. Configure the operator's test resolver to map flights.test to the ALB DNS name, and trust the lab CA only in the test client. Keep verification enabled. Neither certificate creation, import nor resolver changes have been performed. Never put private keys in Terraform configuration, state or version control.

1. Confirm the isolated account, Mumbai region, available zones, two-instance quota and replacement capacity. Check Free Tier eligibility, existing credits, billing alerts, test window and an expiry reminder. No alert or reminder has been created.
2. Supply a reviewed AMI, an existing operator role name, a fixed operator /32 and the imported certificate ARN for the local test hostname.
3. Keep real inputs in ignored files, use temporary credentials, and keep Terraform state private. Review a real plan against the exact account and current state before requesting provisioning approval. The mock plans assume an empty environment. No apply, fault or destroy operation is approved.
4. After separate provisioning approval and deployment, verify DNS, certificate, boot, quota, both health checks, group membership and the alarm. Compare Terraform outputs to AWS independently. Copy only reviewed fields to an ignored allowlist.local.json following allowlist.example.json. Set template and fis_role together only for a reviewed FIS setup. Keep them null otherwise.

## Read-only checks after approval

Install requirements-aws.txt in the operator's Python 3.12 environment. Use an explicitly selected temporary profile assuming the resiliencelab-sandbox-observer role with region ap-south-1. The preflight uses read-only SDK methods. A failed check exits nonzero. A passing result still sets execution_authorized to false.

```powershell
.venv\Scripts\python -m resiliencelab.preflight --profile lab-observer --allowlist infra/aws/allowlist.local.json
```

Review caller, account and region, both AZs, group settings, active deployments, launch version, exact eligible set, alarm scope and data freshness, target membership and any optional template and role. Manually confirm no competing deployment or fault, immutable disks, application results over TLS and sustainable one-instance demand. IAM inspection is limited to the configured FIS role and its attached and inline policies.

## AWS worker integration and remaining live acceptance

The offline-tested AWS worker integration is implemented in `resiliencelab.aws` (`AwsSandbox`, `AwsSettings`, `DockerK6`) and gated behind explicit opt-in (`allow_aws=True` in `resiliencelab.api.create_app`, `--aws --allowlist ... --observer-profile ... --fis-profile ...` in `resiliencelab.worker`). By default, the API rejects `aws` mode (`422`) and the worker never claims `aws` runs.

After explicit operator approval and provisioning (building the private Flight AMI with `BaseAmi=ami-07a348a62693d5f3f`, importing a `flights.test` cert into Mumbai ACM, expanding `resiliencelab-terraform` permissions, applying `infra/aws`, and passing `resiliencelab.preflight`), run a live trial against the sandbox and verify the stored evidence offline with `python -m resiliencelab.evidence artifacts/control/<run_id>`.

At the end of any approved session, stop the generator, reconcile provider state and capacity, preserve evidence and review a destroy plan for the dedicated stack. Obtain separate approval for destruction. Verify retained volumes, AMIs, snapshots, DNS, public IPv4, alarms and any remaining billable resources.
