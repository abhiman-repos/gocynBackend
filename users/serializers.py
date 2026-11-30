from rest_framework import serializers
from django.contrib.auth import get_user_model , authenticate
from django.contrib.auth.password_validation import validate_password
from django.db import transaction
from rest_framework import serializers
from django.utils import timezone
from .models import UserProfile, PrivacyConsent
from .models import UserProfile
from urllib.parse import urlparse, urlunparse
import json

User = get_user_model()

class JSONListField(serializers.ListField):
    def to_internal_value(self, data):
        if isinstance(data, str):
            try:
                data = json.loads(data)
            except (TypeError, ValueError):
                raise serializers.ValidationError(
                    "Invalid JSON List"
                )
                
        return super().to_internal_value(data)

class RegisterSerializer(serializers.ModelSerializer):
    
    password = serializers.CharField(
        write_only=True,
        trim_whitespace=False,
        min_length=8,
    )
    
    full_name = serializers.CharField(
        max_length=150,
        required=False,
        allow_blank=False,
        )
    
    privacy_consent = serializers.BooleanField(
        required=True,
        write_only=True
    )
    
    class Meta:
        model = User
        fields = [
            "user_id",
            "full_name",
            "email",
            "password",
            "privacy_consent",
        ]
        
        read_only_fields = ["user_id"]
        
        
    def validate_email(self, value):
        value = User.objects.normalize_email(value.strip()).lower()
        if User.objects.filter(email__iexact=value).exists():
            raise serializers.ValidationError(
                "An account with this email already exists."
                
            )
        return value
    
    def validate_password(self, value):
        validate_password(value)
        return value
    
    def validate_privacy_consent(self, value):
        if value is not True:
            raise serializers.ValidationError(
                "Consent is required for this processing purpose."
            )
        return value
    
    @transaction.atomic
    def create(self, validated_data):
        password = validated_data.pop("password")
        privacy_consent = validated_data.pop("privacy_consent")
        
        user = User.objects.create_user(
            password=password,
            provider=User.AuthProvider.DEFAULT,
            **validated_data,
        )
        
        UserProfile.objects.get_or_create(user=user)
        
        PrivacyConsent.objects.create(
            user=user,
            status=(
                PrivacyConsent.ConsentStatus.ACCEPTED
                if privacy_consent
                else PrivacyConsent.ConsentStatus.REJECTED
            ),
            policy_version="1.0",
            purpose="Student account registration",
            accepted_at=timezone.now() if privacy_consent else None
        )
            
        return user
    
class LoginSerializer(serializers.Serializer):
    
    email = serializers.EmailField()
    
    password = serializers.CharField(
        write_only=True,
        trim_whitespace=False,
    )
    
    def validate(self, attrs):
        email = attrs["email"].strip().lower()
        password = attrs["password"]
        
        user = authenticate(
            request=self.context.get("request"),
            email=email,
            password=password,
        )
        
        if user is None or not user.is_active:
            raise serializers.ValidationError(
                {"detail": "Invalid email or password."}
            )
        
        attrs["user"] = user
        return attrs

class UserProfileSerializer(serializers.ModelSerializer):
    avatar_url = serializers.SerializerMethodField()
    
    class Meta:
        model = UserProfile
        fields = [
            "avatar_url",
            "contact_no",
            "gender",
            "college",
            "course",
            "branch",
            "graduation_year",
            "current_address",
            "state",
            "city",
            "education",
            "skills",
            "career_interests",
            "social_media",
            "created_at",
            "updated_at",
        ]

        read_only_fields = [
            "created_at",
            "updated_at",
        ]
        
    def get_avatar_url(self, obj):
        if not obj.avatar_url:
            return None
        
        url = obj.avatar_url.url
        parsed = urlparse(url)
        
        if parsed.hostname == "gocyn-floci":
            parsed = parsed._replace(
                netloc="localhost:4566"
            )
            url = urlunparse(parsed)
        
        return url
        
        
class ProfileCompletionSerializer(UserProfileSerializer):

    REQUIRED_FIELDS = [
        "gender",
        "contact_no",
        "college",
        "course",
        "state",
        "city",
        "skills",
    ]
        
    def validate(self, attrs):
        
        errors = {}
        
        for field in self.REQUIRED_FIELDS:
            value = attrs.get(field, getattr(self.instance, field, None))
                
            if (
                    value is None
                    or value == ""
                    or (isinstance(value, str) and not value.strip())
                    or (isinstance(value, list) and not value)
            ):
                errors[field] = "This field is required"
                
        if errors:
            raise serializers.ValidationError(errors)
            
        return attrs
        
class MeSerializer(serializers.ModelSerializer):
    
    
    class Meta:
        model = User
        
        fields = [
            "user_id",
            "full_name",
            "email",
            "provider",
            "email_verified",
            "profile_completed",
            "profile",
        ]
        
        read_only_fields = fields
        
class ProfileUpdateSerializer(serializers.Serializer):

    # User fields
    full_name = serializers.CharField(
        max_length=150,
        required=False,
        allow_blank=True,
    )
    
    avatar_url = serializers.ImageField(
        required=False,
        allow_null=True,
    )

    # Profile fields
    contact_no = serializers.CharField(
        max_length=20,
        required=False,
        allow_blank=True,
    )

    gender = serializers.CharField(
        max_length=30,
        required=False,
        allow_blank=True,
    )

    college = serializers.CharField(
        max_length=255,
        required=False,
        allow_blank=True,
    )

    course = serializers.CharField(
        max_length=100,
        required=False,
        allow_blank=True,
    )

    branch = serializers.CharField(
        max_length=150,
        required=False,
        allow_blank=True,
    )

    graduation_year = serializers.CharField(
        max_length=4,
        required=False,
        allow_blank=True,
    )

    current_address = serializers.CharField(
        max_length=255,
        required=False,
        allow_blank=True,
    )

    state = serializers.CharField(
        max_length=100,
        required=False,
        allow_blank=True,
    )

    city = serializers.CharField(
        max_length=100,
        required=False,
        allow_blank=True,
    )

    education = serializers.CharField(
        max_length=255,
        required=False,
        allow_blank=True,
    )

    skills = JSONListField(
        child=serializers.CharField(max_length=100),
        max_length=100,
        required=False,
    )

    career_interests = JSONListField(
        child=serializers.CharField(
            max_length=100,
        ),
        max_length=30,
        required=False,
    )

    social_media = serializers.URLField(
        required=False,
        allow_blank=True,
        max_length=500,
    )
    
    REQUIRED_PROFILE_FIELDS = [
        "full_name",
        "contact_no",
        "college",
        "course",
        "branch",
        "graduation_year",
        "city",
        "state",
    ]
    
    @transaction.atomic
    def update(self, user, validated_data):
        
        if not isinstance(user, User):
            raise TypeError("ProfileUpdateSerializer requires a User instance")

        # Update User model
        if "full_name" in validated_data:
            user.full_name = validated_data.pop("full_name")
            user.save(update_fields=["full_name"])
            # Update UserProfile model
        profile, _ = UserProfile.objects.get_or_create(
            user=user
        )

        profile_fields = {
            "avatar_url",
            "contact_no",
            "gender",
            "college",
            "course",
            "branch",
            "graduation_year",
            "current_address",
            "state",
            "city",
            "education",
            "skills",
            "career_interests",
            "social_media",
        }
        
        updated_fields = []
        
        for field in profile_fields:
            if field in validated_data:
                setattr(profile, field, validated_data[field])
                updated_fields.append(field)
        
        if updated_fields:
            profile.save(update_fields=updated_fields + ["updated_at"])

        return user
    
        
class ForgotPasswordSerializer(serializers.Serializer):
    email = serializers.EmailField()
    
class ResetPasswordSerializer(serializers.Serializer):
    
    uid = serializers.CharField()
    token = serializers.CharField()
    new_password = serializers.CharField(
        write_only=True,
        trim_whitespace=True,
        min_length=8,
    )
    
    def validate_new_password(self, value):
        validate_password(value)
        return value
