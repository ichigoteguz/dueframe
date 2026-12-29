"""Context for the shared edit form and its less familiar settings."""

FORM_HELP = {
    'AccountForm': (
        'What belongs in Accounts?',
        'Add the account you pay from and the company or card you pay as separate entries. '
        'For example, choose Checking for the source of a bank payment and Utility provider for the electric company. '
        'Kind determines which fields appear.',
        (('accounts', 'Manage accounts'), ('definitions', 'Recurring obligations')),
    ),
    'AccountForm.kind': (
        'Choosing a kind',
        'Choose Add a new kind… to save a label you can reuse. Use fields for selects the underlying account type. '
        'For example, a custom Internet provider can use the Utility provider fields.',
        (),
    ),
    'AccountForm.balance': (
        'Which balance should I enter?',
        'Use a cleared balance and the date it was accurate. The forecast assumes activity through that day is included. '
        'For a card, enter the amount owed. A statement balance is a separate snapshot at closing.',
        (('forecast', 'Cash-flow forecast'),),
    ),
    'RuleForm': (
        'How schedules work',
        'Create a schedule for a repeating bill. Each due date gets its own tracker entry. '
        'Changes to an established schedule start next billing month or later. '
        'For a one-time correction, edit the individual bill in Monthly tracker.',
        (('tracker', 'Monthly tracker'), ('obligation_new', 'Add a one-time obligation')),
    ),
    'RuleForm.frequency': (
        'When does a bill repeat?',
        'Monthly bills use a day and a month offset for each date. Weekly and every-two-weeks bills repeat from the first due date. '
        'The manual recurring amount applies to each occurrence; automatic estimates average up to six completed occurrences. The final billing month includes its remaining dates.',
        (('calendar', 'See dates on Calendar'),),
    ),
    'route': (
        'Which payment route?',
        'For a bill paid from checking, choose Cash-funded bill. For a purchase charged to a credit card, choose Card-funded bill. '
        'Choose Card payment for money sent to the card issuer. This keeps the purchase from counting twice in cash flow.',
        (('accounts', 'Funding and destination accounts'), ('forecast', 'Cash-flow forecast')),
    ),
    'ObligationForm': (
        'Editing an individual bill',
        'The billing month groups the bill in Monthly tracker. Its due date can fall in another month. '
        'Use Preferred payment date for your plan and Autopay date for a withdrawal arranged with the biller. '
        'Saving here never sends money.',
        (('calendar', 'Calendar'), ('definitions', 'Change future bills')),
    ),
    'ObligationForm.confirmed': (
        'Expected, confirmed or zero?',
        'Expected is your estimate. Enter the confirmed amount when the bill arrives. Zero means you verified that nothing is due. '
        'Leave both amounts blank when you do not know the amount yet. Record any payment separately.',
        (('payments', 'Payment history'),),
    ),
    'ObligationForm.target': (
        'Which amount will I see in the tracker?',
        'A linked promotion can calculate this payment. Otherwise a manual interest-avoidance amount takes priority over a linked '
        'statement’s Interest Saving Balance. Posted allocations reduce the remaining target. The minimum is kept separately.',
        (('tracker', 'Compare payment targets'),),
    ),
    'PromotionForm': (
        'How does the plan calculate payments?',
        'For a 0% APR balance, Dueframe divides the remaining amount across eligible due dates through expiration, rounding up to cents. '
        'Equal Pay uses the contractual installment. Use each agreement’s own balance when several apply.',
        (('definitions', 'Find the card’s schedule'), ('tracker', 'See payment targets')),
    ),
    'PromotionForm.expires_on': (
        'Expiration and early payoff',
        'Use the deadline on the agreement. A due date on the expiration day counts. The optional early payoff date shows a separate '
        'goal. Linked tracker payments still use the contractual expiration.',
        (),
    ),
    'CardStatementForm': (
        'Recording a statement',
        'Use the closing date to identify the statement and the issuer’s due date for its deadline. '
        'Only fill in Interest Saving Balance if the issuer provides it. Link the matching bill to use that amount in planning.',
        (('tracker', 'Monthly tracker'), ('statement_imports', 'Import a PDF statement')),
    ),
    'IncomeScheduleForm': (
        'Planning deposits',
        'Use the date the money should reach checking or savings. Each expected deposit contributes to the forecast. '
        'When it arrives, record the actual amount against the expected date so it only counts once.',
        (('income', 'Choose a paycheck source'), ('forecast', 'Cash-flow forecast')),
    ),
    'IncomeReceiptForm': (
        'Matching an expected deposit',
        'Enter the amount that reached the account and the actual deposit date. This replaces the estimate for that occurrence. '
        'Eligible savings transfers use the amount received.',
        (('income', 'Review deposits'),),
    ),
    'SavingsTransferForm': (
        'Which deposits count?',
        'Choose one active rule per checking account. Enable automatic savings transfers on each participating income source. '
        'For example, a 10% rule on a $950 deposit records $95 for savings. Move the money through your bank.',
        (('income', 'Manage income sources'), ('forecast', 'Check the projection')),
    ),
    'TransactionForm': (
        'Recording posted activity',
        'Use the date and amount shown by your bank. The type controls how reports count the entry. '
        'Choose a spending category to compare it with your budget. If you already recorded the payment, reconcile the two records.',
        (('reconciliation', 'Reconcile records'), ('classification', 'Categories & rules')),
    ),
    'SpendingCategoryForm': (
        'What is a category?',
        'Categories group spending across accounts. For example, put supermarket purchases in Groceries and give that category a monthly limit.',
        (('classification', 'Set up a matching rule'), ('budgets', 'Budgets & reports')),
    ),
    'ClassificationRuleForm': (
        'How will this rule match?',
        'A description fragment can match several merchants. Narrow it to one account or use the full description with a source type '
        'for an exact import match. When rules overlap, the lowest priority number wins.',
        (('classification', 'Compare existing rules'), ('import_history', 'Review imports')),
    ),
    'TransactionTypeForm': (
        'Main type or subtype?',
        'Choose Main type to define how the entry affects totals. Select an existing parent to group a subtype under it. '
        'For example, a Transit subtype of Expense counts as spending.',
        (('transaction_types', 'Manage transaction types'),),
    ),
    'MonthlyBudgetForm': (
        'How a limit is used',
        'Choose a category and a calendar month. The report compares posted spending in that category with this limit across accounts. '
        'Scheduled payments are tracked separately.',
        (('classification', 'Manage categories'), ('transactions', 'Check posted transactions')),
    ),
    'ReceivableForm': (
        'Money owed to you',
        'Track an original amount owed and repayments separately from your bank balance and liabilities.',
        (),
    ),
    'ReceivableScheduleForm': (
        'Plan expected repayments',
        'Set the first payment due date and repeat frequency. Enter a fixed installment amount or select automatic calculation with a final due date. '
        'Calculated installments divide the balance to the cent, including the first and last dates. For a non-aligned deadline the final installment lands on the deadline. '
        'Recorded repayments count toward the oldest installments first. '
        'Use the outstanding-balance basis to keep earlier recorded payments outside a new schedule. Removing a plan keeps all actual repayments.',
        (),
    ),
    'RepaymentForm': (
        'Record a repayment',
        'Record money received; edit or void mistaken entries. Only active repayments reduce the remaining amount.',
        (),
    ),
    'DebtPlanForm': (
        'Choosing a debt type',
        'Use revolving for a card or conventional for a loan that accrues interest on its remaining balance. '
        'For precomputed debt, enter the scheduled installment and number of payments left. Check your lender’s terms first.',
        (('accounts', 'Update the saved balance'), ('debts', 'Debt plans')),
    ),
    'PayoffQuoteForm': (
        'What belongs in a payoff quote?',
        'Copy the lender’s payoff amount, issue date and last valid day. Keep the quote reference so you can check it later. '
        'A quote does not change the account balance or record a payment.',
        (('debts', 'Debt plans'), ('payments', 'Payment history')),
    ),
    'AgentGrantForm': (
        'Choosing agent permissions',
        'For a first test, select one account, check Transactions under Readable data and leave each write action disabled. '
        'Review before applying sends proposed changes to Changes & review. Direct writes can change records immediately.',
        (('agents', 'Review agent activity'), ('https://github.com/ichigoteguz/dueframe/blob/main/README.md#connect-an-ai-agent', 'Agent setup instructions')),
    ),
    'AgentGrantForm.stage_import': (
        'What can the agent submit?',
        'An agent with this permission can queue records for an authorized account. Inspect the proposed entries and overlaps in Import History '
        'before you save the review.',
        (('import_history', 'Import History'),),
    ),
    'login': (
        'Signing in to Dueframe',
        'Use the owner login created for this installation. Connect to your home network or home VPN and check the private address. '
        'Only enter bank credentials on the hosted Plaid or bank page when connecting an account.',
        (('https://github.com/ichigoteguz/dueframe/blob/main/docs/install-windows.md', 'Installation guide'),),
    ),
}
