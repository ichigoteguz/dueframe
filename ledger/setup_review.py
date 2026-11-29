from django.core.exceptions import ValidationError
from django.db.models import OuterRef, Subquery

from .models import ImportBinding, ImportEntry, Obligation
from .services import valid_month
from .workbook import import_tracker


REVIEW_STEPS = {
    'accounts': 'Accounts',
    'schedules': 'Schedules',
    'amounts': 'Amounts',
    'exceptions': 'Blanks & conflicts',
    'guide': 'Using Dueframe',
}


def review_queues():
    bindings = ImportBinding.objects.filter(account__deleted_at__isnull=True).select_related(
        'account__institution', 'account__custom_kind', 'definition',
    )
    recent_source = ImportEntry.objects.filter(obligation=OuterRef('pk')).order_by('-id')
    latest_entry = ImportEntry.objects.filter(key=OuterRef('key')).order_by('-id').values('pk')[:1]
    return {
        'accounts': bindings.filter(account_reviewed=False).order_by('account__name', 'id'),
        'schedules': bindings.filter(definition__rules__isnull=True).order_by('definition__name', 'id'),
        'amounts': (Obligation.objects.filter(source_unverified=True, retired=False, not_applicable=False)
                    .annotate(source_cell=Subquery(recent_source.values('cell')[:1])).order_by('-billing_month', 'label')),
        'exceptions': ImportEntry.objects.filter(
            pk=Subquery(latest_entry), disposition__in=('blank', 'unknown', 'conflict', 'header-conflict'),
        ).select_related('obligation').order_by('disposition', 'key'),
    }


def tracker_source(entry):
    sheet, marker, location = entry.key.rpartition(':tracker:')
    column, _, period = location.partition('-')
    month = valid_month(period)
    if marker and month:
        binding = ImportBinding.objects.filter(source_key=f'{sheet}:{column}').select_related('definition', 'account').first()
        if binding:
            return binding, month, location
    return None, None, None


def resolve_import_entry(entry, decision):
    if decision == 'acknowledged':
        entry.disposition = decision
        entry.save(update_fields=['disposition'])
        return
    if entry.disposition != 'blank' or decision not in ('unknown-amount', 'not-applicable'):
        raise ValidationError('Choose a valid way to review this entry.')
    binding, month, location = tracker_source(entry)
    if not binding:
        raise ValidationError('This source cell needs its original account mapping.')

    item = Obligation.objects.filter(definition=binding.definition, billing_month=month, occurrence_on__isnull=True).first()
    if item and (item.edited or item.legacy_complete or item.allocations.exists()):
        raise ValidationError('This month already has recorded activity. Keep the current record to resolve the blank.')

    source = {'kind': 'blank', 'id': location, 'month': month, 'amount': None, 'conflict': ''}
    item, disposition = import_tracker(binding, source, None, {f'blank-{location}': decision})
    if disposition == 'conflict':
        raise ValidationError('This month has individual due dates. Keep the source only or review the dated entries.')
    entry.obligation, entry.disposition = item, disposition
    entry.save(update_fields=['obligation', 'disposition'])
