from django.contrib import admin

from . import models

admin.site.site_header = 'Policy desk admin'


@admin.register(models.Broker)
class BrokerAdmin(admin.ModelAdmin):
    list_display = ('name', 'role', 'active', 'email', 'user')
    list_filter = ('role', 'active')
    search_fields = ('name', 'aliases', 'email')


@admin.register(models.Rate)
class RateAdmin(admin.ModelAdmin):
    list_display = ('broker', 'rate', 'effective_from', 'effective_to', 'source')


@admin.register(models.Policy)
class PolicyAdmin(admin.ModelAdmin):
    list_display = ('client', 'line', 'policy_number', 'insurer', 'broker')
    search_fields = ('client__name', 'policy_number')
    raw_id_fields = ('client',)


@admin.register(models.PolicyTerm)
class TermAdmin(admin.ModelAdmin):
    list_display = ('policy', 'broker', 'kind', 'status', 'term_start', 'intake_month', 'premium', 'source')
    list_filter = ('status', 'source', 'kind')
    search_fields = ('policy__client__name', 'policy__policy_number')
    raw_id_fields = ('policy', 'renewal_of', 'paid_statement')


@admin.register(models.Statement)
class StatementAdmin(admin.ModelAdmin):
    list_display = ('month', 'status', 'commissions', 'transfer_total', 'approved_at')
    exclude = ('parsed',)


@admin.register(models.StatementLine)
class LineAdmin(admin.ModelAdmin):
    list_display = ('statement', 'insured', 'policy_number', 'txn', 'bucket', 'broker', 'commission', 'producer_pay')
    list_filter = ('statement', 'bucket')
    search_fields = ('insured', 'policy_number', 'invoice')
    raw_id_fields = ('term', 'created_term')


admin.site.register([models.Insurer, models.Client, models.Adjustment, models.BrokerStatement])


@admin.register(models.AuditEvent)
class AuditAdmin(admin.ModelAdmin):
    list_display = ('at', 'user', 'action', 'object_type', 'object_id')
    readonly_fields = [f.name for f in models.AuditEvent._meta.fields]


@admin.register(models.PolicyChange)
class PolicyChangeAdmin(admin.ModelAdmin):
    list_display = ('policy', 'broker', 'status', 'requested_at', 'picked_by', 'done_at')
    list_filter = ('status',)
    raw_id_fields = ('policy', 'term')
