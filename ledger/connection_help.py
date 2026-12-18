"""Contextual guidance for imports, integrations and managing an installation."""

README = 'https://github.com/ichigoteguz/dueframe/blob/main/README.md'

CONNECTION_HELP = {
    'import_flow': (
        'How records enter Dueframe',
        'A PDF, bank connection or agent can send a batch of transactions to Import History. '
        'Check each batch before adding rows to your ledger. To move records between installations, '
        'use a Dueframe JSON export or a backup instead.',
        (('account_new', 'Add an account'), ('import_history', 'Review imports')),
    ),
    'export_files': (
        'Which file should I choose?',
        'Use CSV to open one table in a spreadsheet. JSON keeps relationships between records, '
        'including which bills a payment covered. For the owner login and original documents, '
        'use a full ZIP backup. Keep all three formats private.',
        ((README + '#backups-exports-and-upgrades', 'Backup and restore instructions'),),
    ),
    'backup_storage': (
        'Keeping an older backup',
        'After a scheduled backup, Dueframe keeps the last 30 calendar days and at least the two newest ZIPs. '
        'Copy any backup you want to keep longer to a separate private folder. '
        'A restore brings back the records as of that backup.',
        (),
    ),
    'archive_cells': (
        'Reading the original workbook',
        'A Paid marker records completion with an unknown amount and posting date. '
        'A number needs verification. A blank stays unresolved until you classify it. '
        'Use Review imported data to work through these items, even if you removed the original file.',
        (('tracker', 'Compare with Monthly tracker'),),
    ),
    'bank_access': (
        'What can a connection do?',
        'Plaid gives Dueframe read-only access. Dueframe can check current balances and posted activity, '
        'but cannot send payments. One bank login may cover several accounts. '
        'Match each account separately before refreshing.',
        (('accounts', 'Check your accounts'), ('statement_imports', 'Import a PDF instead')),
    ),
    'bank_match': (
        'Matching a bank account',
        'Check the last digits and choose an active Dueframe account of the same kind. '
        'Preview checks the selected 7 or 30 days for posted activity. '
        'Save account match prepares the account for a later refresh without requesting transactions.',
        (('account_new', 'Add a missing account'), ('import_history', 'View import history')),
    ),
    'bank_refresh': (
        'What does a refresh change?',
        'For each matched account, a refresh can update the saved current balance and date immediately. '
        'It keeps your balance if Plaid returns an older date or no usable balance. '
        'New posted activity from the past 30 days waits for your review.',
        (('bank_connection', 'Manage bank connections'), ('accounts', 'Check saved balances')),
    ),
    'import_queue': (
        'Where did my import go?',
        'Import History opens on Awaiting review when any account has unfinished imports. '
        'Otherwise it opens on Reviewed. To bring back a removed batch, open Deleted imports and restore it. '
        'Removing a batch leaves saved transactions and balances in place.',
        (('statement_imports', 'Import a PDF'), ('bank_connection', 'Manage bank connections')),
    ),
    'pdf_file': (
        'If a PDF won’t load',
        'Download an unlocked statement from the issuer and check that you can select the text. '
        'Scans and some table layouts cannot be read. For a combined Capital One 360 statement, '
        'upload the same file separately for checking and savings.',
        (('account_new', 'Add a missing account'), ('transaction_new', 'Enter a transaction manually')),
    ),
    'import_summary': (
        'What happens to the statement fields?',
        'A closing balance for checking or savings becomes a dated snapshot. '
        'A card summary becomes a statement. Linking a record for the same closing date preserves its saved values. '
        'You can leave the box clear and still review transactions.',
        (('accounts', 'View accounts and card statements'),),
    ),
    'import_types': (
        'Why is a type already selected?',
        'A matching classification rule takes priority. Otherwise, Dueframe can use consistent choices '
        'from at least three earlier posting dates for the same account, description and source type. '
        'Check the suggested type before importing a new transaction.',
        (('classification', 'Categories & rules'), ('transaction_types', 'Manage transaction types')),
    ),
    'import_actions': (
        'How to handle a possible match',
        'Compare the amount, accounts and dates. Link reuses the same transaction. Pair with combines '
        'two sides of a repayment or transfer. Choose Import as distinct for a separate charge of the same amount, '
        'or Skip row to leave the row out.',
        (('transactions', 'Check saved transactions'),),
    ),
    'import_results': (
        'Reading a saved review',
        'Imported means a row created a new transaction. Linked means the row matched a saved transaction '
        'or completed the other side of a transfer or repayment. Skipped rows added nothing to the ledger. '
        'Use Open transaction to check or correct a saved entry.',
        (('reconciliation', 'Reconcile records'), ('import_history', 'Continue reviewing imports')),
    ),
    'agent_connection': (
        'How agents connect',
        'An agent is an app you authorize through the Model Context Protocol (MCP). '
        'For a first local test, select one account and Transactions, leave both hosted fields blank '
        'and keep write actions disabled. Save the token when it appears.',
        ((README + '#connect-an-ai-agent', 'Connect an AI agent'), ('accounts', 'Review accounts')),
    ),
    'agent_changes': (
        'Which changes need approval?',
        'Review before applying holds a proposed edit for your decision. Direct writes take effect immediately '
        'and appear here for reference. Submitted imports have their own review in Import History '
        'before any transactions are added.',
        (('import_history', 'Review submitted imports'),),
    ),
    'agent_decision': (
        'How to read a change',
        'Check the account and date, then compare any previous values with the proposal or result. '
        'Fields ending in _cents use whole cents, so 1250 means $12.50. '
        '“Needs a new request” means Dueframe could not apply the change. Check the message before trying again.',
        (('agents', 'Review agent permissions'),),
    ),
    'agent_credentials': (
        'Using the endpoint and token',
        'The endpoint is the address your agent contacts. The bearer token gives it the permissions you selected. '
        'For Codex, save the token in a user environment variable and enter the variable name in the MCP settings. '
        'Restart Codex and ask which accounts it can see.',
        (),
    ),
    'host_updates': (
        'How updates work',
        'An enrolled host checks for stable releases daily. Checking looks for a compatible version. '
        'Installation requires your confirmation. Keep this page open during the restart to follow progress. '
        'The host updater keeps a checkpoint and the previous image for recovery.',
        (('data_tools', 'Backups and exports'),),
    ),
}
