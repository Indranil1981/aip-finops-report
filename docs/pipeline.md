# CI/CD pipelines (Azure DevOps)

The pipelines follow the AI Platform's pipeline structure (as in `aip-acc-tender-response`): settings in a config
file, one pipeline per purpose, shared stage templates, and scripts.

```
devops/pipelines/
├── finops/
│   ├── finops-config.yml       settings (agent pool, service connection, names); none are secrets
│   ├── deploy-finops-dev.yml   release pipeline: tests, package, publish to DEV (on merge into main)
│   └── test-finops.yml         pull request validation: runs the tests
├── templates/
│   ├── test-template.yml       stage: run the automated tests
│   ├── build-template.yml      stage: build the Function App's code package
│   └── deployment-template.yml stage: publish to the Function App after approval, then check it answers
└── scripts/
    └── check-deployment.sh     the health check after a release
```

## What runs, and when

| When | Pipeline | Stages |
|---|---|---|
| A pull request into `main` | `test-finops.yml`, through the branch policy's build validation (YAML `pr:` triggers are ignored on Azure Repos) | Test |
| A merge into `main` | `deploy-finops-dev.yml` | Test, Build, then Release: after the `DEV` environment's approval, publish the package to `func-azeu-aip-finops-dev` and check `GET /api/health` |

## How it fits Infineum's network

- **Self-hosted agents inside the network.** All stages run on `POOL-AIP-DEV` (`DEV_ACA_POOL`), the virtual machine
  pool the AI Platform's other pipelines use. The Function App rejects public traffic (public network access
  disabled), so Microsoft-hosted agents could neither publish to it nor reach its health check. The pool's machines
  are switched off after 30 minutes idle, so a first job may wait a few minutes for one.
- **The Zscaler certificate.** The company proxy inspects secure connections. Each stage downloads
  `zscaler-certificate.pem` from Pipelines > Library > Secure files, and builds a trust bundle: the public roots
  (pip's own list, or the system's) plus the Zscaler certificate. It points `PIP_CERT`, `REQUESTS_CA_BUNDLE` and
  `SSL_CERT_FILE` at that bundle, so pip, the Azure CLI and the health check trust the proxy.
- **No variable group.** The values (pool, service connection, names) are in `finops-config.yml`, as in the
  platform's other pipelines. None are secrets.

## One-time set-up (Infra or a project administrator)

| Item | Setting |
|---|---|
| Service connection | `SP-AZ-AIP-ACC-DEV` with **Website Contributor** on `func-azeu-aip-finops-dev` added, or a FinOps-only service connection (to decide). If another name is chosen, change `DEV_ADO_SERVICE_CONNECTION` in `finops-config.yml` |
| Agent pool | `POOL-AIP-DEV`, authorised for the two FinOps pipelines (the first run may ask for permission) |
| Secure file | `zscaler-certificate.pem`, authorised for the two FinOps pipelines (the first run may ask for permission) |
| Environment | `DEV` (existing), with its approval check, authorised for `deploy-finops-dev.yml` |
| Pipelines | Pipelines > New pipeline > Azure Repos Git > `aip-finops-report` > Existing Azure Pipelines YAML file: `/devops/pipelines/finops/deploy-finops-dev.yml`; again for `/devops/pipelines/finops/test-finops.yml` |
| Branch policy | Repos > Branches > `main` > Branch policies > Build validation: the `test-finops.yml` pipeline, required |

## Checks after the first run

- The Release stage's last step prints **"Function App answers"**.
- If the health check reports that the address can't be reached, the pool has no private route to the Function App:
  Infra checks the Function App's inbound private endpoint, and the pool's network.
- If `pip install` fails with a certificate error, the Zscaler step didn't take effect: check the secure file's name
  in `finops-config.yml`, and that the pipeline is authorised to use it.

## Build the package locally

`python tools/make_package.py` builds the same code package into `dist/`.
