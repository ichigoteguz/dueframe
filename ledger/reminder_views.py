from datetime import timedelta

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.http import require_http_methods

from .models import ReminderPreferences
from .reminders import ntfy_configured, reminder_rows


class ReminderForm(forms.ModelForm):
    class Meta:
        model = ReminderPreferences
        fields = ['lead_days', 'include_overdue', 'digest_time', 'ntfy_enabled']
        labels = {
            'lead_days': 'Days before a bill is due',
            'include_overdue': 'Include overdue bills',
            'digest_time': 'Daily delivery time (Eastern)',
            'ntfy_enabled': 'Send a daily ntfy notification',
        }
        widgets = {
            'digest_time': forms.TimeInput(format='%H:%M', attrs={'type': 'time'}),
            'include_overdue': forms.CheckboxInput(attrs={'data-full-width-check': ''}),
            'ntfy_enabled': forms.CheckboxInput(attrs={'data-full-width-check': ''}),
        }

    def __init__(self, *args, configured, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['digest_time'].disabled = not configured
        self.fields['ntfy_enabled'].disabled = not configured
        if not configured:
            self.initial['ntfy_enabled'] = False


@login_required
@require_http_methods(['GET', 'POST'])
def reminders(request):
    preferences = ReminderPreferences.current()
    configured = ntfy_configured()
    form = ReminderForm(request.POST if request.method == 'POST' else None,
                        instance=preferences, configured=configured)
    if request.method == 'POST' and form.is_valid():
        ReminderPreferences.objects.update_or_create(pk=preferences.pk, defaults=form.cleaned_data)
        messages.success(request, 'Reminder settings saved.')
        return redirect(request.get_full_path())
    today = timezone.localdate()
    saved_preferences = ReminderPreferences.current() if request.method == 'POST' else preferences
    return render(request, 'ledger/reminders.html', {
        'form': form,
        'rows': reminder_rows(saved_preferences, today),
        'preferences': saved_preferences,
        'ntfy_configured': configured,
        'through': today + timedelta(days=saved_preferences.lead_days),
    })
