from django.urls import path
from .views import (
    NotificationActionView, NotificationClearView, NotificationListView,
    NotificationMarkAllReadView, NotificationPreferenceView,
    NotificationReportCreateView, NotificationUnreadCountView,
)

app_name = "instructor_notifications"
urlpatterns = [
    path("", NotificationListView.as_view(instructor_audience=True), name="list"),
    path("unread-count/", NotificationUnreadCountView.as_view(instructor_audience=True), name="unread-count"),
    path("<int:notification_id>/read/", NotificationActionView.as_view(instructor_audience=True), name="read"),
    path("<int:notification_id>/click/", NotificationActionView.as_view(instructor_audience=True), name="click"),
    path("<int:notification_id>/report/", NotificationReportCreateView.as_view(instructor_audience=True), name="report"),
    path("<int:notification_id>/", NotificationActionView.as_view(instructor_audience=True), name="detail"),
    path("mark-all-read/", NotificationMarkAllReadView.as_view(instructor_audience=True), name="mark-all-read"),
    path("clear/", NotificationClearView.as_view(instructor_audience=True), name="clear"),
    path("preferences/", NotificationPreferenceView.as_view(instructor_audience=True), name="preferences"),
]
