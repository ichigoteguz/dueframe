from urllib.parse import urlencode, urlsplit, urlunsplit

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


@register.filter
def with_origin(href, origin):
    # Forecast links are built by the reporting service and may already have
    # a query. Append the return target in the view only, not in calculations.
    parts = urlsplit(href)
    query = '&'.join(filter(None, [parts.query, urlencode({'next': origin})]))
    return urlunsplit(parts._replace(query=query))
