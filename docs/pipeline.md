# CI/CD pipelines (Azure DevOps)

The pipelines follow the AI Platform's pipeline structure (as in `aip-acc-tender-response`): settings in a config
file, one pipeline per purpose, shared stage templates, and scripts.

```
devops/pipelines/
├── finops/
│   ├── finops-config.yml       settings (agent pool, service connection, names); none are secrets
│   ├── deploy-finops-dev.yml   the release pipeline (on merge into main): checks, one build, then DEV, QA, PROD
│   ├── test-finops.yml         pull request validation: static analysis and tests
│   └── cve-scan-finops.yml     weekly scan of main for new CVE findings: security scan and gate
├── templates/
│   ├── static-analysis-template.yml stage: the pre-commit hooks, ruff included (Microsoft-hosted ubuntu-latest)
│   ├── test-template.yml       stage: run the automated tests (Microsoft-hosted ubuntu-latest)
│   ├── build-template.yml      stage: build the Function App's code package
│   └── deployment-template.yml stage: publish to an environment's Function App after approval, then check it
└── scripts/
    └── check-deployment.sh     the health check after a release
```

## What runs, and when

| When | Pipeline | Stages |
|---|---|---|
| A pull request into `main` | `test-finops.yml`, through the branch policy's build validation (YAML `pr:` triggers are ignored on Azure Repos) | Static Analysis, then Test |
| Weekly, Sunday 00:00 UTC, on `main` | `cve-scan-finops.yml` (schedule only) | Security scan, then Security gating: finds new CVE findings in unchanged dependencies, even when nothing changed |
| A merge into `main` | `deploy-finops-dev.yml` (the pipeline `aip-finops-report-dev`) | Static Analysis, Test (and Security scan with its gate, once switched on), Build once, then Release to DEV, Release to QA, Release to PROD, each after its environment's approval. Each release publishes the same package to that environment's Function App and checks `GET /api/health`. Releases run from `main` (a manual run can release a branch to DEV, below); QA and PROD are in the pipeline once switched on (below) |

## Static analysis, tests and security

All on a Microsoft-hosted agent (`ubuntu-latest`), with Python 3.11 as in Azure; uv installs exactly the versions in
`uv.lock`.

| Stage | What it checks |
|---|---|
| Static Analysis | The pre-commit hooks in `.pre-commit-config.yaml`, as in `aip-acc-tender-response`, over every file: YAML and JSON syntax, a single final line break, no trailing whitespace, no merge conflict markers, and ruff lint and formatting with the rules in `pyproject.toml`. ruff and pre-commit are the versions in `uv.lock`; the standard hooks are fetched at the pinned revision. A hook that finds a problem or would change a file fails the stage, and the tests don't run. Locally: `uv run pre-commit run --all-files` |
| Test | `api/requirements.txt` matches `uv.lock` (`scripts/export-requirements.sh --check`); then pytest, with line and branch coverage of at least 80%. Test results and coverage are published on the run |
| Security scan | GitHub Advanced Security: CodeQL (the code) and dependency scanning (`api/requirements.txt`) |
| Security gating | Fails if open alerts on the branch match the policy in `scripts/security-gating.ps1` (the platform's script): dependency vulnerabilities rated High or Critical; code alerts rated Critical, High, Medium or Error; secrets. Runs weekly on `main` (`cve-scan-finops.yml`); in the release pipeline once `SECURITY_GATE_ENABLED` is `'true'`, and then the package is built only after it passes |

The release pipeline starts with the Static Analysis and Test stages, as `aip-acc-tender-response` does, so nothing is
released without passing code checks and tests.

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
| Service connection | `SP-AZ-AIP-FINOPS-DEV` (the custom publishing role on `RG-AZEU-AIP-FINOPS-DEV`, plus Reader) |
| Agent pool | `POOL-AIP-DEV`, authorised for the release pipeline (the first run may ask for permission) |
| Environment | `DEV` (existing), with its approval check, authorised for `deploy-finops-dev.yml` |
| Pipelines | Pipelines > New pipeline > Azure Repos Git > `aip-finops-report` > Existing Azure Pipelines YAML file: `/devops/pipelines/finops/deploy-finops-dev.yml` (exists: `aip-finops-report-dev`); again for `/devops/pipelines/finops/test-finops.yml` (the pull request check) and for `/devops/pipelines/finops/cve-scan-finops.yml` (the weekly CVE scan; its schedule runs from `main`) |
| Branch policy | Repos > Branches > `main` > Branch policies: **Build validation** with the `test-finops.yml` pipeline, required, and **Require a minimum number of reviewers** (at least one) |
| Advanced Security | Project settings > Repositories > `aip-finops-report` > Settings: the **Code Security** plan on (dependency and CodeQL alerts; the security scan needs it). The Secret Protection plan is a separate, billed choice |
| Security gating access | `SP-AZ-AIP-FINOPS-DEV` (the DEV service connection's identity) added to the project with the repository permission **Advanced Security: View alerts**. The gate reads the open alerts with it: Microsoft is withdrawing build service identities' access to these alerts and recommends a service principal |

## Checks after the first run

- Each release stage's last step prints **"Function App answers"**.
- If the health check reports that the address can't be reached, the pool has no private route to the Function App:
  Infra checks the Function App's inbound private endpoint, and the pool's network.
- If the build's `pip install` fails with a certificate error, the pool's machine doesn't trust the proxy: check with
  the platform team how their pool is set up.
- If the build reports that no matching package was found, a package has no ready-built version for Python 3.11 on
  Linux: check `api/requirements.txt`.

## DEV, QA and PROD: one pipeline, one package

One pipeline releases to every environment, as Microsoft documents multistage pipelines: a merge into `main` runs the
checks, builds the package once, and releases that same package to DEV, then QA, then PROD. Each release waits for its
environment's approval (checks on the Azure DevOps environments, not in the code), and starts only if the previous
release succeeded and its health check answered. Releases run from `main`; QA and PROD never release from a
branch. Each environment's names come
from `finops-config.yml`, and the app's settings live on each Function App, so nothing in the package is specific to
an environment.

### Testing a branch in DEV before it's merged

Run the pipeline by hand: **Pipelines** > `aip-finops-report-dev` > **Run pipeline** > choose the branch > tick
**Release this branch to DEV (testing a branch before it's merged)** > **Run**. The checks and the build run as usual,
then Release to DEV, after the DEV environment's approval. The box is off by default, so a merge into `main` releases as
usual and nothing has to be removed before merging. QA and PROD never release from a branch. The next run on `main`
puts `main`'s package back on DEV.

### The switches in `finops-config.yml`

| Switch | While `'false'` (as shipped) | Set to `'true'` (through a pull request) once |
|---|---|---|
| `SECURITY_GATE_ENABLED` | The release pipeline has no security stages (the weekly CVE scan, `cve-scan-finops.yml`, still runs them) | `SP-AZ-AIP-FINOPS-DEV` has **Advanced Security: View alerts** on the repository |
| `QA_RELEASE_ENABLED` | The pipeline ends after Release to DEV | The QA resources exist, the `QA` environment has its checks, and `deployment-template.yml` has the stage parameters (below) |
| `PROD_RELEASE_ENABLED` | No PROD stage (it also needs QA switched on: PROD always follows QA) | The PROD resources exist and the `PROD` environment has its checks |

A switched-off stage isn't in the run at all. That matters: Azure DevOps checks every pool and service connection a
run uses when the run starts, so a QA stage pointing at a pool that doesn't exist yet would stop the DEV release too.

### QA and PROD names (from Infra)

The DEV names with QA or PROD for DEV (Cristian): `POOL-AIP-QA`, `RG-AZEU-AIP-FINOPS-QA`, `SP-AZ-AIP-FINOPS-QA`,
`func-azeu-aip-finops-qa`, environment `QA`; and the same with PROD. The tests check this rule.

### Before switching QA on

1. **Infra (Terraform):** the resources as for DEV: Function App (Flex Consumption, Python 3.11, system-assigned
   identity, public network access disabled, private endpoint), its storage account with the `exports` container and
   the Cost Management export, Application Insights, the identity's roles (storage, Monitoring Reader, Log Analytics
   Reader, Key Vault Secrets User), the app settings (as in DEV, with that environment's values), the pool with private
   access to the Function App, and the service connection (the custom publishing role on the resource group, plus
   Reader). The environment's Foundry projects carry their use case's tags (`workloadid`, and `agentid` for an agent's
   project), like every resource: the report reads them, so nothing is added to `api/rules.json`.
2. **Azure DevOps (project administrator):** the `QA` environment with the checks below, before the switch goes on: if a
   pipeline refers to an environment that doesn't exist, Azure Pipelines creates it, without any checks.
3. **The release template on the virtual desktop's branch.** That branch keeps its own copy of
   `devops/pipelines/templates/deployment-template.yml`. Make the same change there: under `parameters:`, before
   `- name: STAGE_DISPLAY_NAME`, add

   ```yaml
     - name: STAGE_NAME
       type: string
       default: Release
     - name: DEPENDS_ON
       type: string
       default: Build
   ```

   then change `  - stage: Release` to `  - stage: ${{ parameters.STAGE_NAME }}`, and `    dependsOn: Build` to
   `    dependsOn: ${{ parameters.DEPENDS_ON }}`. DEV works with or without it (it uses the defaults); QA needs it, and
   the tests fail with this instruction if QA is switched on without it.
4. **The switch:** `QA_RELEASE_ENABLED: 'true'`, through a pull request. On the first run, permit the pipeline to use
   the QA pool, service connection and environment.

PROD: the same, with `PROD_RELEASE_ENABLED`.

### Environment checks (Pipelines > Environments > the environment > Approvals and checks)

| Check | DEV | QA | PROD |
|---|---|---|---|
| Approval | As today (the environment existed before FinOps) | Alex only | Alex only |
| Branch control | None (a branch can be released to DEV for testing, below) | `refs/heads/main`, branch protection required | `refs/heads/main`, branch protection required |
| Business hours | None | None | The support team's working hours |
| Exclusive lock | None | Not needed | Yes (only the latest waiting run deploys; each package contains all earlier changes) |
| Approval timeout | None | 7 to 14 days, to cover Alex's absences (an unapproved stage is then skipped, and can be run again) | 7 to 14 days |

Alex is the only approver for QA and PROD, so leave **Allow approvers to approve their own runs** switched on: a run
started by Alex's own merge into `main` would otherwise wait for an approver who doesn't exist. If the platform already
has `QA` and `PROD` environments used by other pipelines, their existing checks apply to this pipeline too: agree the
approvers with the platform team.

### Going back to an earlier version

Revert the change on `main` through a pull request: the pipeline builds the previous code and releases it to DEV, QA
and PROD with the same approvals.

## Build the package locally

`python tools/make_package.py` builds the same code package into `dist/`.
