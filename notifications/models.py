from django.conf import settings
from django.db import models
from django.db.models import Q


class NotificationPreference(models.Model):
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
        related_name="notification_preference", null=True, blank=True,
    )
    instructor = models.OneToOneField(
        "instructors.Instructor", on_delete=models.CASCADE,
        related_name="notification_preference", null=True, blank=True,
    )
    in_app_enabled = models.BooleanField(default=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.CheckConstraint(
            condition=(Q(user__isnull=False, instructor__isnull=True) | Q(user__isnull=True, instructor__isnull=False)),
            name="notification_pref_one_recipient",
        )]


class Notification(models.Model):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
        related_name="notifications", null=True, blank=True,
    )
    instructor = models.ForeignKey(
        "instructors.Instructor", on_delete=models.CASCADE,
        related_name="notifications", null=True, blank=True,
    )
    title = models.CharField(max_length=180)
    message = models.TextField(max_length=1000)
    notification_type = models.CharField(max_length=50, db_index=True)
    icon = models.CharField(max_length=32, blank=True, default="bell")
    image_key = models.CharField(max_length=1024, blank=True, default="")
    redirect_url = models.CharField(max_length=500, blank=True, default="")
    dedupe_key = models.CharField(max_length=255, blank=True, default="")
    is_read = models.BooleanField(default=False, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    delivered_at = models.DateTimeField(null=True, blank=True, db_index=True)
    clicked_at = models.DateTimeField(null=True, blank=True, db_index=True)
    click_count = models.PositiveIntegerField(default=0)
    read_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        constraints = [
            models.CheckConstraint(
                condition=(Q(user__isnull=False, instructor__isnull=True) | Q(user__isnull=True, instructor__isnull=False)),
                name="notification_one_recipient",
            ),
            models.UniqueConstraint(fields=["user", "dedupe_key"], condition=Q(user__isnull=False) & ~Q(dedupe_key=""), name="uniq_user_notification_dedupe"),
            models.UniqueConstraint(fields=["instructor", "dedupe_key"], condition=Q(instructor__isnull=False) & ~Q(dedupe_key=""), name="uniq_instructor_notification_dedupe"),
        ]
        indexes = [models.Index(fields=["user", "is_read", "created_at"], name="notif_user_unread_idx"), models.Index(fields=["instructor", "is_read", "created_at"], name="notif_inst_unread_idx")]


class NotificationReport(models.Model):
    class Reason(models.TextChoices):
        SPAM = "spam", "Spam or irrelevant"
        MISLEADING = "misleading", "Misleading or inaccurate"
        INAPPROPRIATE = "inappropriate", "Inappropriate content"
        BROKEN_LINK = "broken_link", "Broken link or action"
        DUPLICATE = "duplicate", "Duplicate notification"
        OTHER = "other", "Other"

    class Status(models.TextChoices):
        OPEN = "open", "Open"
        REVIEWING = "reviewing", "Reviewing"
        RESOLVED = "resolved", "Resolved"
        DISMISSED = "dismissed", "Dismissed"

    notification = models.ForeignKey(
        Notification, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="reports",
    )
    notification_id_snapshot = models.PositiveBigIntegerField(db_index=True)
    notification_title_snapshot = models.CharField(max_length=180)
    notification_message_snapshot = models.TextField(max_length=1000)
    reporter_id_snapshot = models.CharField(max_length=64)
    reporter_email_snapshot = models.EmailField(blank=True, default="")
    reporter_type_snapshot = models.CharField(max_length=16)
    reason = models.CharField(max_length=32, choices=Reason.choices)
    feedback = models.TextField(max_length=2000)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.OPEN, db_index=True)
    admin_note = models.TextField(max_length=2000, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)
    reviewed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["notification_id_snapshot", "reporter_type_snapshot", "reporter_id_snapshot"],
                name="uniq_notif_reporter_once",
            ),
        ]


class IssueReport(models.Model):
    class Category(models.TextChoices):
        ACCOUNT = "account", "Account or profile"
        COURSE = "course", "Course or program"
        INTERNSHIP = "internship", "Internship"
        JOB = "job", "Job application"
        PAYMENT = "payment", "Payment"
        TECHNICAL = "technical", "Technical problem"
        SAFETY = "safety", "Safety or inappropriate content"
        OTHER = "other", "Other"

    class Status(models.TextChoices):
        OPEN = "open", "Open"
        REVIEWING = "reviewing", "Reviewing"
        RESOLVED = "resolved", "Resolved"
        CLOSED = "closed", "Closed"

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL,
        null=True, blank=True, related_name="issue_reports",
    )
    reporter_email_snapshot = models.EmailField(blank=True, default="")
    category = models.CharField(max_length=20, choices=Category.choices, db_index=True)
    subject = models.CharField(max_length=180)
    description = models.TextField(max_length=5000)
    page_url = models.CharField(max_length=500, blank=True, default="")
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.OPEN, db_index=True)
    admin_note = models.TextField(max_length=2000, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)
    reviewed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-id"]
