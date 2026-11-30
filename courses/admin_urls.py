from django.urls import path

from courses.views import AdminCourseActionView, AdminCourseDetailView, AdminCourseEnrollmentListView, AdminCourseListView, AdminCourseReviewHistoryView

urlpatterns = [
    path("enrollments/", AdminCourseEnrollmentListView.as_view(), name="admin-course-enrollments"),
    path("history/", AdminCourseReviewHistoryView.as_view(), name="admin-course-review-history"),
    path("", AdminCourseListView.as_view(), name="admin-course-list"),
    path("<uuid:course_id>/", AdminCourseDetailView.as_view(), name="admin-course-detail"),
    path("<uuid:course_id>/action/", AdminCourseActionView.as_view(), name="admin-course-action"),
]
