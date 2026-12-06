from django.contrib.auth.views import LogoutView
from django.urls import path, register_converter
from django.views.generic import TemplateView

from . import agent_mcp, agent_views, bank_views, planning_views, reminder_views, statement_views, transaction_type_views, views
from . import update_views


class DigestConverter:
    regex = '[0-9a-f]{64}'

    def to_python(self, value):
        return value

    def to_url(self, value):
        return value


register_converter(DigestConverter, 'digest')

urlpatterns = [
    path('', views.dashboard, name='dashboard'),
    path('calendar/', views.schedule, name='calendar'),
    path('reminders/', reminder_views.reminders, name='reminders'),
    path('tracker/', views.tracker, name='tracker'),
    path('accounts/', views.accounts, name='accounts'),
    path('accounts/new/', views.edit_account, name='account_new'),
    path('accounts/<int:pk>/', views.edit_account, name='account_edit'),
    path('accounts/<int:pk>/delete/', views.delete_account, name='account_delete'),
    path('accounts/<int:pk>/restore/', views.restore_account, name='account_restore'),
    path('accounts/<int:account_pk>/statements/', views.statements, name='statements'),
    path('accounts/<int:account_pk>/statements/new/', views.edit_statement, name='statement_new'),
    path('accounts/<int:account_pk>/statements/<int:pk>/', views.edit_statement, name='statement_edit'),
    path('accounts/<int:account_pk>/promotions/', views.promotions, name='promotions'),
    path('accounts/<int:account_pk>/promotions/new/', views.edit_promotion, name='promotion_new'),
    path('accounts/<int:account_pk>/promotions/<int:pk>/', views.edit_promotion, name='promotion_edit'),
    path('obligations/', views.definitions, name='definitions'),
    path('obligations/new/', views.edit_definition, name='definition_new'),
    path('obligations/<int:pk>/', views.edit_definition, name='definition_edit'),
    path('tracker/new/', views.edit_obligation, name='obligation_new'),
    path('tracker/<int:pk>/', views.edit_obligation, name='obligation_edit'),
    path('tracker/<int:pk>/amount/', views.edit_amount, name='obligation_amount'),
    path('tracker/<int:pk>/post/', views.post_quick_payment, name='obligation_post'),
    path('payments/', views.payments, name='payments'),
    path('payments/new/', views.new_payment, name='payment_new'),
    path('payments/<int:pk>/state/', views.change_payment, name='payment_state'),
    path('forecast/', views.forecast, name='forecast'),
    path('income/', views.income, name='income'),
    path('income/new/', views.edit_income, name='income_new'),
    path('income/savings-transfers/new/', views.edit_savings_transfer, name='savings_transfer_new'),
    path('income/savings-transfers/<int:pk>/', views.edit_savings_transfer, name='savings_transfer_edit'),
    path('income/<int:pk>/', views.edit_income, name='income_edit'),
    path('income/<int:pk>/deposit/<str:expected>/', views.receive_income, name='income_receive'),
    path('transactions/', planning_views.transactions, name='transactions'),
    path('transactions/new/', planning_views.edit_transaction, name='transaction_new'),
    path('transactions/types/', transaction_type_views.transaction_types, name='transaction_types'),
    path('transactions/types/new/', transaction_type_views.edit_type, name='transaction_type_new'),
    path('transactions/types/<int:pk>/edit/', transaction_type_views.edit_type, name='transaction_type_edit'),
    path('transactions/types/visibility/', transaction_type_views.change_type_visibility, name='transaction_type_visibility'),
    path('transactions/<int:pk>/', planning_views.edit_transaction, name='transaction_edit'),
    path('transactions/<int:pk>/merge-repayment/', planning_views.merge_repayment, name='transaction_merge_repayment'),
    path('transactions/<int:pk>/delete/', planning_views.delete_transaction, name='transaction_delete'),
    path('transactions/<int:pk>/keep-manual/', planning_views.unlink_transaction, name='transaction_unlink'),
    path('transactions/from/<str:source_type>/<int:source_pk>/', planning_views.edit_transaction, name='transaction_from_source'),
    path('transactions/reconcile/', planning_views.reconciliation, name='reconciliation'),
    path('transactions/reconcile/<str:source_type>/<int:source_pk>/', planning_views.link_transaction, name='transaction_link'),
    path('transactions/classification/', planning_views.classification, name='classification'),
    path('transactions/classification/<str:item>/new/', planning_views.edit_classification, name='classification_new'),
    path('transactions/classification/<str:item>/<int:pk>/', planning_views.edit_classification, name='classification_edit'),
    path('budgets/', planning_views.budgets, name='budgets'),
    path('budgets/new/', planning_views.edit_budget, name='budget_new'),
    path('budgets/<int:pk>/', planning_views.edit_budget, name='budget_edit'),
    path('debts/', planning_views.debts, name='debts'),
    path('debts/new/', planning_views.edit_debt, name='debt_new'),
    path('debts/<int:pk>/', planning_views.debt_detail, name='debt_detail'),
    path('debts/<int:pk>/edit/', planning_views.edit_debt, name='debt_edit'),
    path('debts/<int:debt_pk>/quotes/new/', planning_views.edit_quote, name='quote_new'),
    path('debts/<int:debt_pk>/quotes/<int:pk>/', planning_views.edit_quote, name='quote_edit'),
    path('data/', views.data_tools, name='data_tools'),
    path('data/history/', statement_views.import_history, name='import_history'),
    path('data/bank/refresh/', bank_views.queue_bank_refresh, name='bank_refresh'),
    path('data/bank/', bank_views.bank_connection, name='bank_connection'),
    path('data/statements/', statement_views.statement_imports, name='statement_imports'),
    path('data/statements/<int:pk>/', statement_views.review_statement_import, name='statement_import_review'),
    path('data/statements/<int:pk>/delete/', statement_views.delete_statement_import, name='statement_import_delete'),
    path('data/statements/<int:pk>/restore/', statement_views.restore_statement_import, name='statement_import_restore'),
    path('data/statements/<int:pk>/download/', statement_views.download_statement, name='statement_import_download'),
    path('data/statements/<int:pk>/original/delete/', statement_views.delete_original_pdf, name='statement_original_delete'),
    path('data/agents/', agent_views.agents, name='agents'),
    path('data/agents/new/', agent_views.edit_agent, name='agent_new'),
    path('data/agents/<int:pk>/edit/', agent_views.edit_agent, name='agent_edit'),
    path('data/agents/<int:pk>/revoke/', agent_views.revoke_agent, name='agent_revoke'),
    path('data/agents/changes/<int:pk>/', agent_views.agent_change, name='agent_change'),
    path('agent/mcp', agent_mcp.mcp_endpoint, name='agent_mcp'),
    path('.well-known/oauth-protected-resource/agent/mcp', agent_mcp.protected_resource, name='agent_resource_metadata'),
    path('setup/', views.setup_guide, name='setup_guide'),
    path('setup/entry/<int:pk>/', views.resolve_setup_entry, name='setup_entry'),
    path('setup/amount/<int:pk>/unknown/', views.keep_setup_amount_unknown, name='setup_unknown_amount'),
    path('setup/<str:step>/', views.setup_guide, name='setup_step'),
    path('data/workbook/<digest:digest>/', views.import_review, name='import_review'),
    path('data/workbook/<digest:digest>/original/delete/', views.delete_original_workbook, name='workbook_original_delete'),
    path('data/export/<str:kind>/', views.export_data, name='export_data'),
    path('about/', update_views.about, name='about'),
    path('about/update-status/', update_views.update_progress, name='update_progress'),
    path('login/', views.OwnerLoginView.as_view(), name='login'),
    path('logout/', LogoutView.as_view(), name='logout'),
    path('health/', views.health, name='health'),
    path('manifest.webmanifest', TemplateView.as_view(template_name='pwa/manifest.webmanifest',
                                                     content_type='application/manifest+json')),
    path('sw.js', TemplateView.as_view(template_name='pwa/sw.js', content_type='text/javascript')),
    path('offline/', TemplateView.as_view(template_name='pwa/offline.html')),
]
