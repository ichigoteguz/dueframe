from django import template

from ledger.services import dollars

register = template.Library()


@register.filter
def money(value):
    if value is None:
        return '—'
    return f'-${abs(dollars(value)):,.2f}' if value < 0 else f'${dollars(value):,.2f}'


@register.filter
def amount_input(value):
    return f'{dollars(value):.2f}' if value is not None else ''
