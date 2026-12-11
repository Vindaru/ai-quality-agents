# 7. AWS deployment (the last phase)

Deliberately last: the E2E flow, the agents and the reports are proven
locally and in CI first, so the cloud work is only packaging and
configuration, not debugging tests and infrastructure at the same time.
Nothing here is deployed yet.

## Target architecture

| Concern | AWS service | Notes |
|---|---|---|
| SPA | S3 + CloudFront | origin access control; `/api/*`, `/auth/*` routed to the API origin |
| API | ECS Fargate behind an Application Load Balancer | one container image built from `qe-platform/`; health check `/api/health` |
| Database | RDS for PostgreSQL (Multi-AZ in prod) | schema migrations as a one-off ECS task before each deploy |
| Identity | Amazon Cognito user pool (OIDC, code flow + PKCE) | replaces the mock IdP; scopes become Cognito resource-server scopes |
| Secrets | Secrets Manager | DB credentials, hash salt; nothing in task definitions or env files |
| Logs and traces | CloudWatch Logs (JSON lines already carry `requestId`), X-Ray or OpenTelemetry | follow one request from CloudFront to the API to RDS |
| Analytics | Snowflake (or Redshift), loaded from RDS by the data pipeline | the warehouse adapter points at it with `WAREHOUSE=snowflake` |
| CI → AWS auth | GitHub OIDC → an IAM role per environment | no long-lived AWS keys in GitHub |
| Test reports | S3 bucket (+ CloudFront for the HTML reports), lifecycle rule | `summary.json` history feeds the trend dashboard |
| Load tests | k6 from CodeBuild or a GitHub runner, or Grafana Cloud k6 | nightly against `staging` |
| Real devices | AWS Device Farm (or BrowserStack) | runs the `@mobile` specs on real iOS and Android browsers |
| Infrastructure as code | AWS CDK (TypeScript) or Terraform | same language as the app if CDK |

## Environments and the pipeline

```
PR       → ephemeral preview (ECS service per PR, seeded RDS snapshot)  → dev + QA agents, impacted scope
main     → dev    → full regression + k6 smoke
release  → staging → full regression + k6 load + device farm + DAST scan  → Herald GO required
         → prod   (manual approval, canary via CodeDeploy, synthetic monitoring with the @smoke subset)
```

## Steps, in order

1. Containerise the app (multi-stage Dockerfile: build SPA, then a slim Node runtime).
2. CDK stacks: network (VPC, private subnets), data (RDS, Secrets Manager),
   app (ECS, ALB, CloudFront, S3), identity (Cognito), reports bucket.
3. GitHub OIDC provider + deploy roles; add a `deploy` job after `qa-agents`.
4. Point Playwright at the environment: `CAREFLOW_BASE_URL=https://dev…`
   (when it is set, the config does not start a local `webServer`), plus a
   read-only `DATABASE_URL` for the SQL checks.
5. Replace the QA OAuth client with a Cognito app client for test users;
   store their passwords in Secrets Manager, read by the setup project.
6. Test data in shared environments: run-id stamping plus a nightly sweeper
   (ECS scheduled task) deleting `qa-run` data older than 7 days.
7. Publish `reports/qe/` and `playwright-report/` to S3 per run; link them from the job summary.
8. Add CloudWatch alarms on the synthetic `@smoke` run in production.
