from django.urls import path

from .views import (
    AdminOpportunityAnalyticsView,
    AdminOpportunityApplicationDetailView,
    AdminOpportunityApplicationsView,
    AdminOpportunityAudienceView,
    AdminOpportunityDetailView,
    AdminOpportunityListCreateView,
)

urlpatterns = [
    path("analytics/", AdminOpportunityAnalyticsView.as_view(), name="opportunity-analytics"),
    path("audience/", AdminOpportunityAudienceView.as_view(), name="opportunity-audience"),
    path("", AdminOpportunityListCreateView.as_view(), name="opportunity-list-create"),
    path("<uuid:opportunity_id>/", AdminOpportunityDetailView.as_view(), name="opportunity-detail"),
    path("<uuid:opportunity_id>/applications/", AdminOpportunityApplicationsView.as_view(), name="opportunity-applications"),
    path("<uuid:opportunity_id>/applications/<uuid:application_id>/", AdminOpportunityApplicationDetailView.as_view(), name="opportunity-application-detail"),
    path("<uuid:opportunity_id>/notify/", AdminOpportunityAudienceView.as_view(), name="opportunity-notify"),
]
