"""Persistent, read-only bank review notification."""
from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe

from .models import StatementImport, StatementImportRow


def pending_bank_review_count():
    return StatementImportRow.objects.filter(
        batch__origin=StatementImport.Origin.BANK,
        batch__committed_at__isnull=True,
        batch__deleted_at__isnull=True,
        outcome=StatementImportRow.Outcome.PENDING,
    ).count()


def bank_review_notice(request):
    if request.user.is_authenticated:
        return {'pending_bank_review_count': pending_bank_review_count()}
    return {}


@login_required
@require_safe
@never_cache
def bank_review_status(request):
    return JsonResponse({'count': pending_bank_review_count()})
