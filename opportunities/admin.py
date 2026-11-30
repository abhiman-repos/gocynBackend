from django.contrib import admin

from .models import Opportunity, OpportunityApplication


@admin.register(Opportunity)
class OpportunityAdmin(admin.ModelAdmin):
    list_display = ("title", "kind", "company", "career_interest", "status", "application_deadline", "created_at")
    list_filter = ("kind", "status", "workplace_type", "employment_type")
    search_fields = ("title", "company", "career_interest", "location")
    readonly_fields = ("opportunity_id", "created_at", "updated_at")


@admin.register(OpportunityApplication)
class OpportunityApplicationAdmin(admin.ModelAdmin):
    list_display = ("full_name", "email", "opportunity", "status", "submitted_at")
    list_filter = ("status", "opportunity__kind", "submitted_at")
    search_fields = ("full_name", "email", "opportunity__title", "opportunity__company")
    readonly_fields = ("application_id", "resume_key", "resume_name", "resume_size", "submitted_at", "updated_at")
