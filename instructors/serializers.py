# instructors/serializers.py
from rest_framework import serializers
from django.contrib.auth.password_validation import validate_password

from instructors.models import (
    Instructor,
    InstructorProfile,
    validate_instructor_email,
)

MAX_AVATAR_SIZE = 5 * 1024 * 1024
ALLOWED_AVATAR_TYPES = {"image/jpeg", "image/jpg", "image/png"}


# ─────────────────────────────────────────────────────────────
#  SIGNUP — camelCase multipart FormData, one-shot validation
# ─────────────────────────────────────────────────────────────
class InstructorSignupSerializer(serializers.Serializer):
    # ── identity ──
    fullName = serializers.CharField(max_length=100)
    email = serializers.EmailField(max_length=254)
    phone = serializers.CharField(max_length=15)
    password = serializers.CharField(write_only=True, min_length=8)
    confirmPassword = serializers.CharField(write_only=True)
    profilePhoto = serializers.ImageField(required=False, allow_null=True)

    # ── professional ──
    currentRole = serializers.CharField(max_length=150)
    company = serializers.CharField(max_length=200)
    yearsOfExperience = serializers.CharField()
    socialmediaUrl = serializers.CharField(required=False, allow_blank=True, default="")
    expertise = serializers.ListField(
        child=serializers.CharField(), required=False, default=list
    )
    skills = serializers.CharField(required=False, allow_blank=True, default="")
    bio = serializers.CharField(
        required=False, allow_blank=True, max_length=600, default=""
    )

    # ── offerings ──
    offeringType = serializers.ListField(
        child=serializers.CharField(), required=False, default=list
    )
    teachingStyle = serializers.CharField(required=False, allow_blank=True, default="")
    targetAudience = serializers.CharField()
    priceRange = serializers.CharField(required=False, allow_blank=True, default="")
    weeklyAvailability = serializers.CharField()
    preferredLanguages = serializers.ListField(
        child=serializers.CharField(), required=False, default=list
    )
    pastMentoringExp = serializers.CharField(required=False, allow_blank=True, default="")

    # ── consent ──
    agreeToTerms = serializers.BooleanField()
    agreeToBackground = serializers.BooleanField()

    # ── per-field ──
    def validate_email(self, value):
        return validate_instructor_email(value.strip().lower())

    def validate_password(self, value):
        validate_password(value)
        return value

    def validate_phone(self, value):
        digits = "".join(c for c in value if c.isdigit())
        if len(digits) != 10:
            raise serializers.ValidationError("Valid 10-digit phone number required.")
        return digits

    def validate_yearsOfExperience(self, value):
        try:
            years = int(str(value).replace("+", "").strip())
        except (ValueError, TypeError):
            raise serializers.ValidationError("Must be an integer or '15+'.")
        if not 0 <= years <= 80:
            raise serializers.ValidationError("Experience must be between 0 and 80 years.")
        return years

    def validate_profilePhoto(self, value):
        if value is None:
            return value
        if value.size > MAX_AVATAR_SIZE:
            raise serializers.ValidationError("Max file size is 5 MB.")
        if value.content_type not in ALLOWED_AVATAR_TYPES:
            raise serializers.ValidationError("Only JPG or PNG allowed.")
        return value

    # ── cross-field ──
    def validate(self, attrs):
        if attrs["password"] != attrs["confirmPassword"]:
            raise serializers.ValidationError(
                {"confirmPassword": "Passwords do not match."}
            )
        if not attrs.get("agreeToTerms"):
            raise serializers.ValidationError(
                {"agreeToTerms": "You must agree to continue."}
            )
        if not attrs.get("agreeToBackground"):
            raise serializers.ValidationError(
                {"agreeToBackground": "You must agree to continue."}
            )
        if not attrs.get("expertise"):
            raise serializers.ValidationError(
                {"expertise": "Select at least one area."}
            )
        if not attrs.get("offeringType"):
            raise serializers.ValidationError(
                {"offeringType": "Select at least one offering."}
            )
        return attrs


# ─────────────────────────────────────────────────────────────
#  SIGN-IN
# ─────────────────────────────────────────────────────────────
class InstructorSigninSerializer(serializers.Serializer):
    email = serializers.EmailField()
    password = serializers.CharField(write_only=True)


# ─────────────────────────────────────────────────────────────
#  OWN PROFILE (GET / PATCH)
# ─────────────────────────────────────────────────────────────
class InstructorProfileSerializer(serializers.ModelSerializer):
    avatar_url = serializers.SerializerMethodField()
    has_avatar = serializers.SerializerMethodField()
    remove_photo = serializers.BooleanField(write_only=True, required=False, default=False)

    # read-only mirrors from the Instructor row
    email = serializers.SerializerMethodField()
    phone = serializers.SerializerMethodField()
    status = serializers.SerializerMethodField()
    credential_score = serializers.SerializerMethodField()
    review_note = serializers.SerializerMethodField()
    reviewed_at = serializers.SerializerMethodField()
    submitted_at = serializers.DateTimeField(source="instructor.created_at", read_only=True)

    class Meta:
        model = InstructorProfile
        fields = [
            "full_name",
            "email", "phone",
            "current_role", "company", "years_of_experience",
            "social_profile", "expertise", "skills", "bio",
            "offering_type", "teaching_style", "target_audience",
            "weekly_availability", "price_range",
            "preferred_language", "past_mentoring_exp", "achievements",
            "agreed_to_terms", "agreed_to_background",
            "terms_accepted_at", "background_accepted_at",
            "profile_photo", "avatar_url", "has_avatar", "remove_photo",
            "status", "credential_score",
            "review_note", "reviewed_at", "submitted_at",
            "created_at", "updated_at",
        ]
        read_only_fields = [
            "email", "phone", "status", "credential_score",
            "review_note", "reviewed_at", "submitted_at",
            "agreed_to_terms", "agreed_to_background",
            "terms_accepted_at", "background_accepted_at",
            "created_at", "updated_at",
        ]
        extra_kwargs = {
            "profile_photo": {"write_only": True, "required": False},
        }

    # ── computed ──
    def get_avatar_url(self, obj):
        return obj.get_avatar_url()

    def get_has_avatar(self, obj):
        return obj.has_avatar()

    def get_email(self, obj):
        return obj.instructor.email

    def get_phone(self, obj):
        return obj.instructor.phone

    def get_status(self, obj):
        return obj.instructor.status

    def get_credential_score(self, obj):
        return obj.instructor.credential_score

    def get_review_note(self, obj):
        return obj.instructor.review_note

    def get_reviewed_at(self, obj):
        return obj.instructor.reviewed_at

    def validate_profile_photo(self, value):
        if value is None:
            return value
        if value.size > MAX_AVATAR_SIZE:
            raise serializers.ValidationError("Max file size is 5 MB.")
        if value.content_type not in ALLOWED_AVATAR_TYPES:
            raise serializers.ValidationError("Only JPG or PNG allowed.")
        return value

    # ── avatar replace / remove handled atomically ──
    def update(self, instance, validated_data):
        remove = validated_data.pop("remove_photo", False)
        new_file = validated_data.pop("profile_photo", None)

        if remove and new_file:
            raise serializers.ValidationError(
                {"remove_photo": "Cannot remove and replace at the same time."}
            )

        if remove:
            instance.delete_avatar()
        elif new_file is not None:
            instance.replace_avatar(new_file)

        for field, value in validated_data.items():
            setattr(instance, field, value)

        instance.save()
        return instance


# ─────────────────────────────────────────────────────────────
#  ADMIN LIST — compact, sortable by credential_score
# ─────────────────────────────────────────────────────────────
class AdminInstructorListSerializer(serializers.ModelSerializer):
    full_name = serializers.SerializerMethodField()
    avatar_url = serializers.SerializerMethodField()
    years_of_experience = serializers.SerializerMethodField()
    expertise = serializers.SerializerMethodField()

    class Meta:
        model = Instructor
        fields = [
            "instructor_id", "email", "phone", "status", "credential_score",
            "full_name", "avatar_url", "years_of_experience", "expertise",
            "created_at", "reviewed_at",
        ]

    def _profile(self, obj):
        return getattr(obj, "profile", None)

    def get_full_name(self, obj):
        p = self._profile(obj)
        return p.full_name if p else ""

    def get_avatar_url(self, obj):
        p = self._profile(obj)
        return p.get_avatar_url() if p else None

    def get_years_of_experience(self, obj):
        p = self._profile(obj)
        return p.years_of_experience if p else 0

    def get_expertise(self, obj):
        p = self._profile(obj)
        return p.expertise if p else []


# ─────────────────────────────────────────────────────────────
#  ADMIN DETAIL — full credential snapshot for the review page
# ─────────────────────────────────────────────────────────────
class AdminInstructorDetailSerializer(serializers.ModelSerializer):
    profile = serializers.SerializerMethodField()

    class Meta:
        model = Instructor
        fields = [
            "instructor_id", "email", "phone", "status", "credential_score",
            "review_note", "reviewed_at", "reviewed_by", "created_at",
            "profile",
        ]

    def get_profile(self, obj):
        p = getattr(obj, "profile", None)
        return p.review_snapshot() if p else None
