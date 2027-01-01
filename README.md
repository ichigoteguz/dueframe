# Dueframe

Dueframe is a private, self-hosted app for tracking bills, payment dates, and payment history. It runs in Docker Compose and opens in a browser from your home network or a configured home VPN.

<p align="center">
  <img src="ledger/static/ledger/clara/welcome.webp" width="184" alt="Clara, Dueframe’s bookkeeper, holding her green ledger in a lamplit library">
</p>
<p align="center">
  <em>“Welcome back. I’ve marked your place. Shall we plan the month together?”</em> — Clara
</p>
<p align="center">
  <a href="https://ichigoteguz.github.io/dueframe/">Open the demo</a> and choose <strong>Appearance → Clara’s Ledger</strong> to try her dark theme.
</p>

Developed with OpenAI Codex

Track recurring bills, record payments, preview cash flow across paydays, and review transactions against budgets. Dueframe supports local PDF statement review and an optional read-only Plaid connection for account balances, posted transactions and supported credit-card statement amounts. Track money owed to you separately, including repayment schedules tied to actual repayments.

**[What’s new in v0.5.0](docs/releases/v0.5.0.md)** · [Changelog](CHANGELOG.md) · [Latest feature release (manual testing)](https://github.com/ichigoteguz/dueframe/releases/tag/v0.5.0). The stable automatic-update channel remains separate until the device installation checks are complete.

## Find help in Dueframe

Open **Setup guide → Using Dueframe** for illustrated instructions. Start with **Your first bill** or jump to dates and paydays, spending and debt, or imports and access. Select a task to see its steps and links. Select **Enlarge** on any sample, then **Zoom in** to inspect a field. Every screenshot shows fictional data.

Select the circled question mark beside a heading or setting to see how it works. Keyboard users can press **Enter** or **Space**, use **Tab** to reach related links, and press **Escape** to close help. Many explanations link directly to the matching illustrated task. The four workbook tabs keep the examples separate from the records awaiting your review.

## Start on Windows

[Download the stable Windows 11 installer](https://github.com/ichigoteguz/dueframe/releases/latest) or [browse prereleases](https://github.com/ichigoteguz/dueframe/releases) to try newer features. The wizard prepares Docker, sets up local HTTPS, and lets you start with an empty ledger or restore a backup. Phone access is optional. [Follow the illustrated installation guide](docs/install-windows.md) for the wizard, help with Windows prompts, Android setup, and the manual Docker fallback.

### Set up from a source checkout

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

### Use Android Brave over your home VPN

1. On home Wi-Fi, open your installation’s full HTTPS address in Brave, including its port if specified. If the installation uses its own CA, verify the public root certificate and follow the [Android certificate setup](docs/install-windows.md#connect-an-android-phone). Sign in once Brave shows a trusted connection.
2. Turn off Wi-Fi and connect your home OpenVPN profile. Open the same HTTPS address in Brave. If Brave offers **Add to Home screen** or **Install app**, you can use that shortcut while connected to home Wi-Fi or your VPN.
3. If the address fails to resolve or times out, check that OpenVPN can reach your home DNS and Dueframe server. An **Access denied** response can mean the proxy does not allow your VPN client subnet. Have the server administrator verify the configured subnet and add it to the private allowlist. Keep Dueframe’s HTTPS port private.

## Try the optional demo

From the checkout, start the separate localhost-only demo:

```powershell
docker compose -f compose.review.yaml up -d --build --wait
```

Open [the demo](http://localhost:8044/) and sign in as `review` with the password `dueframe-demo-only`. The demo generates fictional obligations, payments, and a paycheck schedule in its own Docker volume. After the first launch, start or stop **dueframe-review** from the Docker Desktop **Containers** list.

Use **Appearance** in the sidebar or sign-in screen to select System, Light, Dark, or **Clara’s Ledger**. Dueframe remembers the choice in that browser and updates other open tabs.

Clara’s Ledger stays dark and uses forest green, cream, and brass. Clara welcomes you at sign-in, with a compact portrait on phones. On Overview, Monthly tracker, Transactions, and Budgets & reports, her illustration appears when there’s room beside the records. The public demo includes those four scenes and opens directly on Overview.

### Money owed to you

Use **Money owed to you** to track personal loans or other receivables. Enter the borrower, original amount and opening date, with an optional due date and notes. Record actual repayments, or edit and void mistakes to preserve history. Dueframe computes the remaining amount and keeps this section separate from liabilities, income, bank balances and forecasts. Receivables and repayments are included in JSON exports and database backups. Optional repayment schedules support weekly, biweekly, monthly and quarterly installments with a smaller final payment as needed. Set a first due date and either a fixed installment amount or a final payment due date to divide the balance automatically. Both endpoints are included; a shortened last interval ends on the final due date, and rounding is distributed to the cent. Preview the computation before saving. Plan the original principal or the currently outstanding balance. Actual recorded repayments are credited to installments oldest first, not counted twice. The plan shows overdue and upcoming amounts separately, and editing or removing it never creates, deletes or changes actual payments or bank transactions. Schedules are preserved in JSON exports and backups.

### GitHub Pages demo

The Pages demo is a read-only workspace with two months of fictional records. Browse the tracker, calendar, payment history, forecasts, accounts, transactions, budgets, and money owed to you without signing in. **Import & export** explains the self-hosted import workflows and their test coverage. The demo build creates its own temporary database and publishes static pages and assets. [Open the public Dueframe demo](https://ichigoteguz.github.io/dueframe/)

With the development dependencies installed, build into a new directory and preview the site under `/dueframe/`:

```powershell
python -m demo.build .local/pages/dueframe
python -m demo.verify .local/pages/dueframe
python -m http.server 8768 --bind 127.0.0.1 --directory .local/pages
```

Open [the static preview](http://localhost:8768/dueframe/). For another build, choose a fresh output directory. To publish on GitHub, set **Settings → Pages → Source** to **GitHub Actions**, then run the **Dueframe demo** workflow on `main` with **Publish the verified demo to GitHub Pages** selected.

## Review archived workbook records

If your installation has an archived workbook, **Import & export → Archived workbook history** shows saved source cells and import results. `Paid` appears as historical completion with an unknown amount and posting date. Numeric tracker entries stay unverified until you confirm them. Blanks stay unresolved until classified. **Delete original workbook** removes the full preview and keeps the saved source cells, import results, and Setup guide review. Full backups include the workbook while the file is present.

Open **Setup guide** to finish reviewing imported accounts, draft schedules, unverified amounts, and blank or conflicting source cells. The **Using Dueframe** step links to everyday workflows. For a new installation, add accounts and schedules directly or restore a Dueframe backup.

In **Accounts**, select **Kind → Add a new kind…**, give it a name, and choose the existing account type whose fields it should use. Saving adds the new kind to the menu for other accounts.

When adding a new recurring or one-time obligation, use **+ New account** beside the destination or funding account. The account form opens without discarding your unsaved obligation, uses the same fields as **Accounts → Add account**, and selects the newly saved account. Accounts saved this way are real entries (not placeholders) and stay in Accounts if you later cancel the obligation.

In **Obligations**, a recurring schedule can run monthly, weekly, or every two weeks. For weekly or every-two-weeks schedules, enter the first due date and the amount for each occurrence. Each due date has its own tracker entry. An optional final billing month includes any remaining dates in that month. From an individual obligation, **Change the recurring expected amount** opens its schedule. Choose a manual recurring amount or **Automatically estimate from payment history** (an average, rounded to cents, of up to six recent fully paid comparable occurrences with a known billed amount and actual posted allocations, including reconciled bank payments). Incomplete, unverified, reversed, early-payoff, promotional, and automatic-only history is excluded; without qualifying history the amount stays unknown. The tracker and cash-flow forecast label automatic estimates. Linked 0% APR payoff targets take precedence on their scheduled due dates; the recurring editor previews those date-specific amounts (including any balance outside active promotions), and history is a fallback only when no payoff target applies. New rule revisions apply next billing month or later; an individual amount override, confirmed amount, or recorded payment remains untouched.

In **Monthly tracker** and **Calendar**, choose a **Destination account** and select **Apply** to see the obligations payable to that account. Tracker totals reflect the filtered obligations. The account selection stays in place as you move between periods, including between Calendar's Month and Week views.

Calendar shows the remaining amount on Due, Preferred payment, and Autopay events. Daily and Monday–Sunday weekly subtotals show each event type separately and count unknown amounts. Weekly subtotals include any adjacent-month dates shown in that week. Both sets of subtotals follow the current account and event filters.

The Monthly tracker grand total counts each outstanding obligation in the filtered list once. Weekly subtotals use Monday through Sunday and group the obligations by their Due, Preferred payment, and Autopay dates. Use the eye icon on either page to choose which totals to show. Dueframe saves each page's choices in that browser.

In **Monthly tracker**, the payment target appears as text once posted payments cover the bill or you record an early payoff. You can still edit ordinary targets inline for unpaid and partially paid bills, including a confirmed zero with no posted payment.

**Accounts** starts with active accounts. Use the status filters to find inactive and deleted accounts. Deleting an account pauses its recurring schedule and keeps past obligations and payments available. Use **Deleted → Restore** to recover it as inactive.

On a credit card in **Accounts**, open **0% APR payoff** and add a promotion. Enter its expiration and the remaining promotional balance, or select **Use current card balance** if the full balance is covered. Set a **Promotion start date** to begin counting with the first due date on or after that date. Dueframe divides the balance by the remaining eligible due dates through expiration and rounds up to the nearest cent. Select **Link to recurring obligation** to use that obligation’s due dates and show the calculated **Interest-avoidance payment** in the tracker. The portion of the saved card balance outside active promotions stays on the next linked card due date. For an unlinked promotion, you can enter a monthly due day. Update the saved card balance or the separately tracked promotional balance as payments post.

When an obligation has an **Interest-avoidance payment**, Dueframe uses it as the payment target across the tracker, Overview, and payment entry. Posted payments reduce the amount still to pay. Edit the obligation to see the statement amounts and any manually entered target.

Open **Accounts → Statements** on a credit card to record the closing date, source, statement balance, minimum payment, and issuer Interest Saving Balance. These amounts remain tied to that statement. If you link it to a Monthly tracker entry, Dueframe uses the issuer Interest Saving Balance when the entry has no manual or promotional target.

Open **0% APR payoff → Add promotion** to add an introductory 0% APR, Equal Pay, or deferred-interest agreement. When several agreements are open, enter each agreement’s own balance. Equal Pay uses the issuer’s contractual installment and flags any remaining balance projected at expiration. A separate early payoff date shows the amount per due date to meet that goal and flags when the goal is near or missed. Linked agreements use the schedule through contractual expiration for the tracker’s payment target. The early payoff date is a separate planning goal.

## Forecast cash flow

Choose a **Paycheck source** in **Income** to see the next expected deposit above the **Monthly tracker**. Open obligations with due dates from today through payday show **Due by payday**. Dueframe skips deposits already recorded or matched to posted income. Clear the source in **Income** to turn off the badges. Archive an income source to stop future projections and hide it from the active income list and paycheck selector without deleting recorded deposits or transactions. Open **Archived / paused income sources** to edit or restore it; existing schedule dates and historical entries remain unchanged.

Under **Income**, add the usual take-home amount, destination checking or savings account, and first expected deposit date. Set a weekly, every-two-weeks, monthly, or one-time deposit. Record actual deposits against their expected dates to keep each deposit from being counted twice.

Posted **Earned income** and **Other income** transactions can also clear an expected deposit in the same account. The posted date must be within three calendar days and the amount within 10% of the estimate. Dueframe selects the closest amount, then the closest date, and leaves tied forecasts visible. Each match removes one projected deposit and any associated projected savings transfer. Dueframe adds the posted amount to the forecast's starting balance when it posted after the account's saved balance date.

Use **Income → Add savings transfer** to set a percentage for transfers from checking to savings on the deposit date. Use one active rule per checking account. In each income source’s settings, select **Include in automatic savings transfers** for the income you want to participate. When you record an eligible deposit, the transfer uses the received net amount and keeps the rate and savings destination in effect when you recorded it. Editing a received amount recalculates its transfer. Participation and rate changes apply to forecasts and newly recorded deposits.

Save a dated cleared balance for each account. Dueframe treats records posted on or before that balance date as included in the saved balance. It rolls forward later posted payments and received income and uses future expected deposits and cash outflows to show the next 30, 60, or 90 days. Scheduled and processing payments use their recorded dates. Open amounts use autopay, preferred payment, or contractual due dates, in that order. Card-funded bills are counted when the card payment draws from cash. Overdue cash payments are included today. Same-day outflows come before expected deposits so the forecast shows any gap before payday. Accounts with balances older than seven days show a refresh notice, and unknown amounts or funding assignments are called out separately.

On **Overview**, **Cash to pay** checks how much of the current billing month's remaining bills and card payments projected checking funds can cover on their payment dates. Any gap is shown separately as **Savings needed**, alongside the full payment total. If checking coverage cannot be projected, the card shows the monthly payment total and marks the forecast unavailable.

## Budget and track debt

In **Transactions**, add posted card purchases, cash expenses, and income. Use **Categories & rules** to match descriptions, optionally on a specific account. Set priority and an optional date tolerance for reconciliation. Use **Reconcile records** to link an existing transaction to a posted payment or received deposit, or add the transaction from that record. Bank matches within three calendar days are shown for explicit review; a different funding account is suggested only when the merchant or saved destination matches. Confirming a bank match preserves the imported classification, account and posted date, and aligns the recorded payment or receipt. Potential duplicates require explicit review before adding a distinct transaction. Ordinary bank imports without a saved destination are hidden from the default obligation-link list; use Show all eligible or link directly from Transactions. A linked record can be used once. If it changes, review the transaction before it returns to report totals.

In **Transactions**, open the type filter to select multiple types, or the amount filter for an exact unsigned value or an inclusive minimum/maximum range. Amounts match money in or out, and the type and amount filters can be combined. After editing or taking an action on a transaction, you return to the same month, filters, and page.

Credit card repayments show the funding account and the destination card in one row. Import review and **Transactions → Reconcile records** list possible matches with the same amount and posting dates within three business days, excluding weekends. In an import, choose **Pair with** to add the other side to a saved repayment or transfer. For two entries already saved, choose **Review merge**, **Merge repayment**, or **Merge transfer** and review the resulting direction and date. If two internal transfer entries point in opposite directions, start from the outgoing entry. Use **Delete transaction** and confirm to remove a mistaken entry from the ledger and reports. The import history records the deletion.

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
   - Use **Include future accounts** when creating or editing an agent to apply its existing data and write permissions to accounts created after you turn it on.
8. **Smarter imports and review workflow.**
   - Bank, PDF, and agent imports use classification rules and recurring patterns to prefill editable transaction types. Create rules or review suggested rules under **Transactions → Categories & rules**.
   - Saving a review keeps the completed import open. **Import History** opens **Awaiting review** when there are pending batches and **Reviewed** when the queue is empty.

Dueframe records payment information for planning and reconciliation. Its optional bank connection uses read-only consent. It has no payment execution controls.

## Set up reminders

Open **Reminders** to see open obligations due within the next seven days. Set the lead time to any number from 0 to 30 and choose whether overdue bills appear. A lead time of 0 starts with bills due today. Dueframe uses the same payment status, amounts, and interest-avoidance targets as the tracker.

For Android notifications on the home network, Dueframe can use the optional relay in `compose.ntfy.yaml` or an access-controlled topic on an existing self-hosted ntfy server. In the ntfy app, choose **Use another server** when adding the topic and enter the relay's HTTPS address. If ntfy skips the login prompt, add the read-only subscriber account in **Settings → General → Manage users** for that same address. For a private certificate, import the relay's public root PEM in **Settings → Advanced → Manage certificates → Add trusted certificate**. Keep the phone on the same home network as the Docker host and allow ntfy to show notifications. [ntfy Android setup](https://docs.ntfy.sh/subscribe/phone/)

In Dueframe, select **Send a daily ntfy notification** and set the time in **Reminders**. The default time is 9 a.m. Eastern. Dueframe sends a generic message on days with open reminders. Bill names and amounts stay in the signed-in app. If Docker starts after the set time, Dueframe can send later that day. The page shows the last delivery attempt. Dueframe makes at most one attempt per day to avoid duplicates after an interrupted delivery. Restoring a backup keeps the reminder schedule and turns phone delivery off until you enable it again.

### Run the optional home relay

The relay publishes HTTPS on port 8443 of `DUEFRAME_NTFY_LAN_IP`, separately from the main app. Reserve that LAN address on the router and keep port forwarding off. In the private `.env`, set the relay address and set `DUEFRAME_NTFY_CA_HOST_FILE` and `DUEFRAME_NTFY_TOKEN_HOST_FILE` to absolute file paths in a private directory. Then start `ntfy` and `ntfy-gateway` with `docker compose -f compose.yaml -f compose.ntfy.yaml up -d ntfy ntfy-gateway`. Copy `/data/caddy/pki/authorities/local/root.crt` from `ntfy-gateway` into the first file. Use `ntfy user`, `ntfy access`, and `ntfy token` in the `ntfy` container to create a read-only phone user and a write-only publisher on the `dueframe` topic. Store the publisher token in the second file. Preserve the relay's two Docker volumes for user credentials and certificate trust. [ntfy access control](https://docs.ntfy.sh/config/#access-control)

Set `DUEFRAME_NTFY_TOPIC_URL=https://ntfy-gateway:8443/dueframe` and run `docker compose -f compose.yaml -f compose.ntfy.yaml up -d --build`. To use the same files with plain `docker compose` on this installation, set `COMPOSE_PATH_SEPARATOR=,` and `COMPOSE_FILE=compose.yaml,compose.ntfy.yaml` in the private `.env` file. Docker Desktop starts the relay with the rest of the Dueframe group.

**Automatic bank refresh:** In Bank connections, opt into a daily refresh (default 5 AM Eastern) and optionally a generic ntfy notification no earlier than 8 AM Eastern. Enabling after today's refresh time starts the next morning. The bank worker uses the same read-only import path; the reminders worker sends at most one bank activity notification per day, only if newly staged transactions from that day's scheduled refresh still await review. Existing pending reviews alone do not trigger another phone alert, and no transactions are automatically accepted. A persistent in-app notice counts all bank transactions awaiting review (including older imports), independently of ntfy or the refresh schedule, and links straight to the pending Import History. It disappears when all bank rows are reviewed or removed. An interrupted refresh resumes from its saved request; existing batches are not counted as new. Notifications never include bank, merchant, balance or amount details. Restoring a backup turns off automatic refresh and notifications until re-enabled.

For an existing ntfy server, set `DUEFRAME_NTFY_TOPIC_URL` to the full topic URL and `DUEFRAME_NTFY_TOKEN` to its publishing token in the private `.env` file. Use HTTPS with a certificate trusted by the Dueframe container. Run `docker compose up -d` to apply those settings. [ntfy publishing and authentication](https://docs.ntfy.sh/publish/)

## Connect a bank with the free Plaid Trial

Plaid's free Trial plan for eligible U.S. and Canadian teams allows up to 10 live connections. Removed connections still count toward the limit. Confirm the Dashboard shows **Trial** before configuring Dueframe. Capital One is listed for transactions, with renewed consent required after one year. The first real sign-in is needed to verify coverage for the specific account. [Plaid Trial terms](https://plaid.com/docs/account/billing/#trial-plans) · [Plaid US coverage](https://plaid.com/docs/institutions/) · [Capital One requirements](https://plaid.com/docs/link/oauth/)

Each installation uses the Client ID and **Production secret** from its own free Trial team. Put the Production secret in a private file outside the checkout. Set `DUEFRAME_PLAID_CLIENT_ID` and set `DUEFRAME_PLAID_SECRET_HOST_FILE` to that file's absolute path in the local `.env`. Keep both keys out of Git. Add `compose.plaid.yaml` to the existing Compose file list and run `docker compose up -d --build --wait`. Use `COMPOSE_PATH_SEPARATOR=,` and `COMPOSE_FILE=compose.yaml,compose.plaid.yaml`, or `COMPOSE_FILE=compose.yaml,compose.ntfy.yaml,compose.plaid.yaml` if you also use the home notification relay. [Plaid API Keys](https://dashboard.plaid.com/developers/keys)

In **Import & export → Bank connections**, start a sign-in, approve a bank login through Plaid, then return to Dueframe and select **Check connection**. Use **Add another bank** for each additional institution. The approval stays on Plaid's hosted page. Dueframe checks completion from its own server and needs no inbound webhook or public hostname. Access tokens stay in the private Docker app volume and are excluded from export ZIPs and JSON. [Plaid Hosted Link](https://plaid.com/docs/link/hosted-link/)

Select **Load bank accounts** under the institution you want to review, then match a USD checking, savings, or credit account to a Dueframe account of the same type. Preview seven or 30 days of posted activity. Your usual review screen flags overlaps and keeps repeated source transactions from being added twice. Compare the first batch with the bank before committing. Each bank has a **Disconnect** control that revokes its own login while keeping reviewed imports. Use a separate debug instance with `DUEFRAME_PLAID_MODE=sandbox` and a Sandbox secret file for fictional accounts.

Use **Save account match** to prepare an account for refresh without previewing it first. **Refresh all connections** updates the saved current balance and its effective date for each matched account when Plaid returns a usable balance. It also checks the last 30 days of posted activity and queues new activity for review. Start a refresh from **Bank connections** or **Import History**. Both pages show queued, running, completed, or failed status; the progress bar shows connections processed once the total is known, with account and review counts. You can leave the page while the worker continues. Review imported activity in **Import History**. Dueframe keeps your saved balance if Plaid cannot supply one or returns one with an earlier date. Unmatched accounts appear with a prompt to match them.

For a credit-card connection that already has Plaid Liabilities enabled, refresh also checks the issued statement balance, contractual minimum and next due date. A bank-reported statement attaches automatically only to a unique matching due date; otherwise it remains in the account's Statements list for manual linking. It never overwrites an issuer/manual statement or changes the contractual date, and a linked promotional payoff remains the planning target (at least the bank minimum). Dueframe never silently requests new product permissions during a refresh. The first statement request can activate Liabilities only after it was included in initial linking or explicitly authorized; confirm the free Trial plan before granting access. Liabilities availability depends on the institution and consent. New connections request Liabilities where the institution and linked account support it. Dueframe retains the initial availability and most recent check on the linked credit account’s details. Existing connections needing additional consent, or connections where the bank did not offer statement details, can use **Enable statement amounts** after confirming the free Trial plan. If coverage was unavailable, it is unlikely to change frequently; retry only if you believe support has changed. Unknown coverage can be checked without requesting permissions. Complete Plaid reauthorization and choose **Check connection** within the same bank card for each eligible bank. After all authorizations, select **Refresh all connections** once (or let the next scheduled refresh run). No duplicate bank login or additional refresh is created by consent. Unsupported institutions keep using estimates. [Liabilities](https://plaid.com/docs/liabilities/) · [Billing](https://plaid.com/docs/account/billing/).

Open **Rename connection** on a bank’s card, enter the name you want to see in Dueframe, and select **Save name**. The name is saved locally. Your bank sign-in and account matches stay in place.

## Review import history

Open **Import & export → Import History** for the review queue. It opens **Awaiting review** if any bank, PDF, or agent batches are pending across your accounts. It opens **Reviewed** when the queue is empty. Saving a review keeps the completed batch open, and its **Import History** link uses the current queue to choose a tab. All three tabs are always available. Use **Deleted imports** to restore removed batches.

The type dropdown uses the highest-priority matching classification rule. When no rule matches, Dueframe can suggest a type from prior reviews. It looks for the same account, description, and source type on at least three separate posted dates with agreement on the saved type, including custom types and later corrections. The original type supplied by the source is the default when history disagrees. You can change the type before saving.

Open **Transactions → Categories & rules** to create a rule manually or review, edit, approve, or dismiss a suggested rule. Suggested rules start with an exact match for the account, full description, and source type. Dismissing a suggestion also stops that pattern from prefilling types. Explicit rules still apply.

## Filter and reconcile transactions

When you open an edit or detail form from another Dueframe view, saving or canceling returns to that view with its original filters, month, page, nested navigation and scroll position intact. Reloads and same-page actions also preserve the working position and expanded sections in the current browser tab. Explicit main-menu navigation starts at the top, and a new view does not inherit another view’s position. Bank statement authorization stays in the corresponding bank card. Invalid submissions stay in the form. Workflows that still need an import review or a one-time agent token keep that required step visible.

In **Transactions**, selecting a custom main type includes its subtypes, including archived subtypes with historical transactions. Selecting a subtype on its own shows that subtype. A built-in type continues to include all transactions with its accounting behavior.

Open **Link obligations** on a posted transaction or select the transaction under **Reconcile records**. If the transaction has no destination account, choose one and Dueframe saves it with the match. The destination and the built-in accounting type must match. Custom types and subtypes can match when they share that accounting type.

Enter amounts to split one posted payment across open obligations. Partial amounts and an unallocated remainder are allowed. If a payment is already scheduled or processing, review it in **Payment history**. You can also link two or more existing posted payments from the same funding account. They must cover at least two obligations, add up to the transaction total, and fall within the reconciliation date tolerance. The transaction and each recorded payment keep their original posting dates.

Use **View linked obligations** to see the payment and allocation amounts. If a payment changes or is reversed, Dueframe marks the transaction **Source changed** and sets it aside for report review. **Keep as manual** releases the links and retains the payment history.

## Record an early payoff

For a Loan or Buy now, pay later obligation, open its details in **Monthly tracker** or **Obligations** and choose **Record early payoff**. Select an existing posted payment or enter the amount you paid and the posting date. Confirm that the payment settled the obligation. Enter the remaining scheduled total if you want **Payment history** to show the savings.

After payoff, outstanding installments through the payoff date show **Paid off**. Later installments for that schedule and destination are omitted from planning. Earlier payments remain in history. Scheduled and processing records stay in the forecast until you update their status. **Payment history** flags them for review.

Use **Undo early payoff** to reopen installments while keeping the payment posted. **Reverse record** reverses the payment and reopens installments.

## Import downloaded PDF statements

Open **Import & export → Import PDF statement**, select the account, and upload the institution’s original PDF. The upload screen lists the supported table formats. Compare the preview and page references with the PDF. For an overlap, choose the existing transaction to link, skip the row, or confirm that it is distinct. A bank closing balance becomes a dated snapshot. A credit-card summary becomes a statement. Review those amounts against the original before saving.

The parser runs locally. Downloaded text PDFs up to 8 MB and 60 pages are accepted. Scanned and encrypted statements need a downloadable text or unlocked copy from the source. Supported formats are layout-based. A format change at an institution can require a new parser. Download the original from the import. **Delete original PDF** removes the file from all imports that share it and keeps the saved ledger records. Upload the same PDF to its account to restore the original. JSON exports include import records and provenance. Full ZIP backups also carry the original files while present.

For a combined Capital One 360 statement, select the matching checking or savings account on upload. Dueframe previews just that account type and verifies its running balance. You can upload the same PDF for the other account type separately.

Use **Delete statement import** on a preview or reviewed import to move it to **Deleted imports**. Restore it from that list to reopen the import. Transactions and balances already posted stay in your records.

## Connect an AI agent

### Create a local agent

1. In Dueframe, open **Import & export → Manage agents → Add an agent**. Name the agent, select its authorized accounts, and check the data it can read. For a first test, select one account and **Transactions**, and leave each write action **Disabled**. Leave both **Hosted OAuth** fields blank.
2. Save the agent and copy the **MCP endpoint** and **Bearer token**. Dueframe shows the token value once. Keep it private and use a separate token for each agent. Use **Revoke** if you need to replace a lost or shared token, then create an agent with the intended permissions again.
3. In your MCP client, add a **Streamable HTTP** server using the endpoint copied from Dueframe. A local endpoint might be `https://127.0.0.1/agent/mcp`. The client must be able to reach the address shown and trust the Dueframe HTTPS certificate. Follow [Start on Windows](#start-on-windows) for certificate setup. For a client on another device, use your installation's configured LAN address.

### Set up Codex on Windows

1. Search Windows for **Edit environment variables for your account**. Under **User variables**, create `DUEFRAME_MCP_TOKEN` and paste the bearer token into its **value**.
2. In Codex's MCP server setup, enter the Dueframe URL. In **Bearer token environment variable**, enter only the variable name `DUEFRAME_MCP_TOKEN`. Keep the token value in the Windows user variable.
3. Fully quit and reopen Codex so it reads the new variable. Ask, “Which Dueframe accounts can you see?” The `list_accounts` tool should return the accounts you selected. If the server returns `401`, check that Codex can read the Windows user variable and that the token belongs to an active agent grant.

If you use the Codex CLI, register the server with the same variable name and the endpoint from Dueframe:

```powershell
codex mcp add dueframe --url https://127.0.0.1/agent/mcp --bearer-token-env-var DUEFRAME_MCP_TOKEN
```

### Include future accounts

Turn on **Include future accounts** when adding or editing a grant to give that agent its configured data and write permissions on accounts created afterward. The option starts off for every grant. Select earlier accounts under **Authorized accounts**. Turning the option off removes automatic access immediately. To keep access to any of those accounts, select them explicitly before saving. Turning it back on applies only to accounts created after that save.

### Review agent activity

Use **Review before applying** to approve proposed changes in **Changes & review**, or select **Direct writes** for individual actions you want the agent to apply immediately. **Submit imports for owner review** queues structured records in **Import History** for an authorized account. To let an agent read imported activity, save the reviewed transactions first. **Changes & review** shows approval status and before and after values. Full backups preserve the audit trail, and restoring an instance revokes the copied grants.

The MCP service supports Streamable HTTP for protocol revisions 2026-07-28, 2025-11-25, and 2025-06-18. Use `list_accounts` and `list_categories` for IDs, `get_records` for bounded reads, and `analyze` for account-level forecast and budget calculations. Monetary results use USD cents. Budget limits are global, and spending analysis is restricted to the requested authorized account. Use record revisions for updates and a fresh request ID for each new change. Retry the same intent with its original request ID. [MCP transport specification](https://modelcontextprotocol.io/specification/2026-07-28/basic/transports/streamable-http)

### Hosted agent pilot

Hosted access is off in the standard Compose deployment. Use a synthetic installation and a dedicated hostname with public HTTPS for the pilot. Configure a trusted OAuth authorization server and pre-register the hosted client on it. The provider’s token introspection must return an active token, its client ID and subject, an expiry, the `dueframe.agent` scope, and the exact hosted MCP URL as the audience. Grant that client and subject in Dueframe after the hosted endpoint is configured. The public hostname serves the MCP endpoint and OAuth resource metadata. The regular UI, exports, and PDF downloads stay on the private hostname. [MCP authorization specification](https://modelcontextprotocol.io/specification/2026-07-28/basic/authorization)

Set `DUEFRAME_AGENT_HOST`, `DUEFRAME_AGENT_OAUTH_ISSUER`, `DUEFRAME_AGENT_OAUTH_INTROSPECTION`, and `DUEFRAME_AGENT_OAUTH_CLIENT` in the pilot environment. Set `DUEFRAME_AGENT_OAUTH_SECRET_FILE` to an absolute path to the introspection client secret outside the checkout. The Compose override mounts the file as a secret. Use the normal Compose files plus `compose.hosted-agents.yaml` for this pilot. Verify OAuth discovery, tenant scope, revocation, and rejection of private routes with the hosted client before configuring the live instance. A private installation can continue to use local agent tokens without an OAuth provider.

## Existing behavior to preserve

Roadmap work must preserve the behaviors below. If a change would alter a behavior the owner requested, explain the change and get approval before implementing it.

- Keep the live Docker installation separate from synthetic demo data. Preserve dark mode and the workbook review and setup guide.
- Show account fields by kind. Keep custom kinds, Utility provider and Buy now, pay later classifications, account status filters, and recoverable account deletion.
- Support monthly, weekly, and every-two-weeks schedules. Keep paired day and month-offset fields together on the recurring obligation form.
- Count promotional due dates from the optional start date through expiration, including a due date on expiration day. Preserve the live card balance option, the link to recurring obligations, and the balance outside promotions on the next linked due date.
- Use the interest-avoidance target throughout payment planning and recording. Apply posted payments to the outstanding amount. Keep the Monthly tracker action labeled **Record payment**.
- Hide inactive obligations from Calendar and Overview. Hide entries marked **Not applicable** from Overview and all Monthly tracker filters, counts, and totals.

## Backups, exports, and upgrades

The backup service produces a daily ZIP after 3 a.m. Eastern while the Docker host is running. It catches up the same day after the next startup. After writing a scheduled ZIP, Dueframe keeps backups from today and the previous 29 calendar days and always keeps at least the two newest backups. This applies to scheduled and on-demand ZIPs in the configured backup folder. For longer retention, save a private copy outside that folder.

ZIP backups contain the database, including the owner login and password hashes, and any original workbooks and PDFs present at the time. Restoring an archive brings back the files included in that archive. Restrict access to the backup directory. Use **Import & export** for CSVs and a versioned JSON export of domain records. Load JSON into an empty instance.

For enrolled Docker installations, sign in as owner and open **About → Updates** to check for and install a stable release. See the [host updater guide](docs/updates.md) for enrollment and recovery.

Create an on-demand backup before an upgrade. The `docker compose run` form lets the backup run even if the app is currently stopped.

```powershell
docker compose run --rm --no-deps web python manage.py backup_dueframe
docker compose up -d --build
```

To verify a backup in an isolated instance, use a separate Compose project name with a separate local environment file and unused bind address, or use the development commands below with a fresh `DUEFRAME_DATA_DIR`. For a live restore, stop the app and its background services first and pass a ZIP filename from the configured backup directory. An existing database is backed up before it is replaced. Unfinished bank refreshes are cleared from the restored copy.

```powershell
docker compose stop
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

### Test working-context continuity

The viewport regression suite runs in GitHub Actions using a disposable synthetic database. For local tests, install Playwright for Node with Chromium, run `PYTHONPATH=. python tests/browser/workspace_fixture.py` and in another terminal run `node tests/browser/workspace.cjs`. It checks bank consent, repeated refreshes, expanded sections, filtered edit/save and Back at desktop and phone widths. It never connects a real bank.

### Maintain the illustrated guide

Keep required instructions visible. Use the [GOV.UK guidance on revealing details](https://design-system.service.gov.uk/components/details/) and [Carbon guidance on interactive help](https://carbondesignsystem.com/components/toggletip/usage/) for optional explanations. Give longer instructions a readable line length following [USWDS typography](https://designsystem.digital.gov/components/typography/). Let related controls share wide rows and [reflow on narrow screens](https://www.w3.org/WAI/WCAG22/Understanding/reflow.html).

The guide text lives in `ledger/setup_guidance.py`. To regenerate the images, use the development Python environment with Node.js, Playwright for Node and its headless Chromium installed. Run `python -m demo.guide` and inspect the resulting PNGs in `ledger/static/ledger/guide/`. The generator creates a temporary review database, renders the actual Django templates with a fictional ledger, simulates the bank picker and serves the browser only local test pages and static assets. It accepts no installation address. Keep [screenshots focused on the relevant controls](https://developers.google.com/style/images) and never substitute captures from an owner session.

Run `python -m demo.guide --check` for browser checks across phone, tablet and desktop widths in both system color schemes and Clara’s Ledger. This leaves the guide images unchanged. Run `python -m demo.clara` to check the theme picker, keyboard controls and image fallbacks and save synthetic previews in `.local/clara-review/`.
