import secrets
from datetime import timedelta

from django.contrib.auth import authenticate
from django.contrib.auth import get_user_model
from django.contrib.auth.hashers import check_password, make_password
from django.db import IntegrityError, transaction
from django.utils import timezone
from rest_framework.permissions import AllowAny
from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework.permissions import IsAdminUser
from superadmin.models import AdminAccessGrant, AdminOTPChallenge
from users.models import RevokedAuthToken
from users.token_blacklist import is_token_revoked, revoke_token
from superadmin.serializers import (
    AdminAccessGrantCreateSerializer,
    AdminAccessGrantReadSerializer,
    AdminAccessGrantUpdateSerializer,
    AdminLoginSerializer,
    AdminResendOTPSerializer,
    AdminVerifyOTPSerializer,
    DefaultAdminCredentialsSerializer,
)
from superadmin.emails import send_admin_otp_email, BrevoEmailError
from instructors.models import Instructor
from instructors.serializers import (
    AdminInstructorListSerializer,
    AdminInstructorDetailSerializer,
)
from django.core import signing
from rest_framework.authentication import BaseAuthentication
from rest_framework.exceptions import AuthenticationFailed
from rest_framework.permissions import BasePermission
from superadmin.permissions import (
    get_default_admin,
    has_admin_access,
    is_default_admin,
    IsDefaultAdmin,
)

User = get_user_model()

ADMIN_TOKEN_SALT = "partner-admin-auth"
ADMIN_TOKEN_TTL_SECONDS = 60 * 60 * 12        # 12 hours
ADMIN_OTP_TTL_MINUTES = 5


def _admin_account_payload(user, grant, owner):
    is_owner = bool(owner and user.pk == owner.pk)
    now = timezone.now()
    if is_owner:
        access_status = "owner"
    elif grant and grant.revoked_at:
        access_status = "blocked"
    elif not user.is_active:
        access_status = "disabled"
    elif grant is None:
        access_status = "unmanaged"
    elif grant.expires_at <= now:
        access_status = "expired"
    else:
        access_status = "active"

    return {
        "grant_id": str(grant.grant_id if grant else user.pk),
        "user_id": str(user.pk),
        "email": user.email,
        "full_name": user.full_name,
        "is_default_admin": is_owner,
        "has_grant": grant is not None,
        "is_active": access_status in {"owner", "active"},
        "access_status": access_status,
        "expires_at": grant.expires_at if grant else None,
        "created_at": grant.created_at if grant else user.date_joined,
        "created_by_email": grant.created_by.email if grant else None,
        "revoked_at": grant.revoked_at if grant else None,
        "revoked_by_email": grant.revoked_by.email if grant and grant.revoked_by else None,
    }


def _issue_otp_challenge(user, request):
    otp = f"{secrets.randbelow(1_000_000):06d}"
    # Only the newest outstanding code for an account remains usable.
    AdminOTPChallenge.objects.filter(user=user, consumed=False).update(consumed=True)
    challenge = AdminOTPChallenge.objects.create(
        user=user,
        otp_hash=make_password(otp),
        expires_at=timezone.now() + timedelta(minutes=ADMIN_OTP_TTL_MINUTES),
        ip_address=request.META.get("REMOTE_ADDR"),
        user_agent=request.META.get("HTTP_USER_AGENT", "")[:300],
    )
    try:
        send_admin_otp_email(user.email, otp, ADMIN_OTP_TTL_MINUTES)
    except BrevoEmailError:
        challenge.email_error = "OTP email delivery failed."
        challenge.save(update_fields=["email_error"])
        raise
    challenge.email_sent = True
    challenge.save(update_fields=["email_sent"])
    return challenge


class AdminLoginView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request):
        serializer = AdminLoginSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = authenticate(
            request=request,
            email=serializer.validated_data["email"].strip().lower(),
            password=serializer.validated_data["password"],
        )
        if user is None or not has_admin_access(user):
            return Response({"detail": "Invalid email or password."}, status=401)
        try:
            challenge = _issue_otp_challenge(user, request)
        except BrevoEmailError:
            return Response({"detail": "Unable to deliver verification code."}, status=502)
        return Response({"challenge_id": challenge.challenge_id, "detail": "Verification code sent."})


class AdminVerifyOTPView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request):
        serializer = AdminVerifyOTPSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        now = timezone.now()
        with transaction.atomic():
            challenges = AdminOTPChallenge.objects.select_for_update().select_related("user")
            if serializer.validated_data.get("challenge_id"):
                challenge = challenges.filter(
                    challenge_id=serializer.validated_data["challenge_id"]
                ).first()
            else:
                challenge = challenges.filter(
                    user__email__iexact=serializer.validated_data["email"],
                    consumed=False,
                    expires_at__gt=now,
                    email_sent=True,
                ).order_by("-created_at").first()
            if (challenge is None or challenge.consumed or challenge.expires_at <= now
                    or not challenge.email_sent or challenge.attempts >= challenge.max_attempts):
                return Response({"detail": "Invalid or expired verification challenge."}, status=400)
            challenge.attempts += 1
            if not check_password(serializer.validated_data["otp"], challenge.otp_hash):
                if challenge.attempts >= challenge.max_attempts:
                    challenge.consumed = True
                challenge.save(update_fields=["attempts", "consumed"])
                return Response({"detail": "Invalid or expired verification challenge."}, status=400)
            if not has_admin_access(challenge.user):
                challenge.consumed = True
                challenge.save(update_fields=["attempts", "consumed"])
                return Response({"detail": "Admin account disabled."}, status=403)
            challenge.consumed = True
            challenge.save(update_fields=["attempts", "consumed"])
            token = generate_admin_token(challenge.user)
        return Response({"token": token, "detail": "Admin login successful."})


class AdminResendOTPView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request):
        serializer = AdminResendOTPSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        now = timezone.now()
        challenge = AdminOTPChallenge.objects.select_related("user").filter(
            challenge_id=serializer.validated_data["challenge_id"],
            consumed=False,
            expires_at__gt=now,
            email_sent=True,
        ).first()
        if challenge is None or not challenge.user.is_active or not challenge.user.is_staff:
            return Response({"detail": "Invalid or expired verification challenge."}, status=400)
        AdminOTPChallenge.objects.filter(user=challenge.user, consumed=False).update(consumed=True)
        try:
            new_challenge = _issue_otp_challenge(challenge.user, request)
        except BrevoEmailError:
            return Response({"detail": "Unable to deliver verification code."}, status=502)
        return Response({"challenge_id": new_challenge.challenge_id, "detail": "Verification code sent."})



def generate_admin_token(user) -> str:
    return signing.dumps(
        {"uid": str(user.pk), "staff": bool(user.is_staff), "super": bool(user.is_superuser)},
        salt=ADMIN_TOKEN_SALT,
        compress=True,
    )


class PartnerAdminTokenAuthentication(BaseAuthentication):
    """
    Bearer-token auth scoped to the partner admin. Does NOT fall back
    to SessionAuthentication — forces OTP for every admin action.
    """

    def authenticate(self, request):
        headers = getattr(request, "headers", None)
        auth = (
            headers.get("Authorization", "")
            if headers
            else request.META.get("HTTP_AUTHORIZATION", "")
        )
        if not auth or not auth.lower().startswith("bearer "):
            return None

        token = auth.split(" ", 1)[1].strip()
        try:
            data = signing.loads(
                token, salt=ADMIN_TOKEN_SALT, max_age=ADMIN_TOKEN_TTL_SECONDS
            )
        except signing.SignatureExpired:
            raise AuthenticationFailed("Admin session expired. Please log in again.")
        except signing.BadSignature:
            raise AuthenticationFailed("Invalid admin token.")

        if is_token_revoked(token, RevokedAuthToken.TokenType.ADMIN):
            raise AuthenticationFailed("Admin token has been revoked.")

        from django.contrib.auth import get_user_model
        User = get_user_model()
        try:
            user = User.objects.get(pk=data.get("uid"))
        except User.DoesNotExist:
            raise AuthenticationFailed("Admin user not found.")

        if not has_admin_access(user):
            raise AuthenticationFailed("Admin access is inactive or has expired.")

        return (user, token)


class IsPartnerAdmin(BasePermission):
    def has_permission(self, request, view):
        u = getattr(request, "user", None)
        if not u or not u.is_authenticated:
            return False
        return bool(u.is_staff or u.is_superuser)


class AdminLogoutView(APIView):
    authentication_classes = [PartnerAdminTokenAuthentication]
    permission_classes = [IsAdminUser]

    def post(self, request):
        revoke_token(
            request.auth,
            RevokedAuthToken.TokenType.ADMIN,
            ADMIN_TOKEN_TTL_SECONDS,
        )
        return Response(status=204)


class AdminSessionView(APIView):
    authentication_classes = [PartnerAdminTokenAuthentication]
    permission_classes = [IsAdminUser]

    def get(self, request):
        grant = getattr(request.user, "admin_access_grant", None)
        return Response({
            "email": request.user.email,
            "is_default_admin": is_default_admin(request.user),
            "access_expires_at": grant.expires_at if grant else None,
            # Sliding admin session: a valid session check renews the signed
            # token, while access-grant/revocation checks still run each time.
            "token": generate_admin_token(request.user),
        })


class AdminAccessGrantListCreateView(APIView):
    authentication_classes = [PartnerAdminTokenAuthentication]
    permission_classes = [IsDefaultAdmin]

    def get(self, request):
        owner = get_default_admin()
        users = {
            user.pk: user
            for user in User.objects.filter(is_staff=True)
        }
        if owner:
            users[owner.pk] = owner

        grants = list(
            AdminAccessGrant.objects.select_related(
                "user", "created_by", "revoked_by"
            ).all()
        )
        grants_by_user = {grant.user_id: grant for grant in grants}
        for grant in grants:
            users[grant.user_id] = grant.user

        rows = [
            _admin_account_payload(user, grants_by_user.get(user_id), owner)
            for user_id, user in users.items()
        ]
        rows.sort(key=lambda row: (row["access_status"] != "owner", row["email"].lower()))
        return Response(rows)

    def post(self, request):
        serializer = AdminAccessGrantCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        try:
            with transaction.atomic():
                user = User.objects.select_for_update().filter(
                    email__iexact=data["email"]
                ).first()
                if user is None:
                    user = User.objects.create_user(
                        email=data["email"],
                        password=data["password"],
                        full_name=data["full_name"],
                        is_active=True,
                        is_staff=True,
                        is_superuser=False,
                    )
                    grant = AdminAccessGrant.objects.create(
                        user=user,
                        expires_at=data["expires_at"],
                        created_by=request.user,
                    )
                else:
                    if is_default_admin(user):
                        return Response(
                            {"detail": "The default admin cannot be granted temporary access."},
                            status=400,
                        )
                    grant = AdminAccessGrant.objects.select_for_update().filter(user=user).first()
                    user.set_password(data["password"])
                    user.is_active = True
                    user.is_staff = True
                    user.is_superuser = False
                    user.save(update_fields=["password", "is_active", "is_staff", "is_superuser"])
                    if grant is None:
                        grant = AdminAccessGrant.objects.create(
                            user=user,
                            expires_at=data["expires_at"],
                            created_by=request.user,
                        )
                    else:
                        grant.expires_at = data["expires_at"]
                        grant.created_by = request.user
                        grant.revoked_at = None
                        grant.revoked_by = None
                        grant.save(update_fields=[
                            "expires_at", "created_by", "revoked_at", "revoked_by", "updated_at"
                        ])
        except IntegrityError:
            return Response({"detail": "An account with this email already exists."}, status=409)
        return Response(
            _admin_account_payload(user, grant, get_default_admin()), status=201
        )


class AdminAccessGrantDetailView(APIView):
    authentication_classes = [PartnerAdminTokenAuthentication]
    permission_classes = [IsDefaultAdmin]

    def _get_grant(self, grant_id):
        try:
            return AdminAccessGrant.objects.select_related(
                "user", "created_by", "revoked_by"
            ).get(grant_id=grant_id)
        except AdminAccessGrant.DoesNotExist:
            return None

    def patch(self, request, grant_id):
        grant = self._get_grant(grant_id)
        if grant is None:
            return Response({"detail": "Access grant not found."}, status=404)
        if grant.revoked_at is not None:
            return Response({"detail": "A revoked grant cannot be extended."}, status=400)
        serializer = AdminAccessGrantUpdateSerializer(grant, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        grant = serializer.save()
        return Response(AdminAccessGrantReadSerializer(grant).data)

    def delete(self, request, grant_id):
        grant = self._get_grant(grant_id)
        user = grant.user if grant else User.objects.filter(pk=grant_id).first()
        if user is None:
            return Response({"detail": "Access grant not found."}, status=404)
        if is_default_admin(user):
            return Response({"detail": "The default admin cannot be blocked."}, status=400)
        if grant is None:
            if not user.is_staff:
                return Response({"detail": "Access grant not found."}, status=404)
            now = timezone.now()
            grant = AdminAccessGrant.objects.create(
                user=user,
                expires_at=now,
                created_by=request.user,
                revoked_at=now,
                revoked_by=request.user,
            )
        elif grant.revoked_at is None:
            grant.revoked_at = timezone.now()
            grant.revoked_by = request.user
            grant.save(update_fields=["revoked_at", "revoked_by", "updated_at"])
        if user.is_staff or user.is_superuser:
            user.is_staff = False
            user.is_superuser = False
            user.save(update_fields=["is_staff", "is_superuser"])
        return Response(status=204)


class DefaultAdminCredentialsView(APIView):
    authentication_classes = [PartnerAdminTokenAuthentication]
    permission_classes = [IsDefaultAdmin]

    def patch(self, request):
        serializer = DefaultAdminCredentialsSerializer(
            data=request.data, context={"request": request}
        )
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        user = request.user
        if not user.check_password(data["current_password"]):
            return Response({"current_password": "Current password is incorrect."}, status=400)

        changed_fields = []
        if "new_email" in data:
            user.email = data["new_email"]
            changed_fields.append("email")
        if "new_password" in data:
            user.set_password(data["new_password"])
            changed_fields.append("password")
        user.save(update_fields=changed_fields)
        revoke_token(request.auth, RevokedAuthToken.TokenType.ADMIN, ADMIN_TOKEN_TTL_SECONDS)
        return Response({"email": user.email, "detail": "Credentials updated. Please log in again."})

 

class AdminInstructorListView(APIView):
    authentication_classes = [PartnerAdminTokenAuthentication]
    permission_classes = [IsAdminUser]

    ALLOWED_ORDERING = {"created_at", "credential_score", "reviewed_at", "status"}

    def get(self, request):
        qs = Instructor.objects.select_related("profile", "reviewed_by")

        status_filter = request.query_params.get("status")
        if status_filter:
            qs = qs.filter(status=status_filter)

        ordering = request.query_params.get("ordering", "-created_at")
        if ordering.lstrip("-") in self.ALLOWED_ORDERING:
            qs = qs.order_by(ordering)

        serializer = AdminInstructorListSerializer(qs, many=True)
        return Response({"count": qs.count(), "results": serializer.data})


class AdminInstructorDetailView(APIView):
    authentication_classes = [PartnerAdminTokenAuthentication]
    permission_classes = [IsAdminUser]

    def get(self, request, instructor_id):
        try:
            instructor = Instructor.objects.select_related(
                "profile", "reviewed_by"
            ).get(instructor_id=instructor_id)
        except Instructor.DoesNotExist:
            return Response({"error": "Not found."}, status=404)

        return Response(AdminInstructorDetailSerializer(instructor).data)


class AdminInstructorActionView(APIView):
    """
    POST /api/partner/admin/instructors/<id>/action/
    body: {"action": "approve" | "reject" | "suspend", "note": "..."}
    """
    authentication_classes = [PartnerAdminTokenAuthentication]
    permission_classes = [IsAdminUser]

    def post(self, request, instructor_id):
        action = request.data.get("action")
        note = (request.data.get("note") or "").strip()

        if action not in {"approve", "reject", "suspend"}:
            return Response(
                {"error": "action must be approve / reject / suspend."},
                status=400,
            )

        try:
            instructor = Instructor.objects.select_related("profile").get(
                instructor_id=instructor_id
            )
        except Instructor.DoesNotExist:
            return Response({"error": "Not found."}, status=404)

        new_status = {
            "approve": Instructor.Status.APPROVED,
            "reject": Instructor.Status.REJECTED,
            "suspend": Instructor.Status.SUSPENDED,
        }[action]

        instructor.status = new_status
        instructor.review_note = note
        instructor.reviewed_at = timezone.now()
        instructor.reviewed_by = request.user
        instructor.save(
            update_fields=[
                "status", "review_note", "reviewed_at",
                "reviewed_by", "updated_at",
            ]
        )

        return Response(AdminInstructorDetailSerializer(instructor).data)
