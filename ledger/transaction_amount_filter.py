from django import forms

from .forms import currency
from .services import cents


class TransactionAmountFilter(forms.Form):
    amount = currency('Exact amount')
    min_amount = currency('Minimum amount')
    max_amount = currency('Maximum amount')

    def clean(self):
        values = super().clean()
        exact, minimum, maximum = (values.get(name) for name in self.fields)
        if minimum is not None and maximum is not None and minimum > maximum:
            self.add_error('max_amount', 'Maximum must be at least the minimum.')
        if exact is not None and ((minimum is not None and exact < minimum)
                                  or (maximum is not None and exact > maximum)):
            self.add_error('amount', 'Exact amount must be within the specified range.')
        return values

    def filter_entries(self, entries):
        if not self.is_valid():
            return entries.none()
        for field, lookup in (('amount', 'amount_cents'), ('min_amount', 'amount_cents__gte'),
                              ('max_amount', 'amount_cents__lte')):
            value = self.cleaned_data.get(field)
            if value is not None:
                entries = entries.filter(**{lookup: cents(value)})
        return entries

    @property
    def query_params(self):
        return {name: self.data.get(name) for name in self.fields if self.data.get(name)}
