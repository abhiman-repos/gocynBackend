from django.db import models
from django.contrib.auth.hashers import make_password, check_password
from django.conf import settings
from django.contrib.auth import get_user_model
from rest_framework.exceptions import ValidationError
import uuid
from instructors.storages import InstructorAvatarStorage, instructor_avatar_path
from urllib.parse import urlparse, urlunparse

instructor_avatar_storage = InstructorAvatarStorage()

User = get_user_model()


def validate_instructor_email(email):
    email = email.strip().lower()

    if User.objects.filter(email=email).exists():
        raise ValidationError({"email": "This email is already registered as a user."})

    if Instructor.objects.filter(email=email).exists():
        raise ValidationError({"email": "An instructor account with this email already exists."})
    return email


class Instructor(models.Model):
    """
    Auth + approval entity.
    Holds ONLY identity/auth/status — every other credential lives on InstructorProfile
    so admin review can be read from one row-set.
    """

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        APPROVED = "approved", "Approved"
        SUSPENDED = "suspended", "Suspended"
        REJECTED = "rejected", "Rejected"

    instructor_id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    # ── Identity ──────────────────────────────────────────
    email = models.EmailField(unique=True, max_length=254)
    phone = models.CharField(max_length=15, blank=True, default="", db_index=True)
    password = models.CharField(max_length=128)

    # ── Approval workflow ─────────────────────────────────
    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.PENDING, db_index=True
    )
    credential_score = models.PositiveSmallIntegerField(
        default=0,
        help_text="0–100 auto-computed score used as an admin review aid.",
    )
    review_note = models.TextField(blank=True, default="")
    reviewed_at = models.DateTimeField(null=True, blank=True)
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="reviewed_instructors",
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [
            models.Index(fields=["email", "status"], name="inst_status_created_idx"),
            models.Index(fields=["status", "created_at"], name="inst_status_time_idx"),
        ]

    # ── Auth helpers ──────────────────────────────────────
    def set_password(self, raw_password):
        self.password = make_password(raw_password)

    def check_password(self, raw_password):
        return check_password(raw_password, self.password)

    # ── Admin review helper ───────────────────────────────
    def review_summary(self) -> dict:
        """
        One-stop dict for admin approval UI.
        Combines auth-level + profile-level credentials.
        """
        profile = getattr(self, "profile", None)
        return {
            "instructor_id": str(self.instructor_id),
            "email": self.email,
            "phone": self.phone,
            "status": self.status,
            "credential_score": self.credential_score,
            "review_note": self.review_note,
            "reviewed_at": self.reviewed_at,
            "reviewed_by": getattr(self.reviewed_by, "email", None),
            "created_at": self.created_at,
            "profile": profile.review_snapshot() if profile else None,
        }

    def compute_credential_score(self) -> int:
        """
        Server-side mirror of the frontend analyzeCredentials().
        Stored on the Instructor row so admin lists can sort by it.
        """
        if not hasattr(self, "profile"):
            return 0
        return self.profile.compute_credential_score()

    def save(self, *args, **kwargs):
        # auto-compute score before first save so admin sees it immediately
        if self._state.adding and hasattr(self, "profile"):
            self.credential_score = self.profile.compute_credential_score()
        super().save(*args, **kwargs)

    def __str__(self):
        return f"Instructor: {self.email} ({self.status})"


class InstructorProfile(models.Model):
    """
    Everything the mentor submitted on the signup form.
    Mirrors the frontend form 1:1 so admin can review without joins to other tables.
    """

    instructor = models.OneToOneField(
        Instructor,
        on_delete=models.CASCADE,
        related_name="profile",
        db_index=True,
        primary_key=True,
    )

    # ── Step 01: Identity ─────────────────────────────────
    full_name = models.CharField(max_length=100)
    profile_photo = models.ImageField(
        upload_to=instructor_avatar_path,
        storage=instructor_avatar_storage,
        blank=True,
        null=True,
    )
    # phone is stored on Instructor (identity) — see Instructor.phone

    # ── Step 02: Professional ─────────────────────────────
    current_role = models.CharField(max_length=150, blank=True, default="")
    company = models.CharField(max_length=200, blank=True, default="")
    years_of_experience = models.PositiveSmallIntegerField(
        default=0,
        help_text="Stored as integer. 15+ is stored as 15.",
    )
    social_profile = models.URLField(blank=True, default="")
    expertise = models.JSONField(default=list, blank=True)
    skills = models.TextField(blank=True, default="")
    bio = models.TextField(blank=True, default="")

    # ── Step 03: Offerings ────────────────────────────────
    offering_type = models.JSONField(default=list, blank=True)
    teaching_style = models.TextField(blank=True, default="")
    target_audience = models.CharField(max_length=255, blank=True, default="")
    weekly_availability = models.CharField(max_length=255, blank=True, default="")
    price_range = models.CharField(
        max_length=50,
        blank=True,
        default="",
        help_text="e.g. '1000-2500', 'free', 'custom'",
    )
    
    preferred_language = models.JSONField(default=list, blank=True)
    past_mentoring_exp = models.TextField(blank=True, default="")
    achievements = models.TextField(blank=True, default="")

    # ── Verification / consent ────────────────────────────

    # Booleans capture ACTUAL consent from the form (frontend sends true/false)
    agreed_to_terms = models.BooleanField(default=False)
    agreed_to_background = models.BooleanField(default=False)

    # Datetimes capture WHEN the consents were captured
    terms_accepted_at = models.DateTimeField(null=True, blank=True)
    background_accepted_at = models.DateTimeField(null=True, blank=True)

    # ── Metadata ──────────────────────────────────────────
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    # ── Admin helper ──────────────────────────────────────
    def review_snapshot(self) -> dict:
        """
        Flat dict for admin review UI / serializer.
        Contains every credential the mentor submitted.
        """
        return {
            # Identity
            "full_name": self.full_name,
            "profile_photo": self.profile_photo,
            "email": self.instructor.email,
            "phone": self.instructor.phone,
            # Professional
            "current_role": self.current_role,
            "company": self.company,
            "years_of_experience": self.years_of_experience,
            "social_profile": self.social_profile,
            "expertise": self.expertise,
            "skills": self.skills,
            "bio": self.bio,
            # Offerings
            "offering_type": self.offering_type,
            "teaching_style": self.teaching_style,
            "target_audience": self.target_audience,
            "weekly_availability": self.weekly_availability,
            "price_range": self.price_range,
            "preferred_language": self.preferred_language,
            "past_mentoring_exp": self.past_mentoring_exp,
            "achievements": self.achievements,
            # Consent
            "agreed_to_terms": self.agreed_to_terms,
            "agreed_to_background": self.agreed_to_background,
            "terms_accepted_at": self.terms_accepted_at,
            "background_accepted_at": self.background_accepted_at,
            # Metadata
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }

    def compute_credential_score(self) -> int:
        """
        Server-side mirror of the frontend `analyzeCredentials()`.
        Max = 100. Thresholds: >=70 strong, 45–69 moderate, <45 weak.
        """
        score = 0

        # 1. Profile photo — 5
        if self.profile_photo:
            score += 5

        # 2. Experience — 25
        yrs = self.years_of_experience or 0
        if yrs >= 15:
            score += 25
        elif yrs >= 5:
            score += 25
        elif yrs >= 3:
            score += 18
        elif yrs >= 1:
            score += 10

        # 3. Role + company — 10
        if self.current_role.strip() and self.company.strip():
            score += 10
        elif self.current_role.strip() or self.company.strip():
            score += 5

        # 4. Expertise breadth — 15
        n_exp = len(self.expertise or [])
        score += {0: 0, 1: 7, 2: 12}.get(n_exp, 15)

        # 5. Skills — 5
        n_skills = len([s for s in self.skills.split(",") if s.strip()])
        if n_skills >= 3:
            score += 5
        elif n_skills > 0:
            score += 3

        # 6. Bio depth — 10
        bio_len = len(self.bio.strip())
        if bio_len >= 200:
            score += 10
        elif bio_len >= 80:
            score += 6
        elif bio_len > 0:
            score += 3

        # 7. Social / portfolio — 10
        if self.social_profile.strip():
            score += 10

        # 8. Past mentoring — 10
        past_len = len(self.past_mentoring_exp.strip())
        if past_len >= 80:
            score += 10
        elif past_len > 0:
            score += 5

        # 9. Offering variety — 5
        n_offer = len(self.offering_type or [])
        if n_offer >= 2:
            score += 5
        elif n_offer == 1:
            score += 3

        # 10. Language coverage — 5
        n_lang = len(self.preferred_language or [])
        if n_lang >= 2:
            score += 5
        elif n_lang == 1:
            score += 3

        return min(score, 100)

    def __str__(self):
        return f"Profile: {self.instructor.email}"
    
    def get_avatar_url(self) -> str | None:
        """
        Mirrors User.get_avatar_url().
        LocalStack returns host 'gocyn-floci' (docker DNS) — the browser
        can only reach 'localhost:4566', so rewrite the netloc.
        Query-string (signature) is preserved by urlunparse.
        """
        if not self.profile_photo:
            return None

        url = self.profile_photo.url                     # presigned URL
        parsed = urlparse(url)

        if parsed.hostname == "gocyn-floci":
            parsed = parsed._replace(netloc="localhost:4566")
            url = urlunparse(parsed)

        return url

    # ── Replace ───────────────────────────────────────────────
    def replace_avatar(self, file_obj):
        """
        Order matters: upload new first, delete old only after success.
        If the upload fails, the existing avatar survives intact.
        """
        old_name    = self.profile_photo.name if self.profile_photo else None
        old_storage = self.profile_photo.storage if self.profile_photo else None

        self.profile_photo = file_obj
        self.save(update_fields=["profile_photo", "updated_at"])

        if old_name and old_storage:
            try:
                old_storage.delete(old_name)
            except Exception:
                pass  # orphan in S3 is better than a broken request

    # ── Delete ────────────────────────────────────────────────
    def delete_avatar(self):
        if self.profile_photo:
            try:
                self.profile_photo.delete(save=False)   # removes S3 object
            except Exception:
                pass
        self.profile_photo = None
        self.save(update_fields=["profile_photo", "updated_at"])

    def has_avatar(self) -> bool:
        return bool(self.profile_photo)

    # ── review_snapshot: emit presigned URL ───────────────────
    def review_snapshot(self) -> dict:
        return {
            "full_name": self.full_name,
            "profile_photo": self.get_avatar_url(),      # fresh presigned URL
            "has_avatar": self.has_avatar(),
            "current_role": self.current_role,
            "company": self.company,
            "years_of_experience": self.years_of_experience,
            "social_profile": self.social_profile,
            "expertise": self.expertise,
            "skills": self.skills,
            "bio": self.bio,
            "offering_type": self.offering_type,
            "teaching_style": self.teaching_style,
            "target_audience": self.target_audience,
            "weekly_availability": self.weekly_availability,
            "price_range": self.price_range,
            "preferred_language": self.preferred_language,
            "past_mentoring_exp": self.past_mentoring_exp,
            "achievements": self.achievements,
            "agreed_to_terms": self.agreed_to_terms,
            "agreed_to_background": self.agreed_to_background,
            "terms_accepted_at": self.terms_accepted_at,
            "background_accepted_at": self.background_accepted_at,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }
