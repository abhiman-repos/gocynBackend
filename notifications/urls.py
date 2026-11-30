from django.urls import path
from .views import (
    NotificationActionView, NotificationClearView, NotificationListView,
    NotificationMarkAllReadView, NotificationPreferenceView,
    NotificationReportCreateView, NotificationUnreadCountView,
)
from .issue_reports import IssueReportCreateView

app_name = "notifications"
urlpatterns = [
    path("issue-reports/", IssueReportCreateView.as_view(), name="issue-report-create"),
    path("", NotificationListView.as_view(instructor_audience=False), name="notification-list"),
    path("unread-count/", NotificationUnreadCountView.as_view(instructor_audience=False), name="notification-unread-count"),
    path("<int:notification_id>/read/", NotificationActionView.as_view(instructor_audience=False), name="notification-read"),
    path("<int:notification_id>/click/", NotificationActionView.as_view(instructor_audience=False), name="notification-click"),
    path("<int:notification_id>/report/", NotificationReportCreateView.as_view(instructor_audience=False), name="notification-report"),
    path("<int:notification_id>/", NotificationActionView.as_view(instructor_audience=False), name="notification-detail"),
    path("mark-all-read/", NotificationMarkAllReadView.as_view(instructor_audience=False), name="notification-mark-all-read"),
    path("clear/", NotificationClearView.as_view(instructor_audience=False), name="notification-clear"),
    path("preferences/", NotificationPreferenceView.as_view(instructor_audience=False), name="notification-preferences"),
]
