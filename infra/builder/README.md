# Temporary flight AMI builder

**Prepared locally only.** This directory is an independent Terraform root. Its state must stay separate from the two-replica sandbox. No command below creates AWS resources, captures an image, grants permissions or destroys infrastructure.

## Local verification

Run from the repository root in PowerShell. Build the workload first if the bundle is absent. The first Docker pulls, Terraform initialization and lint tool installation need access to public registries. No AWS credentials need to be mounted.

```powershell
docker build --platform linux/amd64 -f infra/image/Dockerfile --target bundle --output type=local,dest=artifacts/image .
Get-FileHash artifacts/image/flight.tar.gz -Algorithm SHA256
uvx cfn-lint -t infra/bootstrap/builder-staging.json -r ap-south-1
$builder = @('-v', "${PWD}/infra/builder:/work", '-v', "${PWD}/artifacts/image:/bundle:ro", '-e', 'TF_DATA_DIR=/work/.terraform/verified', '-w', '/work', 'hashicorp/terraform:1.12.2')
docker run --rm @builder init -backend=false -lockfile=readonly -input=false
docker run --rm --network none @builder fmt -check -recursive
docker run --rm --network none @builder validate
docker run --rm --network none @builder test
docker run --rm --network none --read-only --tmpfs /tmp:exec -v "${PWD}/infra/builder:/builder:ro" -v "${PWD}/artifacts/image:/bundle:ro" python:3.12-slim python /builder/smoke.py
docker build -f Dockerfile.aws -t resiliencelab:aws-test .
docker run --rm --network none -v "${PWD}:/lab" resiliencelab:aws-test python -m pytest -q
```

The smoke test expands the actual tarball with the installer, starts the service twice and checks readiness, LAB101 and an empty reverse route. It tests application restarts without simulating Linux boot. Rebuilding the tarball can change its digest. Review the new bytes before pinning the digest for a real plan.

## Proposed staging and permissions

After explicit approval, an administrator would deploy [builder-staging.json](../bootstrap/builder-staging.json) as a separate temporary CloudFormation stack in Mumbai. Leave the existing bootstrap stack intact. The stack needs the exact reviewed Canonical Ubuntu 24.04 amd64 image ID as BaseAmi. Verify owner 099720109477, the standard Noble server image name, availability, a single root disk no larger than 8 GiB and Python 3.12 support. The template references the existing resiliencelab-terraform role. No access keys, role credentials, SSH key or instance profile are part of the image.

The staging stack defines a private subnet, route table, security group, S3 gateway endpoint, bucket and temporary inline policy. No internet gateway, NAT, inbound rules, public address or RDS are needed. The only outbound rule permits HTTPS and the route table has only local and S3 gateway routes. The bucket blocks public access. The endpoint allows reads of one object. Its bucket policy allows HTTPS reads from that specific endpoint without an instance role. Any client on that endpoint could read the synthetic bundle, so reserve the network for this builder only. Never put secrets in the bundle. The bucket expires the upload after two days as a fallback.

The temporary policy permits regional inventory reads, object operations on the bundle key, scoped launches with the exact AMI and staging network, and tagging at creation. The image and snapshot must carry FlightImage tags. Source instance image creation, console inspection and termination require the ImageBuilder purpose, project and staging subnet tag. The policy does not grant IAM administration, FIS execution or permission to deregister AMIs or delete snapshots. Terraform declares one builder. IAM does not enforce a numerical cap of one. Do not run parallel builds or deploy staging before approval. Review permissions again if the real provider needs additional calls.

## Proposed build sequence

1. Review costs, credits and expiry with the operator. Confirm the Mumbai VPC quota, base image, staging CIDR and operator approval before changing IAM or creating staging resources. Use the existing Terraform role as the destination for the temporary inline policy.
2. Map the approved inputs to an ignored builder.tfvars.json. Use account_id for the sandbox account, base_ami for BaseAmiId, subnet_id for SubnetId, security_group_id for SecurityGroupId, bucket for Bucket and bundle_sha256 for the reviewed lowercase hash. The Docker path /bundle/flight.tar.gz must be mounted as in the tests.
3. Review an account-backed Terraform plan under the separate builder root before deployment. Expect a single AES256-encrypted S3 object and one private t3.micro with an encrypted, delete-on-termination 8 GiB gp3 root. Reject unexpected resources or replacements. Keep Terraform state and saved plans private.
4. After approval, the first boot downloads the bundle over HTTPS, checks its SHA-256 digest, installs the systemd service and schedules a reboot. The second boot verifies readiness, positive and negative searches, removes validation tooling, cleans cloud-init and machine identity, removes SSH host keys, emits a digest-bound success marker on the console and powers off. Both success and error paths can stop the instance. A stopped state alone is insufficient. Monitor the builder and investigate if it is still running after ten minutes. A boot failure can bypass the shutdown code.
5. Before capture, save fresh owner-scoped DescribeInstances and GetConsoleOutput JSON for the exact Terraform builder ID under artifacts. Inspect disk encryption, the expected root disk, build logs, launch identity and absence of secrets. Prepare the request locally as shown below. Check the current instance state again before any separately approved image creation. The helper validates saved inputs and cannot authenticate files or prove freshness.
6. Once the image is available, verify owner, private visibility, tags, snapshot encryption and bootability. Use the verified AMI ID in the sandbox plan. No automatic handoff or deployment is enabled.
7. After cleanup approval, review the builder destroy plan first. Remove the temporary instance and object before deleting the staging stack. Confirm the root volume, bucket and temporary policy are gone. Preserve the permanent bootstrap role, sandbox and captured AMI. Stopped instances retain storage charges. AMI snapshots also continue to incur charges until separately reviewed and removed.

### Offline image request

```powershell
python infra/builder/capture.py infra/builder/builder.tfvars.json $builderId artifacts/instance.json artifacts/console.json
```

This prints request JSON only. A rejected request or missing success marker requires investigation. The script never executes an AWS API call.

See [Canonical image identification](https://documentation.ubuntu.com/aws/aws-how-to/instances/find-ubuntu-images/), [AWS gateway endpoints](https://docs.aws.amazon.com/vpc/latest/privatelink/vpc-endpoints-s3.html) and the [sandbox cost assumptions](../aws/README.md).
