"""Verify the static Pages output at its GitHub project subpath."""

import argparse
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin, urlsplit

PROJECT_URL = 'https://demo.invalid/dueframe/'
README_URL = 'https://github.com/ichigoteguz/dueframe'
SCENES = {
    'index.html': 'assets/clara/overview.webp', 'tracker': 'assets/clara/tracker.webp',
    'transactions': 'assets/clara/investigation.webp', 'budgets': 'assets/clara/budgets.webp',
}
ASSETS = {'assets/app.css', 'assets/icon-192.png', 'assets/menu.js', 'assets/theme.js',
          'assets/clara/ledger.svg', *SCENES.values()}


class Document(HTMLParser):
    def __init__(self, markup):
        super().__init__()
        self.references = []
        self.ids = set()
        self.forbidden_controls = []
        self.feed(markup)
        self.close()

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if 'id' in attributes:
            self.ids.add(attributes['id'])
        if tag in {'form', 'input', 'iframe', 'object', 'embed'} or 'action' in attributes:
            self.forbidden_controls.append(tag)
        for key in ('href', 'src'):
            if key in attributes:
                self.references.append((tag, key, attributes[key]))


def verify(root):
    files = {file.relative_to(root).as_posix() for file in root.rglob('*') if file.is_file()}
    pages = {file for file in files if file.endswith('/index.html') or file == 'index.html'}
    unexpected = files - pages - ASSETS
    if unexpected or ASSETS - files:
        raise ValueError(f'Unexpected or missing site files: {sorted(unexpected | (ASSETS - files))}')

    markup = {file: (root / file).read_text(encoding='utf-8') for file in pages}
    documents = {file: Document(source) for file, source in markup.items()}
    for file, doc in documents.items():
        if doc.forbidden_controls:
            raise ValueError(f'Unexpected controls in {file}: {doc.forbidden_controls}')
        if markup[file].count('<option value="clara">Clara’s Ledger</option>') != 1:
            raise ValueError(f'Missing or duplicate Clara’s Ledger option in {file}')
        scenes = []
        for tag, attr, ref in doc.references:
            parsed = urlsplit(ref)
            if tag == 'a' and attr == 'href' and (ref.startswith(f'{README_URL}#') or ref in {f'{README_URL}/releases', f'{README_URL}/releases/tag/v0.5.0'}):
                continue
            target = urlsplit(urljoin(PROJECT_URL + file.removesuffix('index.html'), ref))
            if (parsed.scheme or parsed.netloc or parsed.path.startswith('/')
                    or not target.path.startswith('/dueframe/') or target.query):
                raise ValueError(f'Link escapes the demo in {file}: {ref}')
            relative = target.path.removeprefix('/dueframe/')
            if not relative or relative.endswith('/'):
                relative += 'index.html'
            if relative not in files:
                raise ValueError(f'Missing site link in {file}: {ref}')
            if tag == 'img' and relative.startswith('assets/clara/'):
                scenes.append(relative)
            if target.fragment and (relative not in documents or target.fragment not in documents[relative].ids):
                raise ValueError(f'Missing section in {file}: {ref}')
        expected_scene = SCENES.get(file.partition('/')[0])
        if scenes != ([expected_scene] if expected_scene else []):
            raise ValueError(f'Incorrect Clara artwork in {file}: {scenes}, expected {expected_scene}')

    samples = {
        'index.html': ['Fictional data', 'Upcoming obligations', 'Example paycheck'],
        'tracker/index.html': ['June 2026 obligations', 'Cedar Electric', '$218.75', 'Bank-reported statement balance', 'Automatic estimate'],
        'tracker/month-2026-05/route-cash/status-completed/index.html': ['May 2026 obligations', 'Northline Fiber'],
        'tracker/route-cash/status-review/index.html': ['Cedar Electric', 'Unknown'],
        'calendar/month-2026-05/index.html': ['May 2026', 'Harbor Rewards'],
        'payments/state-processing/index.html': ['Pine Mobile', '$44.00'],
        'forecast/days-30/index.html': ['Jul 14, 2026', 'Example paycheck'],
        'forecast/index.html': ['Aug 13, 2026', 'Example paycheck'],
        'forecast/days-90/index.html': ['Sep 12, 2026', 'Example paycheck'],
        'accounts/index.html': ['Everyday checking', '$2,645.28'],
        'transactions/month-2026-05/kind-earned/index.html': ['Example paycheck', '$950.00'],
        'transactions/amount-filter-exact-48/index.html': ['City transit pass', '$48.00'],
        'transactions/amount-filter-range-40-100/index.html': ['Sample Market', 'City transit pass'],
        'budgets/index.html': ['Groceries', '$81.12', '$198.88', 'Jan 2026'],
        'budgets/month-2026-05/index.html': ['Groceries', '$67.95', '$212.05'],
        'receivables/index.html': ['Example borrower', '$120.00', '$45.00', '$75.00', 'Overdue', 'Next unpaid installment', '$35.00'],
        'data/index.html': ['Imports are disabled', 'Capital One is the only institution tested', 'mocked Plaid', 'refresh once', 'persistent in-app notice'],
        'about/index.html': ['Developed with OpenAI Codex', 'View Windows downloads', 'v0.5.0 feature demo', 'release notes and downloads', '#use-android-brave-over-your-home-vpn'],
    }
    for file, expected in samples.items():
        for value in expected:
            if value not in markup.get(file, ''):
                raise ValueError(f'{file} is missing {value!r}')
    for file, excluded in {
        'tracker/month-2026-05/route-cash/status-completed/index.html': 'Harbor Rewards',
        'payments/state-processing/index.html': 'Northline Fiber',
        'transactions/month-2026-05/kind-earned/index.html': 'Sample Market',
        'transactions/amount-filter-exact-48/index.html': 'Sample Market',
    }.items():
        if excluded in markup[file]:
            raise ValueError(f'{file} unexpectedly shows {excluded!r}')
    print(f'Verified {len(pages)} static pages and their links at /dueframe/.')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    verify(parser.parse_args().output)
