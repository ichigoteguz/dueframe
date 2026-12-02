"""Extract supported text layouts. This module runs in a bounded child process."""

import io
import json
import re
import sys
from datetime import date, datetime
from decimal import Decimal

from pypdf import PdfReader
from pypdf.errors import PdfReadError

MAX_PDF_BYTES = 8 * 1024 * 1024
MAX_ROWS = 400
DATE_TOKEN = (
    r'\d{4}-\d{2}-\d{2}'
    r'|\d{1,2}[/-]\d{1,2}(?:[/-](?:\d{4}|\d{2}))?'
    r'|[A-Za-z]{3,9} \d{1,2},? \d{4}'
)
DATE_ROW = re.compile(rf'^(?P<date>{DATE_TOKEN})(?=\s)', re.I)
MONEY = r'\(?[-+]?\s*\$?\s*\d[\d,]*\.\d{2}\)?'
AMOUNT_CELL = re.compile(rf'(?<!\S){MONEY}(?!\S)')
LABELS = {
    'closed_on': r'(?:statement (?:closing |end )?date|(?:statement |account )?closing date)',
    'due_on': r'(?:payment due date|due date)',
    'balance_cents': r'(?:new balance|ending balance|statement balance)',
    'minimum_cents': r'minimum payment(?: due)?',
    'interest_saving_cents': r'interest saving balance',
}
CAPITAL_ONE_SECTION = re.compile(r'^\s*360\s+(Checking|Performance Savings)\s+-\s+\d+\s*$', re.I)
MONTH_DAY = r'[A-Za-z]{3,9} \d{1,2}'
CAPITAL_ONE_PERIOD = re.compile(
    rf'({MONTH_DAY})(?:,?\s+(\d{{4}}))?\s*[-–—]\s*({MONTH_DAY}),?\s+(\d{{4}})\s*$',
)
CAPITAL_ONE_HEADER = re.compile(r'^\s*DATE\s+DESCRIPTION\s+CATEGORY\s+AMOUNT\s+BALANCE\s*$', re.I)
CAPITAL_ONE_ACTIVITY = re.compile(
    rf'^\s*({MONTH_DAY})\s{{2,}}(.+?)\s{{2,}}(Debit|Credit)\s{{2,}}([+-]\s*\$[\d,]+\.\d{{2}})\s{{2,}}({MONEY})\s*$',
    re.I,
)
CAPITAL_ONE_BALANCE = re.compile(rf'^\s*({MONTH_DAY})\s+(Opening|Closing) Balance\s{{2,}}({MONEY})\s*$', re.I)


class UnsupportedStatement(ValueError):
    pass


def statement_date(value, closed=None, opened=None):
    value = ' '.join(value.replace(',', '').split())
    for pattern in ('%Y-%m-%d', '%m/%d/%Y', '%m/%d/%y', '%m-%d-%Y', '%m-%d-%y', '%B %d %Y', '%b %d %Y'):
        try:
            return datetime.strptime(value, pattern).date()
        except ValueError:
            pass
    if closed and re.fullmatch(r'\d{1,2}[/-]\d{1,2}', value):
        month, day = map(int, re.split(r'[/-]', value))
        for year in (closed.year, closed.year - 1):
            try:
                candidate = date(year, month, day)
            except ValueError:
                continue
            if candidate <= closed and (opened is None or candidate >= opened) and (closed - candidate).days <= 93:
                return candidate
    raise ValueError('A date could not be read.')


def statement_amount(value):
    value = re.sub(r'[\s$,]', '', value)
    if value.startswith('(') and value.endswith(')'):
        value = '-' + value[1:-1]
    if not re.fullmatch(r'[+-]?\d{1,10}\.\d{2}', value):
        raise ValueError('An amount could not be read.')
    return int(Decimal(value) * 100)


def summary_fields(pages, checking):
    found, conflicts = {}, set()
    period_start = None

    def add(field, value, page):
        if field in found and found[field]['value'] != value:
            conflicts.add(field)
        found.setdefault(field, {'value': value, 'page': page})

    for page, lines in enumerate(pages, 1):
        for index, raw in enumerate(lines):
            line = raw.strip()
            next_line = lines[index + 1] if index + 1 < len(lines) else ''
            following = next_line.strip()
            period = re.search(
                rf'(?:opening\s*/\s*closing date|statement period)\s*:?\s*({DATE_TOKEN})\s*(?:–|—|-|through|to)\s*({DATE_TOKEN})',
                line, re.I,
            )
            if period:
                start, end = map(statement_date, period.groups())
                if start > end or (end - start).days > 93:
                    raise UnsupportedStatement('The statement period could not be verified.')
                period_start = start
                add('closed_on', end.isoformat(), page)
            if checking:
                dated_balance = re.fullmatch(rf'(?:current|previous) statement balance\s+as\s+of\s+({DATE_TOKEN}).*?({MONEY})',
                                             line, re.I)
                if dated_balance:
                    observed = statement_date(dated_balance[1])
                    if line.casefold().startswith('current'):
                        add('closed_on', observed.isoformat(), page)
                        add('balance_cents', statement_amount(dated_balance[2]), page)
                    else:
                        period_start = period_start or observed
            for name, label in LABELS.items():
                if checking and name not in ('closed_on', 'balance_cents'):
                    continue
                token = DATE_TOKEN if name.endswith('_on') else MONEY
                inline = re.fullmatch(rf'{label}\s*:?\s*({token})', line, re.I)
                adjacent = re.fullmatch(rf'{label}\s*:?', line, re.I) and re.fullmatch(rf'({token})', following, re.I)
                # Some card statements place summary labels beside the calendar and rewards columns.
                column_value = None
                if not (inline or adjacent) and name == 'minimum_cents':
                    marker = re.search(rf'\b{label}\s*:?(?:\s{{2,}}|$)', raw, re.I)
                    if marker:
                        near = [cell[0].strip() for cell in AMOUNT_CELL.finditer(next_line)
                                if abs(cell.start() + len(cell[0]) - len(cell[0].lstrip()) - marker.start()) <= 14
                                and '$' in cell[0]]
                        if len(near) == 1:
                            column_value = near[0]
                if inline or adjacent or column_value:
                    value = (inline or adjacent)[1] if inline or adjacent else column_value
                    try:
                        value = statement_date(value).isoformat() if name.endswith('_on') else statement_amount(value)
                    except ValueError:
                        continue
                    if name not in ('minimum_cents', 'interest_saving_cents') or value >= 0:
                        add(name, value, page)
    for name in conflicts:
        found.pop(name)
    return found, period_start, conflicts


def detect_table(line, checking):
    if not re.search(r'\bdate\b', line, re.I) or not re.search(r'\b(description|merchant)\b', line, re.I):
        return None
    has_post_date = bool(re.search(r'\b(?:posted|post|posting) date\b|\bdate posted\b', line, re.I))
    dates = len(re.findall(r'\bdate\b', line, re.I))
    if dates > 2:
        return None
    balance = bool(re.search(r'\bbalance\b', line, re.I))
    debit = re.search(r'\b(debits?|withdrawals?)\b', line, re.I)
    credit = re.search(r'\b(credits?|deposits?)\b', line, re.I)
    if checking and debit and credit:
        return (dates, has_post_date, balance, debit.end(), credit.end())
    if re.search(r'\bamount\b', line, re.I):
        return (dates, has_post_date, balance, None, None)
    return None


def transaction_cells(line, layout, closed, opened, checking, today):
    dates, has_post_date, running_balance, debit, credit = layout
    remaining = line.strip()
    date_match = DATE_ROW.match(remaining)
    raw_date = date_match['date']
    prefix_length = len(line) - len(remaining)
    for index in range(dates):
        date_match = DATE_ROW.match(remaining)
        if not date_match:
            raise ValueError('Missing transaction date.')
        if index == 1 and has_post_date:
            raw_date = date_match['date']
        consumed = len(remaining) - len(remaining[date_match.end():].lstrip())
        prefix_length += consumed
        remaining = remaining[consumed:]
    on = statement_date(raw_date, closed, opened)
    if not 1900 <= on.year or on > today or (closed and on > closed) or (opened and on < opened):
        raise ValueError('Transaction date is outside the statement period.')
    # Read only a trailing run of money cells, so prices in a description remain text.
    pattern = rf'(?:\s{{2,}}|^)((?:{MONEY})(?:\s{{2,}}{MONEY})*)\s*$'
    tail = re.search(pattern, remaining)
    if tail is None:
        # Single-space rows have only one reliable trailing amount.
        if running_balance or debit is not None:
            raise ValueError('The amount columns could not be located.')
        tail = re.search(rf'\s+({MONEY})\s*$', remaining)
    if not tail:
        raise ValueError('The transaction amount could not be located.')
    description = ' '.join(remaining[:tail.start()].split())
    amounts = list(AMOUNT_CELL.finditer(tail[1]))
    if running_balance:
        if len(amounts) < 2:
            raise ValueError('Missing running balance.')
        amounts.pop()
    if len(amounts) != 1 or not description or len(description) > 180:
        raise ValueError('The transaction row is ambiguous.')
    amount = statement_amount(amounts[0][0])
    if debit is not None:
        right = prefix_length + tail.start(1) + amounts[0].end()
        if abs(right - debit) == abs(right - credit):
            raise ValueError('The debit and credit columns could not be separated.')
        amount = -abs(amount) if abs(right - debit) < abs(right - credit) else abs(amount)
    if not amount:
        raise ValueError('Zero-amount lines require review.')

    return {'posted_on': on.isoformat(), 'description': description,
            'amount_cents': abs(amount), 'kind': transaction_kind(description, amount, checking)}


def transaction_kind(description, amount, checking):
    description_key = description.casefold()
    explicit_card_payment = bool(re.search(r'\b(?:(?:credit card|card|quicksilver) payment|payment thank you|autopay payment)\b',
                                           description_key))
    if checking:
        kind = 'other_income' if amount > 0 else ('card_payment' if explicit_card_payment else 'expense')
    elif amount < 0:
        kind = 'card_payment' if explicit_card_payment or re.match(r'^(?:online |automatic )?payment\b', description_key) else 'refund'
    else:
        kind = 'expense'
    return kind


def capital_one_period(pages):
    periods = set()
    for lines in pages:
        for line, following in zip(lines, lines[1:]):
            if re.search(r'\bSTATEMENT PERIOD\s*$', line, re.I) and (match := CAPITAL_ONE_PERIOD.search(following)):
                first, first_year, last, last_year = match.groups()
                end = statement_date(f'{last} {last_year}')
                start = statement_date(f'{first} {first_year or last_year}')
                if not first_year and start > end:
                    start = statement_date(f'{first} {end.year - 1}')
                if not 0 <= (end - start).days <= 93:
                    raise UnsupportedStatement('The Capital One statement period could not be verified.')
                periods.add((start, end))
    if len(periods) != 1:
        raise UnsupportedStatement('The Capital One statement period could not be verified.')
    return periods.pop()


def capital_one_date(text, start, end):
    for year in range(start.year, end.year + 1):
        try:
            candidate = statement_date(f'{text} {year}')
        except ValueError:
            continue
        if start <= candidate <= end:
            return candidate
    raise UnsupportedStatement('A Capital One activity date falls outside the statement period.')


def parse_capital_one(pages, account_kind, today):
    lines = [(page, line) for page, content in enumerate(pages, 1) for line in content]
    sections = [(index, 'checking' if match[1].casefold() == 'checking' else 'savings')
                for index, (_, line) in enumerate(lines) if (match := CAPITAL_ONE_SECTION.fullmatch(line))]
    if not sections:
        return None
    matching = [position for position, (_, kind) in enumerate(sections) if kind == account_kind]
    if len(matching) != 1:
        raise UnsupportedStatement('Select the matching Capital One account type. This format requires one section of that type per statement.')
    start, end = capital_one_period(pages)
    if end > today:
        raise UnsupportedStatement('The Capital One statement ends after today.')

    selected = matching[0]
    first = sections[selected][0] + 1
    last = sections[selected + 1][0] if selected + 1 < len(sections) else len(lines)
    balance = None
    description_column = None
    rows = []
    previous_row = None
    for page, line in lines[first:last]:
        if CAPITAL_ONE_HEADER.fullmatch(line):
            description_column = line.upper().index('DESCRIPTION')
            previous_row = None
            continue
        if description_column is None:
            continue
        if cell := CAPITAL_ONE_BALANCE.fullmatch(line):
            on = capital_one_date(cell[1], start, end)
            amount = statement_amount(cell[3])
            if cell[2].casefold() == 'opening' and balance is None:
                balance = amount
                continue
            if cell[2].casefold() == 'closing' and balance == amount and on == end:
                if len(rows) > MAX_ROWS:
                    raise UnsupportedStatement(f'This statement exceeds the limit of {MAX_ROWS} transaction rows.')
                return {'section': account_kind, 'rows': rows, 'warnings': [],
                        'summary': {'closed_on': {'value': on.isoformat(), 'page': page},
                                    'balance_cents': {'value': amount, 'page': page}}}
            break
        if cell := CAPITAL_ONE_ACTIVITY.fullmatch(line):
            on = capital_one_date(cell[1], start, end)
            description = ' '.join(cell[2].split())
            amount = statement_amount(cell[4])
            running = statement_amount(cell[5])
            credit = cell[3].casefold() == 'credit'
            if (balance is None or balance + amount != running or (amount and (amount > 0) != credit)
                    or len(description) > 180):
                break
            balance = running
            previous_row = None
            if amount:
                previous_row = {'posted_on': on.isoformat(), 'description': description,
                                'amount_cents': abs(amount), 'kind': transaction_kind(description, amount, True),
                                'page': page}
                rows.append(previous_row)
            continue
        # This statement prints rate changes with a running balance but no posted amount.
        if re.match(rf'^\s*{MONTH_DAY}\s+Interest Rate Change(?:d)?\b', line, re.I):
            running = re.search(rf'\s{{2,}}({MONEY})\s*$', line)
            if not running or balance != statement_amount(running[1]):
                break
            previous_row = None
            continue
        if re.match(rf'^\s*{MONTH_DAY}\s{{2,}}', line, re.I):
            break
        if previous_row and previous_row['page'] == page and line.strip():
            indent = len(line) - len(line.lstrip())
            if abs(indent - description_column) <= 2 and not re.search(r'\s{2,}', line.strip()):
                description = f"{previous_row['description']} {line.strip()}"
                if len(description) <= 180:
                    previous_row['description'] = description
        previous_row = None
    raise UnsupportedStatement('Dueframe could not verify the running balance for this Capital One account section.')


def parse(raw, account_kind, today):
    if not raw.startswith(b'%PDF-') or len(raw) > MAX_PDF_BYTES:
        raise UnsupportedStatement('Choose a PDF statement of 8 MB or less.')
    reader = PdfReader(io.BytesIO(raw))
    if reader.is_encrypted:
        raise UnsupportedStatement('Save an unencrypted copy of the statement and upload it again.')
    if not 1 <= len(reader.pages) <= 60:
        raise UnsupportedStatement('Choose a statement with 1 to 60 pages.')
    pages = [page.extract_text(extraction_mode='layout', layout_mode_space_vertically=False).splitlines()
             for page in reader.pages]
    if not any(line.strip() for lines in pages for line in lines):
        raise UnsupportedStatement('This PDF has no selectable text. Download the original statement from the institution.')
    checking = account_kind in ('checking', 'savings')
    if any(re.search(r'\bcurrency\s*:\s*(?:CAD|EUR|GBP|AUD|NZD|CHF|JPY|MXN)\b', line, re.I)
           for lines in pages for line in lines):
        raise UnsupportedStatement('Dueframe accepts US-dollar statements.')
    try:
        capital_one = parse_capital_one(pages, account_kind, today)
    except UnsupportedStatement:
        raise
    except ValueError as error:
        raise UnsupportedStatement('Dueframe could not verify a date or amount in this Capital One statement.') from error
    if capital_one is not None:
        return capital_one
    summary, opened, conflicts = summary_fields(pages, checking)
    closed = date.fromisoformat(summary['closed_on']['value']) if 'closed_on' in summary else None
    rows, warnings = [], []
    skipped = 0
    layout = None
    for page, lines in enumerate(pages, 1):
        if not any(line.strip() for line in lines):
            warnings.append(f'Page {page} has no selectable text.')
        for line in lines:
            if checking and re.fullmatch(r'\s*(?:serial|check number)\s+date\s+amount\s*', line, re.I):
                layout = 'checks'
                continue
            if header := detect_table(line, checking):
                layout = header
                continue
            if re.match(r'^\s*(?:daily balance summary|interest charge calculation|fees and interest totals|totals?\s{2,})', line, re.I):
                layout = None
                continue
            if layout == 'checks':
                item = re.fullmatch(rf'\s*(\d+)\s+({DATE_TOKEN})\s+({MONEY})\s*', line)
                if item:
                    try:
                        on, amount = statement_date(item[2], closed, opened), statement_amount(item[3])
                        if not 1900 <= on.year or on > today or (closed and on > closed) or (opened and on < opened) or not amount:
                            raise ValueError
                        rows.append({'posted_on': on.isoformat(), 'description': f'Check {item[1]}',
                                     'amount_cents': abs(amount), 'kind': 'expense', 'page': page})
                    except ValueError:
                        skipped += 1
                continue
            if not layout or not DATE_ROW.match(line.lstrip()):
                continue
            try:
                rows.append({**transaction_cells(line, layout, closed, opened, checking, today), 'page': page})
            except ValueError:
                skipped += 1
    if not rows and not (closed and len(summary) >= 2):
        raise UnsupportedStatement('This statement layout is unsupported. Choose a supported downloaded statement with a transaction table or labeled statement summary.')
    if len(rows) > MAX_ROWS:
        raise UnsupportedStatement(f'This statement exceeds the limit of {MAX_ROWS} transaction rows.')
    if skipped:
        warnings.append(f'{skipped} transaction-like rows could not be read. Compare the preview with the original statement.')
    if conflicts:
        warnings.append('Fields with conflicting values were left blank.')
    if not rows:
        warnings.append('No transaction rows were extracted. Only the statement fields are available for review.')
    return {'summary': summary, 'rows': rows, 'warnings': warnings}


def main():
    if sys.platform != 'win32':
        import resource
        memory = 384 * 1024 * 1024
        resource.setrlimit(resource.RLIMIT_AS, (memory, memory))
        resource.setrlimit(resource.RLIMIT_CPU, (10, 10))
    try:
        raw = sys.stdin.buffer.read(MAX_PDF_BYTES + 1)
        result = parse(raw, sys.argv[1], date.fromisoformat(sys.argv[2]))
    except UnsupportedStatement as error:
        result = {'error': str(error)}
    except (MemoryError, PdfReadError, ValueError, KeyError, IndexError, TypeError, RecursionError, OSError):
        result = {'error': 'Dueframe could not read this PDF safely. Use the institution’s downloaded statement.'}
    sys.stdout.write(json.dumps(result))


if __name__ == '__main__':
    main()
