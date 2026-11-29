# Dueframe

Dueframe is a private, self-hosted app for tracking bills, payment dates, and payment history. It runs on a Windows PC with Docker Compose and opens from Windows or Android on the same home network.

Developed with OpenAI Codex

Track recurring bills, record payments, preview cash flow across paydays, and review transactions against budgets. Dueframe supports local PDF statement review and an optional read-only Plaid connection for posted transactions.

## Start on Windows

A new installation starts with an empty ledger. Create an owner login, then add your own accounts or restore a private Dueframe backup. Docker stores the installation's data in its own volume.

1. Start Docker Desktop in Linux containers mode. Reserve a private IPv4 address for the Windows PC on your router and create a private backup directory outside this checkout.
2. Copy `.env.example` to `.env`. Set `DUEFRAME_LAN_IP` to the PC’s reserved address and `DUEFRAME_BACKUP_HOST_DIR` to the absolute Windows directory, using forward slashes.
3. From this checkout, run the following in PowerShell. Choose a strong owner password when Django prompts for it.

   ```powershell
   docker compose up -d --build
   docker compose exec web python manage.py createsuperuser --username owner
   docker compose ps
   ```

4. Copy the **public** root certificate issued by this Dueframe instance. Put it in your private data folder and verify its SHA-256 fingerprint before trusting it on your devices.

   ```powershell
   $cert = Join-Path $env:LOCALAPPDATA 'Dueframe\dueframe-root.crt'
   New-Item -Path (Split-Path $cert) -ItemType Directory -Force | Out-Null
   docker compose cp caddy:/data/caddy/pki/authorities/local/root.crt $cert
   Get-FileHash -Algorithm SHA256 -LiteralPath $cert
   ```

5. Import that certificate into the Windows current user’s **Trusted Root Certification Authorities** store. Transfer the same certificate to Android and install it as a trusted CA certificate. Keep the CA private key in the Caddy volume. Open `https://<your-private-ip>` on each device. Sign in after the browser shows a trusted connection. On Android, use Chrome’s **Install app** or **Add to Home screen** action.

If Windows Firewall needs a rule, allow inbound TCP 443 from the local subnet on the Private profile. Keep router port forwarding disabled. Dueframe is reachable while Windows, Docker Desktop, and the Compose services are running. The containers restart when Docker starts. Preserve the Compose volumes during upgrades so account data and certificate trust carry over.

## Try the optional demo

From the checkout, start the separate localhost-only demo:

```powershell
docker compose -f compose.review.yaml up -d --build --wait
```

Open [the demo](http://localhost:8044/) and sign in as `review` with the password `dueframe-demo-only`. The demo generates fictional obligations, payments, and a paycheck schedule in its own Docker volume. After the first launch, start or stop **dueframe-review** from the Docker Desktop **Containers** list.

Use **Appearance** in the sidebar or sign-in screen to select System, Light, or Dark. Dueframe remembers the choice in that browser.

## Review archived workbook records

If your installation has an archived workbook, **Import & export → Archived workbook history** shows saved source cells and import results. `Paid` appears as historical completion with an unknown amount and posting date. Numeric tracker entries stay unverified until you confirm them. Blanks stay unresolved until classified. Full backups include the archived file.

Open **Setup guide** to finish reviewing imported accounts, draft schedules, unverified amounts, and blank or conflicting source cells. The **Using Dueframe** step links to everyday workflows. For a new installation, add accounts and schedules directly or restore a Dueframe backup.

In **Accounts**, select **Kind → Add a new kind…**, give it a name, and choose the existing account type whose fields it should use. Saving adds the new kind to the menu for other accounts.

In **Obligations**, a recurring schedule can run monthly, weekly, or every two weeks. For weekly or every-two-weeks schedules, enter the first due date and the amount for each occurrence. Each due date has its own tracker entry. An optional final billing month includes any remaining dates in that month.

**Accounts** starts with active accounts. Use the status filters to find inactive and deleted accounts. Deleting an account pauses its recurring schedule and keeps past obligations and payments available. Use **Deleted → Restore** to recover it as inactive.

On a credit card in **Accounts**, open **0% APR payoff** and add a promotion. Enter its expiration and the remaining promotional balance, or select **Use current card balance** if the full balance is covered. Set a **Promotion start date** to begin counting with the first due date on or after that date. Dueframe divides the balance by the remaining eligible due dates through expiration and rounds up to the nearest cent. Select **Link to recurring obligation** to use that obligation’s due dates and show the calculated **Interest-avoidance payment** in the tracker. The portion of the saved card balance outside active promotions stays on the next linked card due date. For an unlinked promotion, you can enter a monthly due day. Update the saved card balance or the separately tracked promotional balance as payments post.

When an obligation has an **Interest-avoidance payment**, Dueframe uses it as the payment target across the tracker, Overview, and payment entry. Posted payments reduce the amount still to pay. Edit the obligation to see the statement amounts and any manually entered target.

Open **Accounts → Statements** on a credit card to record the closing date, source, statement balance, minimum payment, and issuer Interest Saving Balance. These amounts remain tied to that statement. If you link it to a Monthly tracker entry, Dueframe uses the issuer Interest Saving Balance when the entry has no manual or promotional target.

Open **0% APR payoff → Add promotion** to add an introductory 0% APR, Equal Pay, or deferred-interest agreement. When several agreements are open, enter each agreement’s own balance. Equal Pay uses the issuer’s contractual installment and flags any remaining balance projected at expiration. A separate early payoff date shows the amount per due date to meet that goal and flags when the goal is near or missed. Linked agreements use the schedule through contractual expiration for the tracker’s payment target. The early payoff date is a separate planning goal.

## Forecast cash flow

Under **Income**, add the usual take-home amount, destination checking or savings account, and first expected deposit date. Set a weekly, every-two-weeks, monthly, or one-time deposit. Record actual deposits against their expected dates to keep each deposit from being counted twice.

Use **Income → Add savings transfer** to set a percentage for transfers from checking to savings on the deposit date. Use one active rule per checking account. In each income source’s settings, select **Include in automatic savings transfers** for the income you want to participate. When you record an eligible deposit, the transfer uses the received net amount and keeps the rate and savings destination in effect when you recorded it. Editing a received amount recalculates its transfer. Participation and rate changes apply to forecasts and newly recorded deposits.

Save a dated cleared balance for each account. Dueframe treats records posted on or before that balance date as included in the saved balance. It rolls forward later posted payments and received income and uses future expected deposits and cash outflows to show the next 30, 60, or 90 days. Scheduled and processing payments use their recorded dates. Open amounts use autopay, preferred payment, or contractual due dates, in that order. Card-funded bills are counted when the card payment draws from cash. Overdue cash payments are included today. Same-day outflows come before expected deposits so the forecast shows any gap before payday. Accounts with balances older than seven days show a refresh notice, and unknown amounts or funding assignments are called out separately.

## Budget and track debt

In **Transactions**, add posted card purchases, cash expenses, and income. Use **Categories & rules** to match descriptions, optionally on a specific account. Set priority and an optional date tolerance for reconciliation. Use **Reconcile records** to link an existing transaction to a posted payment or received deposit, or add the transaction from that record. A linked record can be used once. If it changes, review the transaction before it returns to report totals.

Use **Transactions → Transaction types** to add a main type, organize subtypes, or remove types from the entry menus. The **Type** dropdown in both **Add transaction** and **Review statement import** can also create a type or subtype without leaving the form. Subtypes inherit the accounting behavior of their parent. Removed types can be restored in Transaction types, and existing records keep their assigned types.

**Budgets & reports** compares posted transactions with category limits by calendar month and shows a six-month history. Credit card repayments and internal transfers are separate from spending. Incoming loan repayments are separate from earned income. Track regular support and exceptional assistance with their own transaction types. Saving a dated account balance updates that account’s snapshot for the date.

**Debt plans** stores revolving, conventional amortizing, and precomputed plans. The revolving and conventional simulator uses a fixed payment, recorded balance, and APR divided by 12. It assumes no new charges, fees, or rate changes. Precomputed plans show remaining scheduled payments from the recorded installment terms. Record a lender payoff quote separately with its issue date, amount, and valid-through date.

## Roadmap

1. **Spreadsheet replacement.** Track obligations, payments, and monthly progress. Review legacy workbooks on migrated installations and recover archived originals from a backup.
2. **Statements and promotions.** Record issuer statements and track introductory 0% APR, Equal Pay, and deferred-interest agreements with separate balances and deadlines. Available under **Accounts** for each credit card.
3. **Income and cash-flow forecasting.** Track expected and received deposits in **Income** and project upcoming balances in **Cash-flow forecast**.
4. **Budgeting and debt management.** Track transactions, categories, reconciliation, monthly budgets, balance snapshots, and debt simulations and quotes.
5. **Automation and integrations.** Configure due-date reminders and optional home-network ntfy. Use the free Plaid Trial pilot to preview posted bank activity for review. Authorized agents and PDF statements can also submit records for review.
6. **PDF statements.** Import posted activity and supported statement fields from downloaded checking, savings, and credit-card PDFs. Review extracted values and possible overlaps before saving.
7. **AI agent access.** Use scoped Model Context Protocol (MCP) tools to read, analyze, propose, and apply permitted changes. Agents can submit records from their own authorized connectors even when Dueframe has no direct bank connection.

Dueframe records payment information for planning and reconciliation. Its optional bank connection uses read-only consent. It has no payment execution controls.

## Set up reminders

Open **Reminders** to see open obligations due within the next seven days. Set the lead time to any number from 0 to 30 and choose whether overdue bills appear. A lead time of 0 starts with bills due today. Dueframe uses the same payment status, amounts, and interest-avoidance targets as the tracker.

For Android notifications on the home network, Dueframe can use the optional relay in `compose.ntfy.yaml` or an access-controlled topic on an existing self-hosted ntfy server. In the ntfy app, choose **Use another server** when adding the topic and enter the relay's HTTPS address. If ntfy skips the login prompt, add the read-only subscriber account in **Settings → General → Manage users** for that same address. For a private certificate, import the relay's public root PEM in **Settings → Advanced → Manage certificates → Add trusted certificate**. Keep the phone on the same home network as the Docker host and allow ntfy to show notifications. [ntfy Android setup](https://docs.ntfy.sh/subscribe/phone/)

In Dueframe, select **Send a daily ntfy notification** and set the time in **Reminders**. The default time is 9 a.m. Eastern. Dueframe sends a generic message on days with open reminders. Bill names and amounts stay in the signed-in app. If Docker starts after the set time, Dueframe can send later that day. The page shows the last delivery attempt. Dueframe makes at most one attempt per day to avoid duplicates after an interrupted delivery. Restoring a backup keeps the reminder schedule and turns phone delivery off until you enable it again.

### Run the optional home relay

The relay publishes HTTPS on port 8443 of `DUEFRAME_NTFY_LAN_IP`, separately from the main app. Reserve that LAN address on the router and keep port forwarding off. Start `ntfy` and `ntfy-gateway` with `docker compose -f compose.yaml -f compose.ntfy.yaml up -d ntfy ntfy-gateway`. Set `DUEFRAME_NTFY_CA_HOST_FILE` and `DUEFRAME_NTFY_TOKEN_HOST_FILE` to absolute file paths in a private directory. Copy `/data/caddy/pki/authorities/local/root.crt` from `ntfy-gateway` into the first file. Use `ntfy user`, `ntfy access`, and `ntfy token` in the `ntfy` container to create a read-only phone user and a write-only publisher on the `dueframe` topic. Store the publisher token in the second file. Preserve the relay's two Docker volumes for user credentials and certificate trust. [ntfy access control](https://docs.ntfy.sh/config/#access-control)

Set `DUEFRAME_NTFY_TOPIC_URL=https://ntfy-gateway:8443/dueframe` and run `docker compose -f compose.yaml -f compose.ntfy.yaml up -d --build`. To use the same files with plain `docker compose` on this installation, set `COMPOSE_PATH_SEPARATOR=,` and `COMPOSE_FILE=compose.yaml,compose.ntfy.yaml` in the private `.env` file. Docker Desktop starts the relay with the rest of the Dueframe group.

For an existing ntfy server, set `DUEFRAME_NTFY_TOPIC_URL` to the full topic URL and `DUEFRAME_NTFY_TOKEN` to its publishing token in the private `.env` file. Use HTTPS with a certificate trusted by the Dueframe container. Run `docker compose up -d` to apply those settings. [ntfy publishing and authentication](https://docs.ntfy.sh/publish/)

## Connect a bank with the free Plaid Trial

Plaid's free Trial plan for eligible U.S. and Canadian teams allows up to 10 live connections. Removed connections still count toward the limit. Confirm the Dashboard shows **Trial** before configuring Dueframe. Capital One is listed for transactions, with renewed consent required after one year. The first real sign-in is needed to verify coverage for the specific account. [Plaid Trial terms](https://plaid.com/docs/account/billing/#trial-plans) · [Plaid US coverage](https://plaid.com/docs/institutions/) · [Capital One requirements](https://plaid.com/docs/link/oauth/)

Enable the pilot only with free Trial credentials. Put the Plaid Production secret for that Trial team in a private file outside the checkout. Set `DUEFRAME_PLAID_CLIENT_ID` and set `DUEFRAME_PLAID_SECRET_HOST_FILE` to that file's absolute path in `.env`. Add `compose.plaid.yaml` to the existing Compose file list and start the project. For example, with the home notification relay, use `COMPOSE_FILE=compose.yaml,compose.ntfy.yaml,compose.plaid.yaml` and `COMPOSE_PATH_SEPARATOR=,`.

In **Import & export → Bank connection**, start a sign-in, approve one bank login through Plaid, then return to Dueframe and select **Check connection**. The approval stays on Plaid's hosted page. Dueframe checks completion from its own server and needs no inbound webhook or public hostname. The long-lived access token stays in the private Docker app volume and is excluded from export ZIPs and JSON. [Plaid Hosted Link](https://plaid.com/docs/link/hosted-link/)

Load bank accounts and match one USD checking, savings, or credit account to a Dueframe account of the same type. Preview seven or 30 days of posted activity. Your usual review screen flags overlaps and keeps repeated source transactions from being added twice. Compare the first batch with the bank before committing. This pilot runs on demand and previews transactions. It leaves recorded balances and statements as saved. Use **Disconnect** to revoke access while keeping reviewed imports. Use a separate debug instance with `DUEFRAME_PLAID_MODE=sandbox` and a Sandbox secret file for fictional accounts.

## Import downloaded PDF statements

Open **Import & export → Import PDF statement**, select the account, and upload the institution’s original PDF. The upload screen lists the supported table formats. Compare the preview and page references with the PDF. For an overlap, choose the existing transaction to link, skip the row, or confirm that it is distinct. A bank closing balance becomes a dated snapshot. A credit-card summary becomes a statement. Review those amounts against the original before saving.

The parser runs locally. Downloaded text PDFs up to 8 MB and 60 pages are accepted. Scanned and encrypted statements need a downloadable text or unlocked copy from the source. Supported formats are layout-based. A format change at an institution can require a new parser. Download the original from the reviewed import. Database backups archive PDFs. JSON exports include import records and provenance, while full ZIP backups also carry the original files.

For a combined Capital One 360 statement, select the matching checking or savings account on upload. Dueframe previews just that account type and verifies its running balance. You can upload the same PDF for the other account type separately.

Use **Delete statement import** on a preview or reviewed import to move it to **Deleted imports**. Restore it from that list to reopen the import. Transactions and balances already posted stay in your records.

## Connect an AI agent

Open **Import & export → Manage agents**. Select the accounts and readable data, then choose **Disabled**, **Review before applying**, or **Direct writes** for the offered operations. Agent access starts with no write permissions. To submit bank or other external records for review, grant **Submit imports for owner review**. The owner maps the data by granting the agent access to the relevant Dueframe account, and the agent sends the corresponding Dueframe account ID. Review submitted batches under **Statement imports**.

For a local or LAN client, add a local agent and provide its one-time token to the client as a bearer credential for `/agent/mcp`. Trust the existing Dueframe HTTPS certificate on that client. **Changes & review** shows approval status and before and after values. Use **Revoke** to withdraw client access. Full restores revoke existing agent grants and preserve the audit trail.

The MCP service supports Streamable HTTP for protocol revisions 2026-07-28, 2025-11-25, and 2025-06-18. Use `list_accounts` and `list_categories` for IDs, `get_records` for bounded reads, and `analyze` for account-level forecast and budget calculations. Monetary results use USD cents. Budget limits are global, and spending analysis is restricted to the requested authorized account. Use record revisions for updates and a fresh request ID for each new change. Retry the same intent with its original request ID. [MCP transport specification](https://modelcontextprotocol.io/specification/2026-07-28/basic/transports/streamable-http)

### Hosted agent pilot

Hosted access is off in the standard Compose deployment. Use a synthetic installation and a dedicated hostname with public HTTPS for the pilot. Configure a trusted OAuth authorization server and pre-register the hosted client on it. The provider’s token introspection must return an active token, its client ID and subject, an expiry, the `dueframe.agent` scope, and the exact hosted MCP URL as the audience. Grant that client and subject in Dueframe after the hosted endpoint is configured. The public hostname serves the MCP endpoint and OAuth resource metadata. The regular UI, exports, and PDF downloads stay on the private hostname. [MCP authorization specification](https://modelcontextprotocol.io/specification/2026-07-28/basic/authorization)

Set `DUEFRAME_AGENT_HOST`, `DUEFRAME_AGENT_OAUTH_ISSUER`, `DUEFRAME_AGENT_OAUTH_INTROSPECTION`, and `DUEFRAME_AGENT_OAUTH_CLIENT` in the pilot environment. Set `DUEFRAME_AGENT_OAUTH_SECRET_FILE` to an absolute path to the introspection client secret outside the checkout. The Compose override mounts the file as a secret. Use the normal Compose files plus `compose.hosted-agents.yaml` for this pilot. Verify OAuth discovery, tenant scope, revocation, and rejection of private routes with the hosted client before configuring the live instance. A private installation can continue to use local agent tokens without an OAuth provider.

## Existing behavior to preserve

Roadmap work must preserve the behaviors below. If a change would alter a behavior the owner requested, explain the change and get approval before implementing it.

- Keep the live Docker Desktop installation separate from synthetic demo data. Preserve dark mode and the workbook review and setup guide.
- Show account fields by kind. Keep custom kinds, Utility provider and Buy now, pay later classifications, account status filters, and recoverable account deletion.
- Support monthly, weekly, and every-two-weeks schedules. Keep paired day and month-offset fields together on the recurring obligation form.
- Count promotional due dates from the optional start date through expiration, including a due date on expiration day. Preserve the live card balance option, the link to recurring obligations, and the balance outside promotions on the next linked due date.
- Use the interest-avoidance target throughout payment planning and recording. Apply posted payments to the outstanding amount. Keep the Monthly tracker action labeled **Record payment**.
- Hide inactive obligations from Calendar and Overview. Hide entries marked **Not applicable** from Overview and all Monthly tracker filters, counts, and totals.

## Backups, exports, and upgrades

The backup service produces a daily ZIP after 3 a.m. Eastern when the PC is running. It catches up the same day after the next startup. ZIPs contain the database, including password hashes, and any archived source workbooks. Restrict access to the backup directory. Use **Import & export** for CSVs and a versioned JSON export of domain records. JSON can be loaded into an empty instance. The database backup also preserves the local owner account and original workbook files.

Create an on-demand backup before an upgrade. The `docker compose run` form lets the backup run even if the app is currently stopped.

```powershell
docker compose run --rm --no-deps web python manage.py backup_dueframe
docker compose up -d --build
```

To verify a backup in an isolated instance, use a separate Compose project name with a separate local environment file and unused bind address, or use the development commands below with a fresh `DUEFRAME_DATA_DIR`. For a live restore, stop the app and its background services first and pass a ZIP filename from the configured backup directory. An existing database is backed up before it is replaced.

```powershell
docker compose stop caddy reminders backup web
docker compose run --rm --no-deps web python manage.py restore_dueframe /backups/dueframe-YYYYMMDD-HHMMSS-ffffff.zip --replace
docker compose up -d
```

Verify the latest workbook import, several payment allocations, and the upcoming calendar. Preserve the named volumes. The app and Caddy store their session secret and CA key independently of the database backup.

## Development

Use Python 3.13 or 3.14. Work with synthetic records. The runtime data directory below is outside the source checkout.

```powershell
python -m venv .venv
./.venv/Scripts/python.exe -m pip install -r requirements.txt
$env:DUEFRAME_DEBUG = '1'
$env:DUEFRAME_DATA_DIR = Join-Path $env:LOCALAPPDATA 'Dueframe\dev'
./.venv/Scripts/python.exe manage.py migrate
./.venv/Scripts/python.exe manage.py createsuperuser
./.venv/Scripts/python.exe manage.py test
./.venv/Scripts/python.exe manage.py runserver 127.0.0.1:8000
```

Django keeps server-rendered pages, validation, authentication, migrations, and SQLite transactions in one application. Recurring rules take effect by billing month, and generated obligations carry their own date and amount snapshots. Posted allocations alone reduce outstanding amounts. Scheduled and processing payments retain their planned or initiated dates until reconciled. Balances use integer cents, with separate states for unknown amounts, estimates, and confirmed zero. The PWA caches public assets and an offline screen. Authenticated pages, uploads, and exports use `Cache-Control: no-store`.
