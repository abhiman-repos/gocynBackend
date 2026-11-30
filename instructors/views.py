# instructors/views.py
from django.utils import timezone
from rest_framework import permissions, status
from rest_framework.permissions import IsAdminUser
from rest_framework.response import Response
from rest_framework.views import APIView

from instructors.authentication import (
    InstructorTokenAuthentication,
    generate_instructor_token,
)
from instructors.models import Instructor, InstructorProfile
from instructors.serializers import (
    InstructorProfileSerializer,
    InstructorSigninSerializer,
    InstructorSignupSerializer,
)
from users.models import RevokedAuthToken
from users.token_blacklist import revoke_token


def _resolve_instructor(request) -> Instructor | None:
    """Extract the Instructor from request.user, whichever shape it has."""
    user = request.user
    if hasattr(user, "instructor"):
        return user.instructor
    if isinstance(user, Instructor):
        return user
    return None


# ═════════════════════════════════════════════════════════════
#  PUBLIC — register
# ═════════════════════════════════════════════════════════════
class InstructorRegisterView(APIView):
    permission_classes = [permissions.AllowAny]

    def post(self, request):
        ser = InstructorSignupSerializer(
            data=request.data, context={"request": request}
        )
        ser.is_valid(raise_exception=True)
        d = ser.validated_data

        # 1. auth row
        instructor = Instructor(email=d["email"], phone=d["phone"])
        instructor.set_password(d["password"])
        instructor.save()

        # 2. profile row
        profile = InstructorProfile(
            instructor=instructor,
            full_name=d["fullName"],
            current_role=d["currentRole"],
            company=d["company"],
            years_of_experience=d["yearsOfExperience"],
            social_profile=d.get("socialmediaUrl", ""),
            expertise=d.get("expertise", []),
            skills=d.get("skills", ""),
            bio=d.get("bio", ""),
            offering_type=d.get("offeringType", []),
            teaching_style=d.get("teachingStyle", ""),
            target_audience=d["targetAudience"],
            weekly_availability=d["weeklyAvailability"],
            price_range=d.get("priceRange", ""),
            preferred_language=d.get("preferredLanguages", []),
            past_mentoring_exp=d.get("pastMentoringExp", ""),
            agreed_to_terms=d["agreeToTerms"],
            agreed_to_background=d["agreeToBackground"],
            terms_accepted_at=timezone.now() if d["agreeToTerms"] else None,
            background_accepted_at=timezone.now() if d["agreeToBackground"] else None,
        )

        photo = d.get("profilePhoto")
        if photo:
            profile.profile_photo = photo    # S3 upload happens on .save()
        profile.save()

        # 3. compute + persist admin-facing credential score
        instructor.credential_score = profile.compute_credential_score()
        instructor.save(update_fields=["credential_score"])

        token = generate_instructor_token(instructor)

        return Response(
            {
                "instructor_id": str(instructor.instructor_id),
                "status": instructor.status,
                "credential_score": instructor.credential_score,
                "avatar_url": profile.get_avatar_url(),
                "token": token,
            },
            status=status.HTTP_201_CREATED,
        )


# ═════════════════════════════════════════════════════════════
#  PUBLIC — sign in
# ═════════════════════════════════════════════════════════════
class InstructorSigninView(APIView):
    permission_classes = [permissions.AllowAny]

    def post(self, request):
        ser = InstructorSigninSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        email = ser.validated_data["email"].strip().lower()
        password = ser.validated_data["password"]

        try:
            instructor = Instructor.objects.select_related("profile").get(
                email=email
            )
        except Instructor.DoesNotExist:
            return Response(
                {"message": "Invalid email or password."},
                status=status.HTTP_401_UNAUTHORIZED,
            )

        if not instructor.check_password(password):
            return Response(
                {"message": "Invalid email or password."},
                status=status.HTTP_401_UNAUTHORIZED,
            )

        if instructor.status == Instructor.Status.SUSPENDED:
            return Response(
                {"message": "Account suspended. Contact support."},
                status=status.HTTP_403_FORBIDDEN,
            )

        token = generate_instructor_token(instructor)
        profile = getattr(instructor, "profile", None)

        return Response(
            {
                "token": token,
                "instructor_id": str(instructor.instructor_id),
                "status": instructor.status,
                "credential_score": instructor.credential_score,
                "email": instructor.email,
                "full_name": profile.full_name if profile else "",
                "avatar_url": profile.get_avatar_url() if profile else None,
            }
        )


class InstructorLogoutView(APIView):
    authentication_classes = [InstructorTokenAuthentication]
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request):
        revoke_token(
            request.auth,
            RevokedAuthToken.TokenType.INSTRUCTOR,
            InstructorTokenAuthentication.token_max_age_seconds,
        )
        return Response(status=status.HTTP_204_NO_CONTENT)


# ═════════════════════════════════════════════════════════════
#  INSTRUCTOR — own profile (GET / PATCH)
# ═════════════════════════════════════════════════════════════
class InstructorProfileMeView(APIView):
    authentication_classes = [InstructorTokenAuthentication]
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        instructor = _resolve_instructor(request)
        profile = getattr(instructor, "profile", None)
        if not profile:
            return Response({"error": "Profile not found."}, status=404)

        return Response(
            InstructorProfileSerializer(profile, context={"request": request}).data
        )

    def patch(self, request):
        instructor = _resolve_instructor(request)
        profile = getattr(instructor, "profile", None)
        if not profile:
            return Response({"error": "Profile not found."}, status=404)

        ser = InstructorProfileSerializer(
            profile,
            data=request.data,
            partial=True,
            context={"request": request},
        )
        ser.is_valid(raise_exception=True)
        ser.save()

        # re-score after any credential update
        instructor.credential_score = profile.compute_credential_score()
        instructor.save(update_fields=["credential_score"])

        return Response(
            InstructorProfileSerializer(profile, context={"request": request}).data
        )


# ═════════════════════════════════════════════════════════════
#  INSTRUCTOR — avatar upload / replace / delete
# ═════════════════════════════════════════════════════════════
class InstructorAvatarView(APIView):
    authentication_classes = [InstructorTokenAuthentication]
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request):
        instructor = _resolve_instructor(request)
        profile = getattr(instructor, "profile", None)
        if not profile:
            return Response({"error": "Profile not found."}, status=404)

        photo = (
            request.FILES.get("profilePhoto")
            or request.FILES.get("profile_photo")
            or request.FILES.get("avatar")
        )
        if not photo:
            return Response({"error": "No file provided."}, status=400)
        if photo.size > 5 * 1024 * 1024:
            return Response({"error": "Max file size is 5 MB."}, status=400)
        if photo.content_type not in {"image/jpeg", "image/jpg", "image/png"}:
            return Response({"error": "Only JPG or PNG allowed."}, status=400)

        profile.replace_avatar(photo)
        return Response(
            {"avatar_url": profile.get_avatar_url(), "has_avatar": True},
            status=200,
        )

    def delete(self, request):
        instructor = _resolve_instructor(request)
        profile = getattr(instructor, "profile", None)
        if not profile:
            return Response({"error": "Profile not found."}, status=404)

        profile.delete_avatar()
        return Response(status=204)


