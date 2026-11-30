from django.db import models
from django.contrib.auth.models import AbstractBaseUser, PermissionsMixin, BaseUserManager
from django.conf import settings
from django.utils import timezone
import uuid


from django.contrib.auth.models import BaseUserManager


class UserManager(BaseUserManager):

    use_in_migrations = True

    def create_user(self, email, password=None, **extra_fields):

        if not email:
            raise ValueError("Email is required")

        email = self.normalize_email(email).strip().lower()

        user = self.model(
            email=email,
            **extra_fields
        )

        if password:
            user.set_password(password)
        else:
            user.set_unusable_password()

        user.save(using=self._db)

        return user

    def create_superuser(self, email, password=None, **extra_fields):

        if not password:
            raise ValueError("Superuser must have a password")

        extra_fields.setdefault("is_staff", True)
        extra_fields.setdefault("is_superuser", True)
        extra_fields.setdefault("is_active", True)

        if extra_fields.get("is_staff") is not True:
            raise ValueError("Superuser must have is_staff=True")

        if extra_fields.get("is_superuser") is not True:
            raise ValueError("Superuser must have is_superuser=True")

        return self.create_user(
            email=email,
            password=password,
            **extra_fields
        ) 
        
# Create your models here.
class User(AbstractBaseUser, PermissionsMixin):

    class AuthProvider(models.TextChoices):
        DEFAULT = "default", "Email/Password"
        GOOGLE = "google", "Google"

    user_id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False,
    )

    full_name = models.CharField(
        max_length=150,
        blank=True,
        default="",
    )

    email = models.EmailField(unique=True)

    email_verified = models.BooleanField(default=False)

    provider = models.CharField(
        max_length=25,
        choices=AuthProvider.choices,
        default=AuthProvider.DEFAULT,
    )

    profile_completed = models.DateTimeField(
        null=True,
        blank=True,
        default=None,
    )

    is_active = models.BooleanField(default=True)
    is_staff = models.BooleanField(default=False)

    date_joined = models.DateTimeField(default=timezone.now)

    objects = UserManager()

    USERNAME_FIELD = "email"
    REQUIRED_FIELDS = []

    class Meta:
        db_table = "users"

    def __str__(self):
        return self.email
    
class PrivacyConsent(models.Model):

    class ConsentStatus(models.TextChoices):
        ACCEPTED = "accepted", "Accepted"
        REJECTED = "rejected", "Rejected"
        WITHDRAWN = "withdrawn", "Withdrawn"

    consent_id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False
    )

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="privacy_consents"
    )

    status = models.CharField(
        max_length=20,
        choices=ConsentStatus.choices
    )

    policy_version = models.CharField(
        max_length=30
    )

    purpose = models.CharField(
        max_length=255
    )

    accepted_at = models.DateTimeField(
        null=True,
        blank=True
    )

    withdrawn_at = models.DateTimeField(
        null=True,
        blank=True
    )

    created_at = models.DateTimeField(
        auto_now_add=True
    )

    updated_at = models.DateTimeField(
        auto_now=True
    )

    class Meta:
        db_table = "privacy_consents"
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.user.email} - {self.status}"
      
class UserProfile(models.Model):
    
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="profile",
    )

    avatar_url = models.ImageField(
        upload_to="avatars/",
        blank=True,
        null=True,
    )

    gender = models.CharField(
        max_length=30,
        blank=True,
        default="",
    )
    
    contact_no = models.CharField(
        max_length=20,
        blank=True,
        default="",
    )

    college = models.CharField(
        max_length=255,
        blank=True,
        default="",
    )

    branch = models.CharField(
        max_length=150,
        blank=True,
        default="",
    )
    
    course = models.CharField(
        max_length=100,
        blank=True,
        default="",
    )

    graduation_year = models.CharField(
        max_length=4,
        blank=True,
        default="",
    )

    current_address = models.CharField(
        max_length=255,
        blank=True,
        default="",
    )

    state = models.CharField(
        max_length=100,
        blank=True,
        default="",
    )

    city = models.CharField(
        max_length=100,
        blank=True,
        default="",
    )

    education = models.CharField(
        max_length=255,
        blank=True,
        default="",
    )

    skills = models.JSONField(default=list, blank=True)

    career_interests = models.JSONField(default=list, blank=True)

    social_media = models.URLField(
        blank=True,
        default="",
        max_length=500,
    )

    created_at = models.DateTimeField(auto_now_add=True)

    updated_at = models.DateTimeField(auto_now=True)
    


    def __str__(self):
        return f"Profile for user {self.user_id}"

    
class GoogleIdentity(models.Model):
    
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="google_identity",
        
    )
    subject = models.CharField(max_length=255, unique=True)
    email = models.EmailField()
    created_at = models.DateTimeField(auto_now_add=True)
    
    def __str__(self):
        return f"Google identity for user {self.user_id}"


class RevokedAuthToken(models.Model):
    """Persistent revocations for signed instructor and admin bearer tokens."""

    class TokenType(models.TextChoices):
        INSTRUCTOR = "instructor", "Instructor"
        ADMIN = "admin", "Admin"

    token_hash = models.CharField(max_length=64, unique=True)
    token_type = models.CharField(max_length=20, choices=TokenType.choices)
    expires_at = models.DateTimeField(db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [models.Index(fields=["token_type", "expires_at"])]

    def __str__(self):
        return f"Revoked {self.token_type} token expiring {self.expires_at}"
    
