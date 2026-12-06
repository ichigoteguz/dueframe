import json
from uuid import uuid4

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.views.decorators.http import require_http_methods, require_safe


def update_status():
    if settings.UPDATE_DIR and not settings.REVIEW_MODE:
        try:
            path = settings.UPDATE_DIR / 'public' / 'status.json'
            return json.loads(path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            pass
    return {'phase': 'unavailable', 'installed': 'Local build'}


def update_queued():
    return bool(settings.UPDATE_DIR and any((settings.UPDATE_DIR / 'requests').glob('request-*.json')))


@login_required
@require_http_methods(['GET', 'POST'])
def about(request):
    status = update_status()
    if request.method == 'POST':
        if not request.user.is_superuser:
            raise PermissionDenied
        action = request.POST.get('action')
        version = request.POST.get('version', '')
        available = status.get('available') or {}
        if (action not in ('check', 'install') or status['phase'] in ('unavailable', 'attention')
                or (action == 'install' and (not available.get('compatible') or version != available.get('version')))):
            messages.error(request, 'This update action is unavailable. Check the update status and try again.')
        elif status['phase'] in ('checking', 'installing', 'restarting') or update_queued():
            messages.info(request, 'Dueframe is already processing an update request.')
        else:
            path = settings.UPDATE_DIR / 'requests' / f'request-{uuid4().hex}.json'
            pending = path.with_suffix('.tmp')
            try:
                pending.write_text(json.dumps({'action': action, 'version': version}), encoding='utf-8')
                pending.chmod(0o644)
                pending.replace(path)
                messages.success(request, 'Request queued for the host updater.')
            except OSError:
                messages.error(request, 'Could not reach the host updater. Try again when it is running.')
            finally:
                pending.unlink(missing_ok=True)
        return redirect('about')
    return render(request, 'ledger/about.html', {'update': status, 'update_queued': update_queued()})


@login_required
@require_safe
def update_progress(request):
    if not request.user.is_superuser:
        raise PermissionDenied
    status = update_status()
    status['queued'] = update_queued()
    return JsonResponse(status)
