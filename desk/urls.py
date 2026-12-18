from django.urls import path

from . import views

urlpatterns = [
    path('', views.home, name='home'),
    path('policies/', views.policy_list, name='policy_list'),
    path('policies/new/', views.intake_new, name='intake_new'),
    path('policies/<int:pk>/', views.policy_detail, name='policy_detail'),
    path('clients/<int:pk>/', views.client_detail, name='client_detail'),
    path('terms/<int:pk>/', views.term_detail, name='term_detail'),
    path('terms/<int:pk>/edit/', views.term_edit, name='term_edit'),
    path('terms/<int:pk>/change/', views.change_new, name='change_new'),
    path('terms/<int:pk>/<str:action>/', views.term_action, name='term_action'),
    path('queue/', views.upload_queue, name='upload_queue'),
    path('changes/<int:pk>/<str:action>/', views.change_action, name='change_action'),
    path('renewals/', views.renewals, name='renewals'),
    path('payroll/', views.payroll, name='payroll'),
    path('payroll/policies.json', views.payroll_export, name='payroll_export'),
    path('payroll/upload/', views.payroll_upload, name='payroll_upload'),
    path('payroll/<int:pk>/', views.payroll_month, name='payroll_month'),
    path('payroll/<int:pk>/email/', views.payroll_email, name='payroll_email'),
    path('payroll/<int:pk>/statements.zip', views.statements_zip, name='statements_zip'),
    path('payroll/totals/', views.payroll_totals, name='payroll_totals'),
    path('statements/<int:pk>.pdf', views.broker_statement_pdf, name='broker_statement_pdf'),
    path('me/statements/', views.my_statements, name='my_statements'),
    path('brokers/', views.broker_list, name='broker_list'),
    path('brokers/new/', views.broker_edit, name='broker_new'),
    path('brokers/<int:pk>/', views.broker_edit, name='broker_edit'),
    path('people/', views.people, name='people'),
    path('people/<int:pk>/toggle/', views.person_disable, name='person_disable'),
    path('people/<int:pk>/role/', views.person_role, name='person_role'),
    path('audit/', views.audit_log, name='audit_log'),
]
