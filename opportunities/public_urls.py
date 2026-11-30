from django.urls import path

from .views import OpportunityApplicationView, PublicOpportunityDetailView, PublicOpportunityListView

urlpatterns = [
    path("", PublicOpportunityListView.as_view(), name="opportunity-public-list"),
    path("<uuid:opportunity_id>/", PublicOpportunityDetailView.as_view(), name="opportunity-public-detail"),
    path("<uuid:opportunity_id>/application/", OpportunityApplicationView.as_view(), name="opportunity-application"),
]
