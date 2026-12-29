import hashlib
import json
import secrets

from django import forms
from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Max
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_http_methods, require_POST, require_safe

from .agent_data import DATASETS, WRITE_OPERATIONS, resolve_change
from .middleware import AGENT_MCP_PATH
from .models import Account, AgentChange, AgentGrant
from .navigation import return_location


class AgentGrantForm(forms.ModelForm):
    datasets = forms.MultipleChoiceField(label='Readable data', choices=[(name, name.title()) for name in DATASETS],
                                         required=False, widget=forms.CheckboxSelectMultiple)
    include_future_accounts = forms.BooleanField(
        required=False, label='Include future accounts',
        help_text='Automatically authorize accounts added after you turn this on. Select any earlier accounts above. '
                  'Turning this off removes automatic access and keeps explicitly selected accounts.',
    )

    class Meta:
        model = AgentGrant
        fields = ('name', 'oauth_client', 'oauth_subject', 'accounts', 'include_future_accounts', 'datasets')
        widgets = {'accounts': forms.CheckboxSelectMultiple}
        labels = {'oauth_client': 'Hosted OAuth client ID', 'oauth_subject': 'Hosted OAuth subject',
                  'accounts': 'Authorized accounts'}
        help_texts = {'oauth_client': 'Leave both OAuth fields blank for a local agent.',
                      'oauth_subject': 'Use the subject identifier assigned by your OAuth provider.'}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['accounts'].queryset = Account.objects.available()
        self.initial['include_future_accounts'] = self.instance.future_account_cutoff_id is not None
        for name in ('oauth_client', 'oauth_subject'):
            self.fields[name].disabled = bool(self.instance.pk) or not settings.AGENT_PUBLIC_ORIGIN
        for name, label in WRITE_OPERATIONS.items():
            choices = [('', 'Disabled'), ('review', 'Review before applying')]
            if name != 'stage_import':
                choices.append(('direct', 'Direct writes'))
            self.fields[name] = forms.ChoiceField(label=label, choices=choices, required=False,
                                                   initial=self.instance.write_modes.get(name, ''))
        self.fields['set_budget'].help_text = 'Budget limits apply across accounts. Enable readable budget data too.'
        self.fields['set_category'].help_text = 'Enable readable transaction data to retrieve the revision for each edit.'

    def clean(self):
        data = super().clean()
        if bool(data.get('oauth_client')) != bool(data.get('oauth_subject')):
            self.add_error('oauth_subject', 'Enter both OAuth identifiers for a hosted agent.')
        if data.get('set_budget') and 'budgets' not in data.get('datasets', []):
            self.add_error('set_budget', 'Enable readable budget data to grant budget writes.')
        if data.get('set_category') and 'transactions' not in data.get('datasets', []):
            self.add_error('set_category', 'Enable readable transaction data to grant category edits.')
        return data


@login_required
@require_safe
def agents(request):
    pending = AgentChange.objects.filter(state=AgentChange.State.PENDING).count()
    page = Paginator(AgentChange.objects.select_related('grant'), 25).get_page(request.GET.get('page'))
    return render(request, 'ledger/agents.html', {'grants': AgentGrant.objects.prefetch_related('accounts'),
                                                'page': page, 'pending': pending,
                                                'local_endpoint': request.build_absolute_uri(AGENT_MCP_PATH),
                                                'hosted_endpoint': settings.AGENT_PUBLIC_ORIGIN,
                                                'back_href': return_location(request, reverse('data_tools'))})


@login_required
@require_http_methods(['GET', 'POST'])
@transaction.atomic
def edit_agent(request, pk=None):
    grant = get_object_or_404(AgentGrant, pk=pk, revoked_at__isnull=True) if pk else AgentGrant()
    form = AgentGrantForm(request.POST if request.method == 'POST' else None, instance=grant)
    if request.method == 'POST' and form.is_valid():
        item = form.save(commit=False)
        if not form.cleaned_data['include_future_accounts']:
            item.future_account_cutoff_id = None
        elif item.future_account_cutoff_id is None:
            # SQLite assigns increasing account IDs. The write transaction serializes this cutoff with account creation.
            item.future_account_cutoff_id = Account.objects.aggregate(latest=Max('pk', default=0))['latest']
        item.write_modes = {name: form.cleaned_data[name] for name in WRITE_OPERATIONS if form.cleaned_data[name]}
        token = None
        if not pk and not item.oauth_client:
            token = 'df_' + secrets.token_urlsafe(32)
            item.token_digest = hashlib.sha256(token.encode()).hexdigest()
        item.save()
        form.save_m2m()
        if token:
            return render(request, 'ledger/agent_token.html', {'token': token,
                          'endpoint': request.build_absolute_uri(AGENT_MCP_PATH), 'grant': item,
                          'back_href': return_location(request, reverse('agents'))})
        messages.success(request, 'Agent permissions saved.')
        return redirect(return_location(request, reverse('agents')))
    return render(request, 'ledger/form.html', {
        'form': form, 'title': 'Edit agent access' if pk else 'Add an agent',
        'back_href': return_location(request, reverse('agents')),
        'instruction': 'Select the accounts, data, and actions this agent may access.',
    })


@login_required
@require_POST
@transaction.atomic
def revoke_agent(request, pk):
    agent = get_object_or_404(AgentGrant, pk=pk)
    if agent.revoked_at is None:
        agent.revoked_at = timezone.now()
        agent.token_digest = None
        agent.save(update_fields=['revoked_at', 'token_digest'])
    messages.success(request, 'Agent access revoked.')
    return redirect(return_location(request, reverse('agents')))


@login_required
@require_http_methods(['GET', 'POST'])
def agent_change(request, pk):
    change = get_object_or_404(AgentChange.objects.select_related('grant'), pk=pk)
    if request.method == 'POST':
        decision = request.POST.get('decision')
        if decision not in ('approve', 'reject'):
            raise Http404
        resolve_change(pk, decision == 'approve', request.user)
        return redirect(return_location(request, reverse('agent_change', args=[pk])))
    return render(request, 'ledger/agent_change.html', {
        'change': change, 'title': WRITE_OPERATIONS.get(change.operation, change.operation),
        'back_href': return_location(request, reverse('agents')),
        'before': json.dumps(change.before, indent=2) if change.before else None,
        'after': json.dumps(change.after, indent=2) if change.after else None,
    })
