from django.conf import settings
from django.core.exceptions import ValidationError as DjangoValidationError
from django.core.mail import send_mail
from django.contrib.auth import get_user_model
from django.db import transaction, IntegrityError
from rest_framework import status
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework_simplejwt.tokens import RefreshToken
from rest_framework_simplejwt.exceptions import TokenError
from django.contrib.auth.password_validation import validate_password
from .models import UserProfile, GoogleIdentity
from django.contrib.auth.tokens import default_token_generator
from django.core.mail import send_mail
from django.utils.encoding import force_bytes, force_str
from .serializers import (
    RegisterSerializer,
    LoginSerializer,
    MeSerializer,
    ProfileUpdateSerializer,
    ForgotPasswordSerializer,
    ResetPasswordSerializer,
)
from rest_framework.parsers import MultiPartParser, FormParser, JSONParser
from users.serializers import UserProfileSerializer, ProfileCompletionSerializer, MeSerializer, ProfileUpdateSerializer
from rest_framework.permissions import AllowAny
from django.views.decorators.csrf import csrf_exempt
from django.utils.decorators import method_decorator
from django.utils.http import (
    urlsafe_base64_decode,
    urlsafe_base64_encode,
)
from rest_framework.views import APIView
from rest_framework import status
from .google_auth import verify_google_id_token
from django.utils import timezone


User = get_user_model()


def issue_tokens(user):
    refresh = RefreshToken.for_user(user)
    return {
        "access": str(refresh.access_token),
        "refresh": str(refresh),
    }


class RegisterView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request):
        serializer = RegisterSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = serializer.save()

        # Registration alone does not verify the email.
        return Response(
            {
                "user": MeSerializer(user).data,
                "detail": (
                    "Account created successfully. "
                    "Please verify your email."
                    ),
            },
            status=status.HTTP_201_CREATED,
        )


class LoginView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request):
        serializer = LoginSerializer(
            data=request.data,
            context={"request": request},
        )
        serializer.is_valid(raise_exception=True)
        user = serializer.validated_data["user"]
        refresh = RefreshToken.for_user(user)
        
        return Response({
            "refresh": str(refresh),
            "access": str(refresh.access_token),
            "user": {
                "user_id": str(user.user_id),
                "email": user.email,
                "full_name": user.full_name,
                "email_verified": user.email_verified,
                "profile_completed": user.profile_completed,
                "is_profile_completed": user.profile_completed is not None
            }
        }, status=status.HTTP_200_OK)

class ProfileUpdateView(APIView):
    
    permission_classes = [IsAuthenticated]
    
    parser_classes = [
        MultiPartParser,
        FormParser,
        JSONParser,
    ]
    
    def patch(self, request):
        
        serializer = ProfileUpdateSerializer(
            instance=request.user,
            data=request.data,
            partial=True,
        )
        
        serializer.is_valid(raise_exception=True)
        
        user = serializer.save()
        
        return Response({
            "message": "Profile updated successfully",
            "user": MeSerializer(user).data
        })

class GoogleLoginView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request):
        token = request.data.get("credential")

        if not isinstance(token, str) or not token:
            return Response(
                {"detail": "Google credential is required."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        claims = verify_google_id_token(token)

        subject = claims["sub"]
        email = claims["email"].strip().lower()

        if not claims.get("email_verified"):
            return Response(
                {"detail": "Google email is not verified."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        full_name = (
            claims.get("name")
            or " ".join(filter(None, [
                claims.get("given_name"),
                claims.get("family_name"),
            ]))
        )[:150]

        try:
            with transaction.atomic():

                # 1. Check existing Google identity
                identity = (
                    GoogleIdentity.objects
                    .select_related("user")
                    .filter(subject=subject)
                    .first()
                )

                if identity:
                    user = identity.user

                    if not user.is_active:
                        return Response(
                            {"detail": "This account is disabled."},
                            status=status.HTTP_403_FORBIDDEN,
                        )

                    return Response({
                        "user": MeSerializer(user).data,
                        **issue_tokens(user),
                    })

                # 2. Check whether email already exists
                existing_user = User.objects.filter(
                    email__iexact=email
                ).first()

                if existing_user:
                    return Response(
                        {
                            "code": "account_link_required",
                            "detail": (
                                "An account with this email already exists. "
                                "Please sign in and link Google."
                            ),
                        },
                        status=status.HTTP_409_CONFLICT,
                    )

                # 3. Create normal User account
                user = User.objects.create_user(
                    email=email,
                    password=None,
                    full_name=full_name,
                    provider="google",
                    email_verified=True,
                )

                user.set_unusable_password()
                user.save(update_fields=["password"])

                # 4. Create normal UserProfile
                profile, _ = UserProfile.objects.get_or_create(
                    user=user
                )

                if claims.get("picture"):
                    # Only save a Google picture URL if your
                    # avatar_url field is a URLField/CharField.
                    # For ImageField, download and save the image
                    # through your storage backend instead.
                    pass

                # 5. Save Google identity
                GoogleIdentity.objects.create(
                    user=user,
                    subject=subject,
                    email=email,
                )

        except IntegrityError:
            return Response(
                {"detail": "Account creation conflict. Please retry."},
                status=status.HTTP_409_CONFLICT,
            )

        return Response(
            {
                "user": MeSerializer(user).data,
                **issue_tokens(user),
            },
            status=status.HTTP_201_CREATED,
        )


class GoogleLinkView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        token = request.data.get("credential")
        if not isinstance(token, str) or not token:
            return Response(
                {"detail": "Google credential is required."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        claims = verify_google_id_token(token)
        email = claims["email"].strip().lower()

        # Safe initial policy: only link a Google identity that
        # verifies the current account's existing email.
        if email != request.user.email.strip().lower():
            return Response(
                {"detail": "Google email must match your account email."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            with transaction.atomic():
                if GoogleIdentity.objects.filter(
                    user=request.user
                ).exists():
                    return Response(
                        {"detail": "A Google account is already linked."},
                        status=status.HTTP_409_CONFLICT,
                    )

                if GoogleIdentity.objects.filter(
                    subject=claims["sub"]
                ).exists():
                    return Response(
                        {"detail": "This Google account is already linked."},
                        status=status.HTTP_409_CONFLICT,
                    )

                GoogleIdentity.objects.create(
                    user=request.user,
                    subject=claims["sub"],
                    email=email,
                )
        except IntegrityError:
            return Response(
                {"detail": "Account-linking conflict. Please retry."},
                status=status.HTTP_409_CONFLICT,
            )

        return Response({"detail": "Google account linked."})


class MeView(APIView):
    permission_classes = [IsAuthenticated]

    # GET: Retrieve authenticated user's details and profile
    def get(self, request):
        profile, _ = UserProfile.objects.get_or_create(
            user=request.user
        )

        return Response({
            "user": MeSerializer(request.user).data,
            "profile": UserProfileSerializer(profile).data,
            "profile_completed": request.user.profile_completed,
            "is_profile_completed": request.user.profile_completed is not None,
        }, status=status.HTTP_200_OK)

    # PATCH: Update user and profile information
    def patch(self, request):
        with transaction.atomic():
            serializer = ProfileUpdateSerializer(
                instance=request.user,
                data=request.data,
                partial=True,
            )

            serializer.is_valid(raise_exception=True)
            user = serializer.save()

            profile, _ = UserProfile.objects.get_or_create(user=user)

        return Response({
            "message": "Profile updated successfully.",
            "user": MeSerializer(user).data,
            "profile": UserProfileSerializer(profile).data,
            "profile_completed": user.profile_completed,
            "is_profile_completed": user.profile_completed is not None,
        }, status=status.HTTP_200_OK)

    # POST: Complete onboarding
    def post(self, request):
        profile, _ = UserProfile.objects.get_or_create(
            user=request.user
        )

        serializer = ProfileCompletionSerializer(
            instance=profile,
            data=request.data,
            partial=True,
        )

        serializer.is_valid(raise_exception=True)

        with transaction.atomic():
            profile = serializer.save()

            user = request.user
            user.profile_completed = timezone.now()
            user.save(update_fields=["profile_completed"])

        return Response({
            "message": "Onboarding completed successfully.",
            "user": MeSerializer(user).data,
            "profile": UserProfileSerializer(profile).data,
            "profile_completed": user.profile_completed,
            "is_profile_completed": True,
        }, status=status.HTTP_200_OK)



class LogoutView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        refresh_value = request.data.get("refresh")
        if not refresh_value:
            return Response(
                {"detail": "Refresh token is required."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            token = RefreshToken(refresh_value)

            if str(token["user_id"]) != str(request.user.pk):
                return Response(
                    {"detail": "Token does not belong to this user."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            token.blacklist()
        except TokenError:
            return Response(
                {"detail": "Invalid or expired refresh token."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        return Response(status=status.HTTP_204_NO_CONTENT)

class ForgotPasswordView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []
    
    def post(self, request):
        
        serializer = ForgotPasswordSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        
        email = serializer.validated_data["email"].strip()
        user = User.objects.filter(
            email__iexact=email.strip()
        ).first()
        
        if user:
            uid = urlsafe_base64_encode(force_bytes(user.pk))
            token = default_token_generator.make_token(user)
            
            reset_url = (
                f"{settings.FRONTEND_URL.rstrip('/')}"
                f"/auth/reset-password?uid={uid}&token={token}"
            )
            message = (
                "Hello,\n\n"
                "We received a request to reset your Gocyn account password.\n\n"
                f"Reset your password using this link:\n{reset_url}\n\n"
                "If you did not request this, you can ignore this email."
            )
            
            send_mail(
                subject="Reset your Gocyn account password",
                message=message,
                from_email=settings.DEFAULT_FROM_EMAIL,
                recipient_list=[user.email],
                fail_silently=True,
            
            )
        return Response(
            {"detail": "If an account exists, a password reset link will be sent."},
            status=status.HTTP_200_OK,
        )
            
         
class ResetPasswordView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []
    
    
    def post(self, request):
        serializer = ResetPasswordSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        
        uid = serializer.validated_data["uid"]
        token = serializer.validated_data["token"]
        new_password = serializer.validated_data["new_password"]
        
        try:
            user_id = force_str(urlsafe_base64_decode(uid))
            user = User.objects.get(pk=user_id, is_active=True)
        except (
            ValueError,
            TypeError,
            OverflowError,
            User.DoesNotExist
            ):
                return Response(
                    {
                        "detail": "Invalid or expired reset link"
                    },
                    status=status.HTTP_400_BAD_REQUEST,
                )
            
        if not default_token_generator.check_token(user, token):
            return Response(
                {
                    "detail": "Invalid or expired reset link."
                },
                status=status.HTTP_400_BAD_REQUEST,
            )
            
        try:
            validate_password(new_password, user=user)
        except DjangoValidationError as exc:
            
                return Response(
                    {
                        "new_password": list(exc.messages)
                    },
                    status=status.HTTP_400_BAD_REQUEST,
                )
                
        user.set_password(new_password)
        user.save(update_fields=["password"])
        
        return Response(
            {
                "detail":"Your password has been reset successfully",
            },
            status=status.HTTP_200_OK,
        )
