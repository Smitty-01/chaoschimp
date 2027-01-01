# ChaosChimp

A chaos engineering platform built with Python and AWS to evaluate the resilience of a distributed flight search service under controlled infrastructure failures.

ChaosChimp simulates instance failures, monitors service availability, measures recovery time, and generates experiment reports.

## Tech Stack

- **Backend:** Python, FastAPI, SQLite
- **Infrastructure:** AWS EC2, ALB, Auto Scaling, AWS FIS
- **Containerization:** Docker, Docker Compose, HAProxy
- **IaC & CI/CD:** Terraform, GitHub Actions

## Features

- Automated fault injection and recovery validation
- Offline simulations, local Docker experiments, and live AWS experiments
- Real-time monitoring of error rates, latency, and recovery time
- Automatic experiment termination when safety thresholds are breached
- Web dashboard with experiment history, comparison, and downloadable reports

## Resilience Objectives

| Metric | Target |
|--------|--------|
| Request Rate | 20 requests/sec |
| Error Rate | < 1% |
| P95 Latency | ≤ 500 ms |
| Recovery Time | ≤ 120 sec |

## Experiment Results

| Environment | Error Rate | P95 Latency | Status |
|-------------|------------|-------------|--------|
| Offline Replay | 0.50% | 260 ms | PASS |
| Docker (Initial) | 12.00% | — | ABORTED |
| Docker (Optimized) | 0.00% | 3.85 ms | PASS |
| AWS (Mumbai) | 48.50% | 16.26 ms | ABORTED |

Aborted runs show first-window error rates. Latency is measured on successful requests.

### Key Findings

- Reduced HAProxy health check intervals from 1 second to 250 ms and disabled retries, achieving **3,600 successful requests with zero failures** in the repeat experiment.
- Identified AWS ALB health check delays that continued routing traffic to a terminated EC2 instance, causing a 48.5% error rate during the first 10 seconds.

## Getting Started

### Clone the repository

```bash
git clone https://github.com/Smitty-01/chaoschimp.git
cd chaoschimp
```

### Run an offline experiment

Requires Python 3.12. No AWS credentials or Docker required.

```bash
python -m resiliencelab replay --fixture pass --out artifacts/demo
```

Experiment results are available in `artifacts/demo/report.json`.

### Launch the dashboard

```bash
pip install -r requirements-control.txt
python -m uvicorn resiliencelab.api:create_app --factory --host 127.0.0.1 --port 8011
```

Start the worker in a separate terminal.

```bash
python -m resiliencelab.worker
```

Open [http://127.0.0.1:8011/dashboard](http://127.0.0.1:8011/dashboard).

## AWS Deployment

Refer to the [AWS Infrastructure Guide](infra/aws/README.md) for provisioning, experiment execution, and resource cleanup.

> Run live fault injection experiments only in an isolated AWS sandbox. AWS charges may apply.
