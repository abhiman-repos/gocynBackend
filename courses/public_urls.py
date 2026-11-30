from django.urls import path

from courses.views import CourseCertificateDetailView, CourseCouponQuoteView, CourseEnrollmentView, CourseLearningView, CourseLessonPlaybackView, CourseLessonPreviewView, CourseLessonProgressView, CoursePaymentOrderView, CoursePaymentVerifyView, CourseReviewsView, MyCourseCertificatesView, MyCourseEnrollmentsView, MyCourseInvoicesView, PublicCourseCertificateVerificationView, PublicCourseDetailView, PublicCourseListView, RecommendedCoursesView, RazorpayCourseWebhookView
from courses.promotions import PublicPromotionCampaignsView, PublicPromotionEventView

urlpatterns = [
    path("promotions/", PublicPromotionCampaignsView.as_view(), name="public-course-promotions"),
    path("promotions/<uuid:campaign_id>/events/", PublicPromotionEventView.as_view(), name="course-promotion-event"),
    path("my-enrollments/", MyCourseEnrollmentsView.as_view(), name="my-course-enrollments"),
    path("my-certificates/", MyCourseCertificatesView.as_view(), name="my-course-certificates"),
    path("my-invoices/", MyCourseInvoicesView.as_view(), name="my-course-invoices"),
    path("certificates/<uuid:certificate_id>/", CourseCertificateDetailView.as_view(), name="course-certificate-detail"),
    path("certificates/verify/<uuid:certificate_id>/", PublicCourseCertificateVerificationView.as_view(), name="public-course-certificate-verification"),
    path("payments/razorpay/webhook/", RazorpayCourseWebhookView.as_view(), name="razorpay-course-webhook"),
    path("enroll/", CourseEnrollmentView.as_view(), name="course-enroll"),
    path("<uuid:course_id>/enrollment/", CourseEnrollmentView.as_view(), name="course-enrollment-status"),
    path("<uuid:course_id>/payment-order/", CoursePaymentOrderView.as_view(), name="course-payment-order"),
    path("<uuid:course_id>/coupon-quote/", CourseCouponQuoteView.as_view(), name="course-coupon-quote"),
    path("<uuid:course_id>/payment-verify/", CoursePaymentVerifyView.as_view(), name="course-payment-verify"),
    path("<uuid:course_id>/learning/", CourseLearningView.as_view(), name="course-learning"),
    path("<uuid:course_id>/lessons/<uuid:lesson_id>/preview/", CourseLessonPreviewView.as_view(), name="course-lesson-preview"),
    path("<uuid:course_id>/lessons/<uuid:lesson_id>/progress/", CourseLessonProgressView.as_view(), name="course-lesson-progress"),
    path("<uuid:course_id>/lessons/<uuid:lesson_id>/playback/", CourseLessonPlaybackView.as_view(), name="course-lesson-playback"),
    path("list/", PublicCourseListView.as_view(), name="public-course-list"),
    path("recommended/", RecommendedCoursesView.as_view(), name="recommended-courses"),
    path("<uuid:course_id>/reviews/", CourseReviewsView.as_view(), name="course-reviews"),
    path("<uuid:course_id>/", PublicCourseDetailView.as_view(), name="public-course-detail"),
]
