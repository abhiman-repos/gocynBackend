from rest_framework import serializers
from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError as DjangoValidationError
from django.utils import timezone
from superadmin.models import AdminAccessGrant

User = get_user_model()

class AdminLoginSerializer(serializers.Serializer):
    email = serializers.EmailField()
    password = serializers.CharField(write_only=True)


class AdminVerifyOTPSerializer(serializers.Serializer):
    challenge_id = serializers.UUIDField(required=False)
    email = serializers.EmailField(required=False)
    otp = serializers.RegexField(r"^\d{6}$", error_messages={
        "invalid": "OTP must be 6 digits.",
    })

    def validate(self, attrs):
        if bool(attrs.get("challenge_id")) == bool(attrs.get("email")):
            raise serializers.ValidationError(
                "Provide either challenge_id or email."
            )
        return attrs


class AdminResendOTPSerializer(serializers.Serializer):
    challenge_id = serializers.UUIDField()


class AdminAccessGrantCreateSerializer(serializers.Serializer):
    email = serializers.EmailField()
    password = serializers.CharField(write_only=True, trim_whitespace=False)
    full_name = serializers.CharField(max_length=150, required=False, allow_blank=True, default="")
    expires_at = serializers.DateTimeField()

    def validate_email(self, value):
        return value.strip().lower()

    def validate_expires_at(self, value):
        if value <= timezone.now():
            raise serializers.ValidationError("Expiry must be in the future.")
        return value

    def validate(self, attrs):
        try:
            validate_password(attrs["password"])
        except DjangoValidationError as exc:
            raise serializers.ValidationError({"password": exc.messages}) from exc
        return attrs


class AdminAccessGrantUpdateSerializer(serializers.ModelSerializer):
    class Meta:
        model = AdminAccessGrant
        fields = ["expires_at"]

    def validate_expires_at(self, value):
        if value <= timezone.now():
            raise serializers.ValidationError("Expiry must be in the future.")
        return value


class AdminAccessGrantReadSerializer(serializers.ModelSerializer):
    email = serializers.EmailField(source="user.email", read_only=True)
    full_name = serializers.CharField(source="user.full_name", read_only=True)
    created_by_email = serializers.EmailField(source="created_by.email", read_only=True)
    revoked_by_email = serializers.EmailField(
        source="revoked_by.email", read_only=True, allow_null=True
    )
    is_active = serializers.BooleanField(read_only=True)

    class Meta:
        model = AdminAccessGrant
        fields = [
            "grant_id", "email", "full_name", "expires_at", "is_active",
            "revoked_at", "created_at", "updated_at", "created_by_email",
            "revoked_by_email",
        ]


class DefaultAdminCredentialsSerializer(serializers.Serializer):
    current_password = serializers.CharField(write_only=True, trim_whitespace=False)
    new_email = serializers.EmailField(required=False)
    new_password = serializers.CharField(
        write_only=True, required=False, trim_whitespace=False, min_length=8
    )

    def validate_new_email(self, value):
        value = value.strip().lower()
        user = self.context["request"].user
        if User.objects.filter(email__iexact=value).exclude(pk=user.pk).exists():
            raise serializers.ValidationError("An account with this email already exists.")
        return value

    def validate(self, attrs):
        if "new_email" not in attrs and "new_password" not in attrs:
            raise serializers.ValidationError("Provide a new_email or new_password.")
        if "new_password" in attrs:
            try:
                validate_password(attrs["new_password"], user=self.context["request"].user)
            except DjangoValidationError as exc:
                raise serializers.ValidationError({"new_password": exc.messages}) from exc
        return attrs
