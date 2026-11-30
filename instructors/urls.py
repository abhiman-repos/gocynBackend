from django.urls import path

from instructors.views import (
    InstructorAvatarView,
    InstructorLogoutView,
    InstructorProfileMeView,
    InstructorRegisterView,
    InstructorSigninView,
)
from instructors.search import PublicInstructorDetailView

urlpatterns = [
    # ── public ──
    path("register/", InstructorRegisterView.as_view(), name="instructor-register"),
    path("login/",    InstructorSigninView.as_view(),    name="instructor-login"),
    path("logout/",   InstructorLogoutView.as_view(),   name="instructor-logout"),
    path("<uuid:instructor_id>/", PublicInstructorDetailView.as_view(), name="public-instructor-detail"),

    # ── instructor (Bearer token) ──
    path("me/",        InstructorProfileMeView.as_view(), name="instructor-me"),
    path("me/avatar/", InstructorAvatarView.as_view(),   name="instructor-avatar"),

]
