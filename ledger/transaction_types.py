from django import forms
from django.core.exceptions import ValidationError

from .models import ArchivedTransactionKind, TransactionKind, TransactionType


def type_value(item):
    return f'custom:{item.custom_type_id}' if item.custom_type_id else item.kind


def available_types(keep='', include_archived=False):
    kept = {keep} if isinstance(keep, str) else set(keep or ())
    archived = set(ArchivedTransactionKind.objects.values_list('kind', flat=True))
    custom = list(TransactionType.objects.select_related('parent'))

    def options(rows):
        return [{'value': f'custom:{item.pk}', 'label': item.label, 'kind': item.kind}
                for item in rows if include_archived or not item.archived or f'custom:{item.pk}' in kept]

    result = []
    for kind, label in TransactionKind.choices:
        legacy_loan = kind == TransactionKind.LOAN_GIVEN and any(
            item.kind == TransactionKind.EXPENSE and item.name.strip().casefold() == 'outgoing loan' and not item.archived
            for item in custom
        )
        if (include_archived or kind not in archived or kind in kept) and (not legacy_loan or include_archived or kind in kept):
            result.append({'value': kind, 'label': label, 'kind': kind})
        result.extend(options(item for item in custom if item.kind == kind and item.under_builtin))
    for root in (item for item in custom if not item.parent_id and not item.under_builtin):
        result.extend(options([root, *(item for item in custom if item.parent_id == root.pk)]))
    return result


def resolve_type(value, keep=''):
    if not isinstance(value, str):
        raise ValidationError('Choose an available transaction type.')
    if value in TransactionKind.values:
        if value == keep or not ArchivedTransactionKind.objects.filter(kind=value).exists():
            return value, None
    elif value.startswith('custom:'):
        key = value.removeprefix('custom:')
        item = TransactionType.objects.filter(pk=key).first() if key.isdecimal() and len(key) <= 18 else None
        if item and (not item.archived or value == keep):
            return item.kind, item
    raise ValidationError('Choose an available transaction type.')


class TransactionTypeForm(forms.ModelForm):
    parent_choice = forms.ChoiceField(label='Parent type', required=False)
    field_order = ('name', 'parent_choice', 'kind')

    class Meta:
        model = TransactionType
        fields = ('name', 'kind', 'parent_choice')
        labels = {'kind': 'Accounting behavior'}
        help_texts = {'kind': 'Used for spending and income totals. Subtypes use their parent’s behavior.'}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        item = self.instance
        self.fields['kind'].required = False
        self.fields['kind'].disabled = bool(item.pk)
        roots = TransactionType.objects.filter(parent__isnull=True, under_builtin=False, archived=False).exclude(pk=item.pk)
        parent_choices = [(kind, label) for kind, label in TransactionKind.choices if not item.pk or kind == item.kind]
        parent_choices.extend((f'custom:{root.pk}', root.name) for root in roots if not item.pk or root.kind == item.kind)
        if item.parent_id and item.parent.archived:
            parent_choices.append((f'custom:{item.parent_id}', item.parent.name))
        self.fields['parent_choice'].choices = [('', 'Main type'), *parent_choices]
        self.initial['parent_choice'] = (f'custom:{item.parent_id}' if item.parent_id else item.kind if item.under_builtin else '')

    def clean(self):
        data = super().clean()
        parent_value = data.get('parent_choice')
        self.instance.parent = None
        self.instance.under_builtin = False
        if parent_value:
            if parent_value in TransactionKind.values:
                kind = parent_value
                self.instance.under_builtin = True
            else:
                parent = TransactionType.objects.filter(pk=parent_value.removeprefix('custom:')).first()
                if not parent:
                    self.add_error('parent_choice', 'Choose a main transaction type.')
                    return data
                kind = parent.kind
                self.instance.parent = parent
            if self.instance.pk and kind != self.instance.kind:
                self.add_error('parent_choice', 'Choose a parent with the same accounting behavior.')
            else:
                data['kind'] = kind
        elif not data.get('kind'):
            self.add_error('kind', 'Choose an accounting behavior for the main type.')
        return data
