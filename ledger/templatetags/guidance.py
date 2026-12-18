"""Render short, optional help without coupling explanatory text to view logic."""

from uuid import uuid4

from django import template
from django.urls import reverse

from ledger.connection_help import CONNECTION_HELP
from ledger.form_help import FORM_HELP
from ledger.planning_help import PLANNING_HELP

register = template.Library()
TOPICS = FORM_HELP | CONNECTION_HELP | PLANNING_HELP
ILLUSTRATIONS = {
    'plan_overview': 'overview', 'plan_tracker': 'tracker', 'plan_calendar': 'calendar',
    'plan_reminder_settings': 'reminders', 'plan_payments': 'history', 'plan_record': 'payment',
    'plan_paycheck': 'income', 'plan_savings': 'savings', 'plan_forecast': 'forecast',
    'plan_accounts': 'account', 'plan_definitions': 'schedule', 'plan_transactions': 'transaction',
    'plan_reconcile': 'reconcile', 'plan_classification': 'rules', 'plan_budgets': 'budget',
    'plan_debts': 'debt', 'plan_statements': 'statement', 'plan_promotions': 'promotion',
    'pdf_file': 'pdf', 'bank_access': 'bank', 'import_queue': 'review',
    'agent_connection': 'agents', 'export_files': 'export',
}


@register.filter
def form_topic(form):
    return type(form).__name__


@register.filter
def field_topic(field):
    if field.name == 'route':
        return 'route'
    key = f'{form_topic(field.form)}.{field.name}'
    return key if key in FORM_HELP else None


@register.inclusion_tag('ledger/help_tip.html')
def help_tip(topic):
    title, body, destinations = TOPICS[topic]
    links = []
    for path, label in destinations:
        external = path.startswith('https://')
        links.append((path if external else reverse(path), label, external))
    # A topic may occur more than once, including in repeated cards.
    return {'id': f'help-{uuid4().hex}', 'title': title, 'body': body, 'links': links,
            'illustration': ILLUSTRATIONS.get(topic)}
