# instructors/models.py  (append)
import uuid
from django.conf import settings
from django.db import models
from django.utils import timezone


class AdminOTPChallenge(models.Model):
    """
    One row per login attempt. OTP is hashed — DB dump can't leak it.
    Consumed challenges are kept for audit; a purge command trims >7d rows.
    """
    challenge_id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="otp_challenges",
        db_index=True,
    )

    otp_hash = models.CharField(max_length=128)     # make_password(otp)

    expires_at = models.DateTimeField(db_index=True)
    consumed = models.BooleanField(default=False)
    attempts = models.PositiveSmallIntegerField(default=0)
    max_attempts = models.PositiveSmallIntegerField(default=5)

    # audit
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    user_agent = models.CharField(max_length=300, blank=True, default="")

    # delivery status
    email_sent = models.BooleanField(default=False)
    email_error = models.TextField(blank=True, default="")

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["user", "consumed", "expires_at"]),
        ]

    def __str__(self):
        return f"OTP[{self.user_id}] consumed={self.consumed} exp={self.expires_at}"


class AdminAccessGrant(models.Model):
    """Time-limited dashboard access granted by the default admin."""

    grant_id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="admin_access_grant",
    )
    expires_at = models.DateTimeField(db_index=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="created_admin_access_grants",
    )
    revoked_at = models.DateTimeField(null=True, blank=True)
    revoked_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="revoked_admin_access_grants",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["expires_at", "user__email"]
        indexes = [models.Index(fields=["revoked_at", "expires_at"])]

    @property
    def is_active(self):
        return self.revoked_at is None and self.expires_at > timezone.now()

    def __str__(self):
        return f"Admin access for {self.user.email} until {self.expires_at}"


class AdCampaign(models.Model):
    """Landing-page promotion managed by an authenticated administrator."""

    class Placement(models.TextChoices):
        HERO = "hero", "Homepage hero"
        MODAL = "modal", "Popup ad"

    ad_id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    image_key = models.CharField(max_length=1024)
    placement = models.CharField(max_length=12, choices=Placement.choices, default=Placement.MODAL, db_index=True)
    height = models.CharField(max_length=32, blank=True, default="")
    width = models.CharField(max_length=32, blank=True, default="")
    button_text = models.CharField(max_length=120, blank=True, default="")
    button_link = models.CharField(max_length=2048, blank=True, default="")
    button_color = models.CharField(max_length=32, default="#ffffff")
    button_bg = models.CharField(max_length=32, default="#0f172a")
    button_size = models.CharField(max_length=12, default="medium", choices=[
        ("small", "Small"), ("medium", "Medium"), ("large", "Large"),
    ])
    button_border_radius = models.CharField(max_length=16, default="8px")
    auto_close_seconds = models.PositiveSmallIntegerField(default=0)
    active = models.BooleanField(default=True, db_index=True)
    order = models.PositiveIntegerField(default=0, db_index=True)
    views = models.PositiveBigIntegerField(default=0)
    clicks = models.PositiveBigIntegerField(default=0)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="created_ad_campaigns")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["order", "-created_at"]

    def __str__(self):
        return f"Ad campaign {self.ad_id}"
