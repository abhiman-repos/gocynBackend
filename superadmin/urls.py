from django.urls import include, path
from superadmin.views import (
    AdminAccessGrantDetailView,
    AdminAccessGrantListCreateView,
    AdminLogoutView,
    AdminSessionView,
    DefaultAdminCredentialsView,
    AdminLoginView,
    AdminResendOTPView,
    AdminVerifyOTPView,
    AdminInstructorActionView,
    AdminInstructorDetailView,
    AdminInstructorListView,
)
from superadmin.ads import AdEventTrackView, AdminAdDetailView, AdminAdsListCreateView, PublicActiveAdsView
from courses.views import AdminCourseCouponDetailView, AdminCourseCouponsView
from courses.earnings import AdminEarningsView, AdminPayoutDetailView, AdminPayoutListView
from superadmin.notification_analytics import AdminNotificationAnalyticsView
from superadmin.notification_management import AdminNotificationCreateView
from superadmin.notification_reports import AdminNotificationReportDetailView, AdminNotificationReportsView
from notifications.issue_reports import AdminIssueReportDetailView, AdminIssueReportsView
from courses.promotions import AdminPromotionCampaignDetailView, AdminPromotionCampaignsView, AdminPromotionPricingView

urlpatterns = [

    # ── partner admin auth (OTP via Brevo) ──
    path("send-otp/",    AdminLoginView.as_view(),       name="admin-send-otp"),
    path("login/",       AdminLoginView.as_view(),       name="admin-login"),
    path("verify-otp/",  AdminVerifyOTPView.as_view(),   name="admin-verify-otp"),
    path("resend-otp/",  AdminResendOTPView.as_view(),   name="admin-resend-otp"),
    path("logout/",      AdminLogoutView.as_view(),      name="admin-logout"),
    path("session/",     AdminSessionView.as_view(),     name="admin-session"),
    path("access/",      AdminAccessGrantListCreateView.as_view(), name="admin-access-list-create"),
    path("access/<uuid:grant_id>/", AdminAccessGrantDetailView.as_view(), name="admin-access-detail"),
    path("credentials/", DefaultAdminCredentialsView.as_view(), name="default-admin-credentials"),
    path("instructors/",                              AdminInstructorListView.as_view(),   name="admin-instructor-list"),
    path("instructors/<uuid:instructor_id>/",         AdminInstructorDetailView.as_view(), name="admin-instructor-detail"),
    path("instructors/<uuid:instructor_id>/action/",  AdminInstructorActionView.as_view(), name="admin-instructor-action"),
    path("courses/", include("courses.admin_urls")),
    path("opportunities/", include("opportunities.admin_urls")),
    path("coupons/", AdminCourseCouponsView.as_view(), name="admin-course-coupons"),
    path("coupons/<uuid:coupon_id>/", AdminCourseCouponDetailView.as_view(), name="admin-course-coupon-detail"),
    path("ads/active/", PublicActiveAdsView.as_view(), name="public-active-ads"),
    path("ads/", AdminAdsListCreateView.as_view(), name="admin-ads-list-create"),
    path("ads/<uuid:ad_id>/", AdminAdDetailView.as_view(), name="admin-ad-detail"),
    path("ads/<uuid:ad_id>/events/", AdEventTrackView.as_view(), name="admin-ad-event-track"),
    path("promotions/", AdminPromotionCampaignsView.as_view(), name="admin-course-promotions"),
    path("promotions/pricing/", AdminPromotionPricingView.as_view(), name="admin-course-promotion-pricing"),
    path("promotions/<uuid:campaign_id>/", AdminPromotionCampaignDetailView.as_view(), name="admin-course-promotion-detail"),
    path("earnings/", AdminEarningsView.as_view(), name="admin-earnings"),
    path("notification-analytics/", AdminNotificationAnalyticsView.as_view(), name="admin-notification-analytics"),
    path("notifications/", AdminNotificationCreateView.as_view(), name="admin-notifications"),
    path("notification-reports/", AdminNotificationReportsView.as_view(), name="admin-notification-reports"),
    path("notification-reports/<int:report_id>/", AdminNotificationReportDetailView.as_view(), name="admin-notification-report-detail"),
    path("issue-reports/", AdminIssueReportsView.as_view(), name="admin-issue-reports"),
    path("issue-reports/<int:report_id>/", AdminIssueReportDetailView.as_view(), name="admin-issue-report-detail"),
    path("payouts/", AdminPayoutListView.as_view(), name="admin-payout-list"),
    path("payouts/<uuid:request_id>/", AdminPayoutDetailView.as_view(), name="admin-payout-detail"),
]
