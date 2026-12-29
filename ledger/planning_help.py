"""Contextual guidance for planning and reviewing ledger activity."""

PLANNING_HELP = {
    'plan_overview': (
        'Reading the overview',
        'Monthly completion counts bills that are paid, paid off or confirmed at zero, including historical '
        'workbook completions. The lists below show a selection of records. Overdue bills can come from earlier months.',
        (('tracker', 'Review this month'),),
    ),
    'plan_cash': (
        'What cash needs to cover',
        'This month’s cash-funded bills and card payments include estimates. Dueframe checks combined checking '
        'funds before each day’s deposits. Any gap appears separately. If dates or balances are missing, '
        'you may see only the full amount due.',
        (('forecast', 'Check individual balances'), ('accounts', 'Update accounts')),
    ),
    'plan_deposits': (
        'Projected checking balance',
        'This preview combines active checking accounts and adds expected checking deposits. Savings deposits '
        'leave that number unchanged. It excludes upcoming bills and applies savings transfers after the day’s '
        'deposits. Use the forecast to see each account after bills.',
        (('income', 'Review deposits'), ('forecast', 'See cash flow')),
    ),
    'plan_close': (
        'Statement close or due date?',
        'Statement close ends a billing period. Statement generation is when the issuer prepares the statement. '
        'Due marks the payment deadline. Open the bill to check its dates, or choose Statements on a credit '
        'card to enter the issuer’s figures.',
        (('accounts', 'Find the card'), ('calendar', 'Compare dates')),
    ),
    'plan_routes': (
        'Which account pays?',
        'A cash-funded bill draws directly from checking or savings. A card-funded bill goes on a credit card. '
        'Only the payment to the card draws cash later. Check unclassified routes and unknown amounts before '
        'relying on cash totals.',
        (('forecast', 'Review cash outflows'), ('definitions', 'Edit recurring routes')),
    ),
    'plan_tracker': (
        'Reading a tracker row',
        'Save the confirmed amount for this bill. A blank leaves any estimate in use. Enter zero when nothing '
        'is due. An interest-avoidance target takes precedence. Only posted payments reduce Remaining. '
        'Use the eye button to choose totals for this browser.',
        (('definitions', 'Manage recurring bills'), ('payments', 'Check payment status')),
    ),
    'plan_payment_actions': (
        'Post or record a payment?',
        'Post records the full remaining amount as posted today. Use Record payment for a partial amount, '
        'a different date or a payment still in progress. If you already scheduled it, update the existing '
        'record in Payment history. Dueframe never sends money.',
        (('payments', 'Review payments'),),
    ),
    'plan_weeks': (
        'Reading weekly totals',
        'Each column groups the filtered bills by a different date, Monday through Sunday. One bill can appear '
        'in several columns or weeks. Use the grand total to count each open bill once. Unknown amounts '
        'appear as a count.',
        (('calendar', 'Compare event dates'),),
    ),
    'plan_calendar': (
        'One bill, several dates',
        'Due is the deadline. Preferred payment is your planned date. Autopay is the scheduled withdrawal. '
        'One balance can appear under all three. Statement dates never add to totals. Weekly totals include '
        'adjacent months. Use the eye button to choose which totals appear here.',
        (('tracker', 'See each bill once'), ('reminders', 'Set due date reminders')),
    ),
    'plan_reminders': (
        'Which bills appear?',
        'Reminders use the due date even if you plan to pay earlier. A scheduled or processing payment can '
        'still appear until it posts. If a bill is missing, check its due date and any unverified amount '
        'in the tracker.',
        (('calendar', 'Check deadlines'), ('payments', 'Update a payment')),
    ),
    'plan_reminder_settings': (
        'Choose a reminder window',
        'Enter 0 for bills due today or 7 for today through the same day next week. Select Include overdue bills '
        'to see earlier unpaid bills. With phone delivery enabled, Dueframe tries once per day when reminders '
        'are open, at or after the chosen Eastern time.',
        (('tracker', 'Review bills'),),
    ),
    'plan_payments': (
        'Update an existing record',
        'Use Mark processing when a payment starts and Mark posted when it clears. Enter the matching date '
        'first. Cancel record removes a pending payment from the forecast. Reverse record reopens the amounts '
        'a posted payment covered. These actions only change Dueframe.',
        (('tracker', 'Check remaining amounts'), ('reconciliation', 'Match posted records')),
    ),
    'plan_record': (
        'Choose the state and date',
        'Destination receives the money. Funding is where it comes from. For Scheduled, enter the planned date. '
        'For Processing, enter the date the payment started. For Posted, enter the date it cleared. Update '
        'pending payments in Payment history.',
        (('payments', 'Check existing payments'),),
    ),
    'plan_allocate': (
        'Split a payment',
        'For a $90 payment covering two bills at the same destination, allocate $60 to one and $30 to the other. '
        'Choose each bill once. A partial allocation is fine. Only allocated amounts reduce the corresponding '
        'bills after posting.',
        (('tracker', 'Review open amounts'),),
    ),
    'plan_payoff': (
        'What changes after payoff?',
        'For a recurring loan, outstanding installments through the payoff date close and later ones leave '
        'the plan. Enter the total of the installments left before payoff to compare it with the actual payment. '
        'Undo early payoff reopens installments and keeps the payment posted.',
        (('payments', 'Review payment history'), ('debts', 'Find a lender quote')),
    ),
    'plan_paycheck': (
        'Choose a paycheck source',
        'Pick the income source that sets your next payday in Monthly tracker. The tracker highlights open '
        'bills due from today through that deposit date. Choose No paycheck source and save to remove the '
        'highlights. Other active income still contributes to the forecast.',
        (('tracker', 'Check upcoming bills'), ('accounts', 'Manage deposit accounts')),
    ),
    'plan_savings': (
        'How savings transfers work',
        'Set one active rule per checking account and include the income sources it applies to. A 10% rule '
        'on a $500 net deposit puts $50 in projected savings. Recorded deposits keep the rate and destination '
        'in effect when you recorded them. Dueframe does not move funds.',
        (('forecast', 'View projected transfers'),),
    ),
    'plan_expected': (
        'Why a deposit may disappear',
        'Recording a deposit clears its expected date. Posted earned or other income can also clear it when '
        'the account matches, the date is within three days and the amount is within 10%. Dueframe leaves '
        'equally likely matches visible.',
        (('transactions', 'Check posted income'), ('reconciliation', 'Match received deposits')),
    ),
    'plan_forecast': (
        'How payment dates are chosen',
        'Scheduled and processing payments use their recorded dates. For the rest of a bill, Dueframe uses '
        'autopay first, then the preferred payment date, then the due date. Past outflows still owed appear '
        'today. Card charges affect cash when the card is paid.',
        (('tracker', 'Review bill amounts'), ('payments', 'Update pending payments')),
    ),
    'plan_opening': (
        'Where the forecast starts',
        'Use a cleared balance and its date. Dueframe treats activity through that date as included. It then '
        'accounts for later posted payments, received or matched deposits and recorded savings transfers. '
        'Update the saved balance to reflect other account activity.',
        (('accounts', 'Review dated balances'), ('income', 'Check received deposits')),
    ),
    'plan_transactions': (
        'Reading the Record column',
        'Manual means the transaction has no linked payment or deposit. Reconciled means the records match. '
        'If a source changes, reports set the entry aside. Keep as manual removes the link, retains the '
        'original payment or deposit and returns the transaction to reports.',
        (('budgets', 'Review reports'), ('import_history', 'Find imported records')),
    ),
    'plan_filter_types': (
        'Select multiple types',
        'Choose one or more types and apply the filter. A built-in type includes custom entries with the '
        'same accounting behavior. A custom parent includes its subtypes, even removed ones. Select a subtype '
        'alone to narrow the results.',
        (('transaction_types', 'Manage types'),),
    ),
    'plan_types': (
        'Types and subtypes',
        'A type controls how a transaction counts in reports. For example, a Meals subtype under Expense '
        'counts as spending. Existing records keep removed types. Restore a type to make it available for '
        'new entries again. Use categories to set spending limits.',
        (('classification', 'Manage categories'), ('budgets', 'View reports')),
    ),
    'plan_classification': (
        'Types, categories and rules',
        'A type describes how money moved. A category groups spending for a budget. For example, a rule for '
        'a supermarket could suggest the Expense type and the Groceries category. Give a specific rule a '
        'lower priority number than a broad match.',
        (('transaction_types', 'Manage types'), ('budgets', 'Set category limits')),
    ),
    'plan_suggestions': (
        'How suggestions are found',
        'Dueframe looks for the same account, description and source type with a consistent saved type on '
        'at least three posted dates. Review rule lets you adjust the match. Dismiss also stops that pattern '
        'from prefilling future imports. Explicit rules still apply.',
        (('import_history', 'Review imports'),),
    ),
    'plan_reconcile': (
        'Which action should I use?',
        'Merge two transaction rows for the same transfer or card payment. Link a transaction to an existing '
        'payment or deposit to reconcile it. If you only have the payment or deposit, first check for an '
        'existing transaction before using Add from record.',
        (('transactions', 'Check transactions'), ('payments', 'Check payments')),
    ),
    'plan_unreconciled': (
        'Why is a match missing?',
        'Check the account, amount, direction and posted date. A record can only be linked once. Most matches '
        'need the same date unless a classification rule allows a difference. Bank imports also offer explicitly confirmed nearby matches within three days, including a different funding account only when the merchant or saved destination matches. Card repayment matches can span '
        'three business days.',
        (('classification', 'Review date tolerances'), ('income', 'Check deposits')),
    ),
    'plan_link': (
        'Apply a transaction to bills',
        'Choose the account that received the payment. It must match the transaction type. Allocate the '
        'amount to create a posted payment, or select existing payments if you already recorded them. '
        'For a single existing payment, use Reconcile records.',
        (('reconciliation', 'Reconcile records'), ('payments', 'Check payment history')),
    ),
    'plan_recorded': (
        'Which payments can I link?',
        'Payments must share the funding account and destination, fit the date tolerance and be available '
        'to reconcile. Linking several payments to one transaction preserves their original posting dates. '
        'Check scheduled payments before creating a new payment.',
        (('payments', 'Check payment status'), ('classification', 'Review date tolerances')),
    ),
    'plan_linked': (
        'Review the linked amounts',
        'Compare each payment with the amounts applied to individual bills. A payment can have an unallocated '
        'remainder. If a payment changes, reports exclude this transaction until you review it. Keep as manual '
        'releases the links and preserves the payment history.',
        (('payments', 'Review payment history'), ('tracker', 'Check remaining amounts')),
    ),
    'plan_merge': (
        'Check the payment direction',
        'A withdrawal and a matching credit may be two views of one transfer. Compare both accounts, amount '
        'and posting date before merging. For transfers pointing in opposite directions, start with the '
        'outgoing entry. The merged transaction keeps the direction and date shown.',
        (('transactions', 'Compare transactions'),),
    ),
    'plan_budgets': (
        'Reading monthly limits',
        'Each limit covers one category across all accounts for the selected calendar month. Remaining is '
        'the limit minus net spending. A negative amount shows how far spending exceeded the limit. '
        'Select a budget amount to edit it.',
        (('transactions', 'Review spending'), ('classification', 'Organize categories')),
    ),
    'plan_spending': (
        'What counts as spending?',
        'Net spending includes expenses, regular support and exceptional assistance, less refunds. Repayments '
        'and transfers are separate. Uncategorized spending is in the total but has no category limit. Assign '
        'a category on the transaction to include it in that budget.',
        (('transactions', 'Categorize transactions'),),
    ),
    'plan_snapshots': (
        'Balance history',
        'Each snapshot records the balance of one account on a specific date. Saving a new value for the '
        'same account and date updates that snapshot. A different date adds a separate point in the history.',
        (('accounts', 'Save a dated balance'), ('forecast', 'See projected balances')),
    ),
    'plan_debts': (
        'Choose a plan',
        'Open a card or loan to try different monthly payments. Revolving and conventional plans use the '
        'balance saved in Accounts and the annual interest rate. Precomputed plans use the lender’s '
        'installment schedule. Set up recurring bills separately for the tracker.',
        (('accounts', 'Update recorded balances'), ('definitions', 'Manage recurring bills')),
    ),
    'plan_simulation': (
        'Compare payment scenarios',
        'Change the monthly payment and choose Calculate to preview a scenario without saving it. The table '
        'shows up to the first 12 payments. The totals cover the full projected term. Use Edit plan to '
        'change the saved assumptions.',
        (('accounts', 'Check the balance'),),
    ),
    'plan_installments': (
        'Remaining scheduled total',
        'Dueframe multiplies the monthly installment by the number left. For example, four $75 installments '
        'total $300. The lender may quote a different amount to settle early. Update the remaining count in '
        'Edit plan as installments clear.',
        (('payments', 'Check posted payments'),),
    ),
    'plan_quotes': (
        'Which quote is current?',
        'Current marks the most recently issued quote whose dates include today. The valid-through date '
        'counts. Keep expired quotes for reference. To record a completed payoff, open the loan or '
        'installment in the tracker and choose Record early payoff.',
        (('tracker', 'Find the obligation'), ('payments', 'Review payments')),
    ),
    'plan_accounts': (
        'Accounts and bills',
        'Add accounts for both sides of a payment, such as checking and a utility provider. Set up the bill '
        'under Obligations. For balance forecasts, save the cleared balance and its date. Bank connections '
        'are optional and need a matching account here.',
        (('definitions', 'Set up recurring bills'), ('bank_connection', 'Match bank accounts')),
    ),
    'plan_account_status': (
        'Finding a missing account',
        'All accounts includes active and inactive accounts. Deleted has its own list. Deleting pauses '
        'recurring obligations and keeps past records. Restore returns the account to Inactive. Review '
        'the account and its schedules before enabling them again.',
        (('definitions', 'Review schedules'),),
    ),
    'plan_definitions': (
        'Recurring or one-time change?',
        'Use a schedule for bills that repeat. Each due date gets a tracker entry. Changes to an existing '
        'rule start in a future billing month. To change just one amount or due date, open that occurrence '
        'in Monthly tracker. Review drafts before activating them.',
        (('tracker', 'Edit a single bill'), ('accounts', 'Manage payment accounts')),
    ),
    'plan_statements': (
        'How a statement affects the tracker',
        'Record the balance and minimum from the statement that closed on this date. If the issuer lists '
        'an Interest Saving Balance, link the statement to its tracker entry. Dueframe uses that figure '
        'unless a promotional or manual interest-avoidance target takes priority.',
        (('tracker', 'Find the billing month'), ('statement_imports', 'Import a PDF statement')),
    ),
    'plan_promotions': (
        'How the target is calculated',
        'Dueframe divides each promotional balance across eligible due dates and rounds up to the cent. '
        'Equal Pay uses the issuer’s installment. The next linked payment also includes the balance outside '
        'promotions. An earlier payoff goal leaves the tracker target unchanged.',
        (('tracker', 'Review payment targets'), ('definitions', 'Check due dates')),
    ),
}
