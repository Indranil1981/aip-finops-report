# Email: how the report is sent

The Function App emails the report itself, through an **SMTP server**. The route is on the AWS side (for example
Amazon SES or a company mail relay) and is still to be confirmed. The code works with either: everything comes from
app settings, so the confirmed route is a settings change, not a code change (`api/report/mailer.py`).

## What the email owner must provide

| Item | Example | Why |
|---|---|---|
| SMTP host | `email-smtp.<region>.amazonaws.com` | Where the Function App connects |
| Port and encryption | `587` with STARTTLS, or `465` with TLS | Azure normally blocks port 25 |
| How it authenticates | A username and password, **or** an allowlist of sender IP addresses | Decides what Infra creates |
| The allowed sender address | A reports address at `infineum.com` | Must be verified on their side, or email is marked as spam |
| Recipient restrictions | For example a test mode that only delivers to approved addresses | Otherwise email may not arrive |
| Credential owner | Who issues and rotates the username and password | Rotation is a Key Vault change, not a code change |

## What Infra sets up, depending on the answer

| If the server uses… | Infra creates | Settings |
|---|---|---|
| **A username and password** | Key Vault `kv-azeu-aip-finops-dev` with secrets `smtp-username` and `smtp-password`; Key Vault Secrets User for the Function App's identity | `SMTP_USERNAME` and `SMTP_PASSWORD` as Key Vault references: `@Microsoft.KeyVault(SecretUri=https://kv-azeu-aip-finops-dev.vault.azure.net/secrets/smtp-username/)` |
| **An IP allowlist** | Virtual network with a subnet for the Function App, a NAT gateway and a static public IP; the IP goes to the email owner | `SMTP_USERNAME` and `SMTP_PASSWORD` left empty |

## Every email setting (change any of them without a code release)

Function App > Settings > Environment variables. The app picks up a change after it restarts (saving settings
restarts it). Every value is checked before a report is built: a wrong value stops the run and names the setting.

**Required**

| Setting | What it does |
|---|---|
| `SMTP_HOST` | The mail server |
| `REPORT_SENDER` | The sender address the mail route allows |
| `REPORT_RECIPIENTS` | Who receives the report, comma- or semicolon-separated |
| `REPORT_ALLOWED_DOMAINS` (or `REPORT_ALLOWED_DOMAIN`) | Allowed domains, comma-separated, for example `infineum.com`. Every address outside them is dropped |

**Optional (default in brackets)**

| Setting | What it does |
|---|---|
| `SMTP_PORT` (587) | The server's port; 465 for TLS. Azure normally blocks 25 |
| `SMTP_SECURITY` (starttls) | `starttls`, `ssl` or `none`. Certificates are always checked on encrypted connections |
| `SMTP_USERNAME`, `SMTP_PASSWORD` (empty) | Key Vault references when the server uses a username and password; both empty for an IP allowlist |
| `SMTP_TIMEOUT_SECONDS` (30) | How long to wait for the server, 5 to 300 |
| `SMTP_RETRIES` (2) | Extra attempts after a **temporary** failure (dropped connection, timeout, a 4xx reply), 0 to 5. Permanent failures (wrong password, refused sender) are not retried |
| `SMTP_RETRY_DELAY_SECONDS` (5) | Wait before the first retry; doubles, then triples, and so on |
| `SMTP_EHLO_NAME` (the host's own name) | The name the Function App gives the server when it connects, if the relay requires one |
| `REPORT_SENDER_NAME` (none) | Display name, for example `AI Platform FinOps` |
| `REPORT_CC`, `REPORT_BCC` (none) | Copies, filtered to the allowed domains like the main list. Bcc addresses are never shown to other recipients |
| `REPORT_REPLY_TO` (none) | Where replies go; must be in the allowed domains |
| `REPORT_SUBJECT_PREFIX` (AI Platform chargeback) | Used by the default subject |
| `REPORT_SUBJECT_TEMPLATE` (`{prefix}: {period_label}{month_to_date}`) | The whole subject. Placeholders: `{prefix}`, `{period}` (2026-11), `{period_label}` (November 2026), `{month_to_date}` (" (month to date)" or nothing), `{total}`, `{currency}` |
| `REPORT_GREETING` (`Dear all,`) | The first line of the email; empty for none |
| `REPORT_INTRO` (none) | A sentence or two after the opening line, before the dashboard |
| `REPORT_SIGN_OFF` (`Thanks and Regards,\nDT AI Platform Team`) | The closing lines; `\n` starts a new line; empty for none |
| `REPORT_FOOTER` (an automatic-email line) | The closing line; set it to a contact address, for example |
| `REPORT_MAX_NOTES` (10) | A cap on the email's Attention lines, 0 to 100 (0: none); the email never shows more than three. Everything else is in the workbook |
| `REPORT_ATTACH_WORKBOOK` (true) | `false` sends the summary without the workbook |
| `REPORT_MAX_ATTACHMENT_MB` (10) | Above this size the workbook isn't attached, and the email says so |
| `REPORT_SEND_WHEN_NOT_RECONCILED` (true) | `false` holds back a report that doesn't reconcile with the bill: nothing is sent, and the run fails so the alert fires |

**Also without code**
- **Pause the schedule:** set `AzureWebJobs.scheduled_report.Disabled` to `true` (Azure's own switch for one function).
- **Change when it runs:** `REPORT_SCHEDULE` (NCRONTAB, UTC); **which month:** `REPORT_PERIOD`.
- **Rotate the password:** update the Key Vault secret; the setting keeps pointing at it.
- **Send a test to chosen addresses:** `POST /api/send` with body `{"recipients": ["you@infineum.com"]}`. Still
  filtered to the allowed domains; copies aren't sent on a test.

## What the code does

1. **Checks the settings first.** If any is missing, it stops before building anything and names what is missing.
2. **Filters the recipients** (main list, copies, Reply-To). Only addresses in exactly the allowed domains are kept (no subdomains, no
   look-alike domains), without duplicates. If none remain, nothing is built or sent, and the run fails, so the alert fires.
3. **Builds the report**, then an email with a short summary (totals, whether it reconciles, notes) in plain text and
   HTML, and the workbook attached.
4. **Sends it:** connects with STARTTLS or TLS (verified certificates), signs in only if credentials are set, and sends.
5. **Logs counts only:** how many recipients were sent to, dropped or refused. Never addresses, never cost figures.

## Until email is ready

The report can always be downloaded: `https://<function domain>/api/report?format=xlsx&code=<function key>`. The cost
evidence for the POC doesn't depend on email.

## Testing the email route

Call `POST https://<function domain>/api/send` with the function key. The answer says what happened:

| Status | Meaning |
|---|---|
| 200 | Sent; the JSON gives the counts, and whether the workbook was attached |
| 409 | The report doesn't reconcile, and `REPORT_SEND_WHEN_NOT_RECONCILED` is `false` |
| 422 | No recipient is in the allowed domain |
| 503 | Email isn't configured; the message names the missing settings |
| 502 | The mail server refused the connection, the sign-in or the message |
| 404 | No cost data for that month yet |
