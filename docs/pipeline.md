# CI/CD pipelines (Azure DevOps)

The pipelines follow the AI Platform's pipeline structure (as in `aip-acc-tender-response`): settings in a config
file, one pipeline per purpose, shared stage templates, and scripts.

```
devops/pipelines/
├── finops/
│   ├── finops-config.yml       settings (agent pool, service connection, names); none are secrets
│   ├── deploy-finops-dev.yml   release pipeline for DEV: tests, package, publish (on merge into main)
│   ├── deploy-finops-qa.yml    release pipeline for QA: the same, started manually, from main only
│   ├── deploy-finops-prod.yml  release pipeline for PROD: the same, started manually, from main only
│   └── test-finops.yml         pull request validation: runs the tests
├── templates/
│   ├── test-template.yml       stage: run the automated tests (Microsoft-hosted ubuntu-latest)
│   ├── build-template.yml      stage: build the Function App's code package
│   └── deployment-template.yml stage: publish to an environment's Function App after approval, then check it
└── scripts/
    └── check-deployment.sh     the health check after a release
```

## What runs, and when

| When | Pipeline | Stages |
|---|---|---|
| A pull request into `main` | `test-finops.yml`, through the branch policy's build validation (YAML `pr:` triggers are ignored on Azure Repos) | Test (tests and code checks), and alongside it Security scan, then Security gating |
| Weekly, Sunday 00:00 UTC, on `main` | `test-finops.yml` (schedule) | The same: finds new vulnerabilities in unchanged dependencies |
| A merge into `main` | `deploy-finops-dev.yml` | Test, Build, then Release to DEV: after the `DEV` environment's approval, publish the package to `func-azeu-aip-finops-dev` and check `GET /api/health` |
| Started manually, from `main` | `deploy-finops-qa.yml` | Test, Build, then Release to QA, after the `QA` environment's approval (Alex) |
| Started manually, from `main` | `deploy-finops-prod.yml` | Test, Build, then Release to PROD, after the `PROD` environment's approval (Alex) |

## Tests, code checks and security

All on a Microsoft-hosted agent (`ubuntu-latest`), with Python 3.11 as in Azure; uv installs exactly the versions in
`uv.lock`.

| Stage | What it checks |
|---|---|
| Test: tests | `api/requirements.txt` matches `uv.lock` (`scripts/export-requirements.sh --check`); then pytest, with line and branch coverage of at least 80%. Test results and coverage are published on the run |
| Test: code checks | ruff: lint (`ruff check`) and formatting (`ruff format --check`), with the rules in `pyproject.toml` |
| Security scan | GitHub Advanced Security: CodeQL (the code) and dependency scanning (`api/requirements.txt`) |
| Security gating | Fails if open alerts on the branch match the policy in `scripts/security-gating.ps1` (the platform's script): dependency vulnerabilities rated High or Critical; code alerts rated Critical, High, Medium or Error; secrets |

Every release pipeline (DEV, QA, PROD) starts with the Test stage, so nothing is released without passing tests and
code checks.

## How it fits Infineum's network

- **Which agents run what.** The tests run on a Microsoft-hosted agent (`ubuntu-latest`): they need no access to
  private resources. The build and release stages run on `POOL-AIP-DEV` (`DEV_ACA_POOL`), the self-hosted virtual
  machine pool the AI Platform's other pipelines use. The Function App rejects public traffic (public network access
  disabled), so Microsoft-hosted agents could neither publish to it nor reach its health check. The pool's machines
  are switched off after 30 minutes idle, so a first job may wait a few minutes for one.
- **The company proxy (Zscaler).** The self-hosted pool's machines already trust it, as for the platform's other
  Function App pipelines, so pip and the Azure CLI need no extra certificate set-up. (The certificate secure file is
  only needed inside Docker builds, which this pipeline doesn't use.)
- **Packages that match Azure, whatever the pool's Python.** The build stage runs pip with
  `--python-version` (`PYTHON_VERSION`, 3.11), `--platform manylinux…` and `--only-binary=:all:`, so it downloads
  ready-built packages for the Function App's Python on Linux, whichever Python the pool's machines have (their
  default is 3.13 today, and it changes over time). The workbook is written with `openpyxl`: the company proxy
  refuses `xlsxwriter`'s wheel file, and these flags need every package as a wheel.
- **Publishing as the platform does.** The release stage publishes with Azure Functions Core Tools
  (`func azure functionapp publish --python --no-build`), as the platform's Function App pipelines do, and falls back
  to the Azure CLI's zip upload on an agent without Core Tools.
- **No variable group.** The values (pool, service connection, names) are in `finops-config.yml`, as in the
  platform's other pipelines. None are secrets.

## One-time set-up (Infra or a project administrator)

| Item | Setting |
|---|---|
| Service connection | `SP-AZ-AIP-ACC-DEV` with **Website Contributor** on `func-azeu-aip-finops-dev` added, or a FinOps-only service connection (to decide). If another name is chosen, change `DEV_ADO_SERVICE_CONNECTION` in `finops-config.yml` |
| Agent pool | `POOL-AIP-DEV`, authorised for the release pipeline (the first run may ask for permission) |
| Environment | `DEV` (existing), with its approval check, authorised for `deploy-finops-dev.yml` |
| Pipelines | Pipelines > New pipeline > Azure Repos Git > `aip-finops-report` > Existing Azure Pipelines YAML file: `/devops/pipelines/finops/deploy-finops-dev.yml`; again for `/devops/pipelines/finops/test-finops.yml` |
| Branch policy | Repos > Branches > `main` > Branch policies > Build validation: the `test-finops.yml` pipeline, required |
| Advanced Security | Project settings > Repositories > `aip-finops-report` > Settings: Advanced Security on (the security scan stage needs it) |
| Security gating access | `SP-AZ-AIP-FINOPS-DEV` (the DEV service connection's identity) added to the project with the repository permission **Advanced Security: View alerts** (the gating stage reads the open alerts with it) |

## Checks after the first run

- The Release stage's last step prints **"Function App answers"**.
- If the health check reports that the address can't be reached, the pool has no private route to the Function App:
  Infra checks the Function App's inbound private endpoint, and the pool's network.
- If the build's `pip install` fails with a certificate error, the pool's machine doesn't trust the proxy: check with
  the platform team how their pool is set up.
- If the build reports that no matching package was found, a package has no ready-built version for Python 3.11 on
  Linux: check `api/requirements.txt`.

## QA and PROD

As in the platform's other pipelines (for example `aip-acc-tender-response`), each environment has its own pipeline:
QA and PROD are not promoted automatically from DEV. A person starts `deploy-finops-qa.yml` or `deploy-finops-prod.yml`
on `main`; it runs the tests, builds the package on that environment's pool, and releases it after Alex approves (the
approvals are checks on the Azure DevOps environments, not in the code). Neither releases from any other branch. The
builds are reproducible: every package version is pinned in `api/requirements.txt`.

Their settings are in `finops-config.yml` (`QA_…`, `PROD_…`). The pool, resource group, service connection and Function
App names are `TODO-…` placeholders until Infra confirms them (the platform's QA and PROD resources may sit in the DnA
DSP spoke, as ACC's do: for example `POOL-DSP-QA`, `RG-AZEU-DnA-Spoke-DSP-QA`). Until then, a QA or PROD run stops at
once, naming the pool it can't find. To set up an environment:

1. **Infra (Terraform):** the resources as for DEV: Function App (Flex Consumption, Python 3.11, system-assigned
   identity, public network access disabled, private endpoint), its storage account with the `exports` container and
   the Cost Management export, Application Insights, the identity's roles (storage, Monitoring Reader, Log Analytics
   Reader, Key Vault Secrets User), the app settings (as in DEV, with that environment's values), a pool with private
   access to the Function App, and the service connection (the custom publishing role on the resource group, plus
   Reader).
2. **The code:** replace that environment's `TODO-…` values in `finops-config.yml`, through a pull request.
3. **Azure DevOps (project administrator):** the environment (`QA` or `PROD`) with **Approvals and checks**: an
   **Approvals** check (Alex), and for PROD a **Branch control** check allowing only `refs/heads/main`. Then
   **Pipelines** > **New pipeline** > Azure Repos Git > `aip-finops-report` > **Existing Azure Pipelines YAML file** >
   `devops/pipelines/finops/deploy-finops-qa.yml` (or `-prod.yml`) > **Save** (not Run), and rename it (for example
   `aip-finops-report-qa`). On the first run, permit the pipeline to use the pool, the service connection and the
   environment.

Before merging the feature branch into `main`, remove the temporary feature-branch entry from the DEV release's
condition in `deploy-finops-dev.yml`.

## Build the package locally

`python tools/make_package.py` builds the same code package into `dist/`.
