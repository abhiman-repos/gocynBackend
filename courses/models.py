import uuid

from django.conf import settings
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models

from instructors.models import Instructor


class Course(models.Model):
    class CertificateDelivery(models.TextChoices):
        AUTOMATIC = "automatic", "Automatic after completion"
        MANUAL = "manual", "Instructor sends manually"

    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        PROCESSING = "processing", "Processing videos"
        IN_REVIEW = "in_review", "Awaiting admin review"
        PUBLISHED = "published", "Published"
        REJECTED = "rejected", "Rejected"
        SUSPENDED = "suspended", "Suspended"

    course_id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    instructor = models.ForeignKey(Instructor, on_delete=models.CASCADE, related_name="courses")
    title = models.CharField(max_length=180)
    description = models.TextField()
    category = models.CharField(max_length=100)
    level = models.CharField(max_length=30)
    duration = models.CharField(max_length=80, blank=True, default="")
    thumbnail_key = models.CharField(max_length=1024, blank=True, default="")
    price = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    certificate_delivery = models.CharField(
        max_length=12, choices=CertificateDelivery.choices,
        default=CertificateDelivery.MANUAL,
    )
    learning_outcomes = models.JSONField(default=list, blank=True)
    prerequisites = models.TextField(blank=True, default="")
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.DRAFT, db_index=True)
    review_note = models.TextField(blank=True, default="")
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
        related_name="reviewed_courses",
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    archived_at = models.DateTimeField(null=True, blank=True, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-updated_at"]
        indexes = [models.Index(fields=["status", "updated_at"], name="course_status_updated_idx")]

    def __str__(self):
        return self.title


class CoursePromotionCampaign(models.Model):
    class Status(models.TextChoices):
        PENDING_PAYMENT = "pending_payment", "Payment pending"
        PENDING = "pending", "Pending review"
        ACTIVE = "active", "Active"
        PAUSED = "paused", "Paused"
        REJECTED = "rejected", "Rejected"

    campaign_id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    course = models.ForeignKey(Course, on_delete=models.CASCADE, related_name="promotion_campaigns")
    name = models.CharField(max_length=180)
    starts_at = models.DateTimeField()
    ends_at = models.DateTimeField()
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PENDING_PAYMENT, db_index=True)
    budget_paise = models.PositiveBigIntegerField(default=0)
    cpc_paise = models.PositiveIntegerField(default=0)
    spent_paise = models.PositiveBigIntegerField(default=0)
    refunded_paise = models.PositiveBigIntegerField(default=0)
    billing_address = models.JSONField(default=dict, blank=True)
    impressions = models.PositiveBigIntegerField(default=0)
    clicks = models.PositiveBigIntegerField(default=0)
    admin_note = models.CharField(max_length=500, blank=True, default="")
    reviewed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="reviewed_course_promotions")
    reviewed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["status", "starts_at", "ends_at"], name="promo_status_window_idx")]

    def __str__(self):
        return self.name


class CoursePromotionEvent(models.Model):
    class Kind(models.TextChoices):
        IMPRESSION = "impression", "Impression"
        CLICK = "click", "Click"

    event_id = models.UUIDField(primary_key=True)
    campaign = models.ForeignKey(CoursePromotionCampaign, on_delete=models.CASCADE, related_name="events")
    kind = models.CharField(max_length=12, choices=Kind.choices)
    cost_paise = models.PositiveIntegerField(default=0)
    visitor_hash = models.CharField(max_length=64, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [
            models.Index(fields=["campaign", "kind", "created_at"], name="promo_event_metric_idx"),
            models.Index(fields=["campaign", "kind", "visitor_hash", "created_at"], name="promo_visitor_dedupe_idx"),
        ]


class CoursePromotionPricing(models.Model):
    """Singleton admin-controlled CPC and minimum campaign budget, stored in paise."""

    settings_id = models.PositiveSmallIntegerField(primary_key=True, default=1, editable=False)
    cpc_paise = models.PositiveIntegerField(default=500)
    minimum_budget_paise = models.PositiveIntegerField(default=9900)
    updated_at = models.DateTimeField(auto_now=True)


class CoursePromotionPaymentOrder(models.Model):
    class Status(models.TextChoices):
        CREATED = "created", "Created"
        PAID = "paid", "Paid"
        FAILED = "failed", "Failed"

    payment_order_id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    campaign = models.ForeignKey(CoursePromotionCampaign, on_delete=models.PROTECT, related_name="payment_orders")
    razorpay_order_id = models.CharField(max_length=128, unique=True)
    razorpay_payment_id = models.CharField(max_length=128, blank=True, default="")
    budget_paise = models.PositiveBigIntegerField()
    discount_paise = models.PositiveBigIntegerField(default=0)
    amount_paise = models.PositiveBigIntegerField()
    coupon = models.ForeignKey("CourseCoupon", null=True, blank=True, on_delete=models.SET_NULL, related_name="promotion_orders")
    billing_address = models.JSONField(default=dict)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.CREATED, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]


class CoursePromotionInvoice(models.Model):
    invoice_id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    order = models.OneToOneField(CoursePromotionPaymentOrder, on_delete=models.PROTECT, related_name="invoice")
    invoice_number = models.CharField(max_length=40, unique=True)
    billing_address = models.JSONField(default=dict)
    budget_paise = models.PositiveBigIntegerField()
    discount_paise = models.PositiveBigIntegerField(default=0)
    paid_amount_paise = models.PositiveBigIntegerField()
    issued_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-issued_at"]


class CourseSection(models.Model):
    section_id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    course = models.ForeignKey(Course, on_delete=models.CASCADE, related_name="sections")
    title = models.CharField(max_length=180)
    position = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["position", "section_id"]


class CourseLesson(models.Model):
    lesson_id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    section = models.ForeignKey(CourseSection, on_delete=models.CASCADE, related_name="lessons")
    title = models.CharField(max_length=180)
    description = models.TextField(blank=True, default="")
    position = models.PositiveIntegerField(default=0)
    is_preview = models.BooleanField(default=False)

    class Meta:
        ordering = ["position", "lesson_id"]


class CourseVideo(models.Model):
    class ScanStatus(models.TextChoices):
        UPLOADING = "uploading", "Uploading"
        QUEUED = "queued", "Queued for moderation"
        SCANNING = "scanning", "Moderation in progress"
        CLEAN = "clean", "No flagged content detected"
        FLAGGED = "flagged", "Content flags detected"
        MANUAL_REVIEW = "manual_review", "Human review required"
        FAILED = "failed", "Moderation failed"

    video_id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    lesson = models.OneToOneField(CourseLesson, on_delete=models.CASCADE, related_name="video")
    original_name = models.CharField(max_length=255)
    object_key = models.CharField(max_length=1024, unique=True)
    thumbnail_key = models.CharField(max_length=1024, blank=True, default="")
    content_type = models.CharField(max_length=100)
    size_bytes = models.PositiveBigIntegerField()
    multipart_upload_id = models.CharField(max_length=512, blank=True, default="")
    moderation_job_id = models.CharField(max_length=128, blank=True, default="")
    scan_status = models.CharField(max_length=20, choices=ScanStatus.choices, default=ScanStatus.UPLOADING, db_index=True)
    scan_provider = models.CharField(max_length=80, blank=True, default="")
    scan_error = models.TextField(blank=True, default="")
    duration_seconds = models.PositiveIntegerField(null=True, blank=True)
    media_metadata = models.JSONField(default=dict, blank=True)
    risk_score = models.PositiveSmallIntegerField(null=True, blank=True, validators=[MinValueValidator(0), MaxValueValidator(100)])
    findings = models.JSONField(default=list, blank=True)
    moderation_model_version = models.CharField(max_length=100, blank=True, default="")
    scanned_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["created_at"]


class CourseEnrollment(models.Model):
    enrollment_id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="course_enrollments")
    course = models.ForeignKey(Course, on_delete=models.CASCADE, related_name="enrollments")
    payment_id = models.CharField(max_length=128, blank=True, default="")
    amount_paid = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [models.UniqueConstraint(fields=["user", "course"], name="unique_user_course_enrollment")]


class CourseReview(models.Model):
    review_id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    enrollment = models.OneToOneField(CourseEnrollment, on_delete=models.CASCADE, related_name="course_review")
    rating = models.PositiveSmallIntegerField(validators=[MinValueValidator(1), MaxValueValidator(5)])
    comment = models.TextField(max_length=3000, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]


class CourseCertificate(models.Model):
    certificate_id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    enrollment = models.OneToOneField(CourseEnrollment, on_delete=models.CASCADE, related_name="certificate")
    issued_at = models.DateTimeField(auto_now_add=True)


class CoursePaymentOrder(models.Model):
    class Status(models.TextChoices):
        CREATED = "created", "Created"
        PAID = "paid", "Paid"
        FAILED = "failed", "Failed"

    payment_order_id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="course_payment_orders")
    course = models.ForeignKey(Course, on_delete=models.CASCADE, related_name="payment_orders")
    order_id = models.CharField(max_length=128, unique=True)
    payment_id = models.CharField(max_length=128, blank=True, default="")
    amount_paise = models.PositiveIntegerField()
    list_amount_paise = models.PositiveIntegerField(default=0)
    discount_amount_paise = models.PositiveIntegerField(default=0)
    billing_address = models.JSONField(default=dict, blank=True)
    coupon = models.ForeignKey("CourseCoupon", null=True, blank=True, on_delete=models.SET_NULL, related_name="orders")
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.CREATED)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)


class CourseCoupon(models.Model):
    class DiscountType(models.TextChoices):
        PERCENT = "percent", "Percentage"
        FIXED = "fixed", "Fixed amount"

    coupon_id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    code = models.CharField(max_length=40, unique=True)
    discount_type = models.CharField(max_length=10, choices=DiscountType.choices)
    discount_value = models.DecimalField(max_digits=8, decimal_places=2)
    course = models.ForeignKey(Course, null=True, blank=True, on_delete=models.CASCADE, related_name="coupons")
    instructor = models.ForeignKey(Instructor, null=True, blank=True, on_delete=models.CASCADE, related_name="course_coupons")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="created_course_coupons")
    active = models.BooleanField(default=True, db_index=True)
    starts_at = models.DateTimeField(null=True, blank=True)
    expires_at = models.DateTimeField(null=True, blank=True)
    max_redemptions = models.PositiveIntegerField(null=True, blank=True)
    redemption_count = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]


class CourseInvoice(models.Model):
    invoice_id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    order = models.OneToOneField(CoursePaymentOrder, on_delete=models.PROTECT, related_name="invoice")
    invoice_number = models.CharField(max_length=32, unique=True)
    billing_address = models.JSONField(default=dict)
    list_amount_paise = models.PositiveIntegerField()
    discount_amount_paise = models.PositiveIntegerField(default=0)
    paid_amount_paise = models.PositiveIntegerField()
    issued_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-issued_at"]


class InstructorPayoutRequest(models.Model):
    """Auditable request to withdraw earned course revenue."""

    class Status(models.TextChoices):
        PENDING = "pending", "Pending review"
        PROCESSING = "processing", "Processing"
        PAID = "paid", "Paid"
        REJECTED = "rejected", "Rejected"

    class Method(models.TextChoices):
        UPI = "upi", "UPI"

    request_id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    instructor = models.ForeignKey(
        Instructor, on_delete=models.PROTECT, related_name="payout_requests"
    )
    amount_paise = models.PositiveBigIntegerField()
    method = models.CharField(max_length=8, choices=Method.choices)
    beneficiary_name = models.CharField(max_length=120)
    # Snapshot of the destination supplied for this request. Access is restricted
    # to the owning instructor and admins; never expose this field in public APIs.
    destination_details = models.JSONField(default=dict)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.PENDING, db_index=True)
    admin_note = models.TextField(blank=True, default="")
    payment_reference = models.CharField(max_length=160, blank=True, default="")
    processed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
        related_name="processed_instructor_payouts",
    )
    processed_at = models.DateTimeField(null=True, blank=True)
    deleted_at = models.DateTimeField(null=True, blank=True, db_index=True)
    deleted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
        related_name="deleted_instructor_payouts",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["instructor", "status", "created_at"], name="payout_inst_status_time_idx"),
            models.Index(fields=["status", "created_at"], name="payout_status_time_idx"),
        ]


class InstructorPayoutEvent(models.Model):
    """Append-only audit record for admin decisions and history removal."""

    event_id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    payout_request = models.ForeignKey(
        InstructorPayoutRequest, on_delete=models.PROTECT, related_name="events"
    )
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
        related_name="instructor_payout_events",
    )
    action = models.CharField(max_length=20)
    from_status = models.CharField(max_length=12, blank=True, default="")
    to_status = models.CharField(max_length=12, blank=True, default="")
    note = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]


class CourseLessonProgress(models.Model):
    progress_id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    enrollment = models.ForeignKey(CourseEnrollment, on_delete=models.CASCADE, related_name="lesson_progress")
    lesson = models.ForeignKey(CourseLesson, on_delete=models.CASCADE, related_name="learner_progress")
    completed_at = models.DateTimeField(null=True, blank=True, default=None)
    last_position_seconds = models.PositiveIntegerField(default=0)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["enrollment", "lesson"], name="unique_enrollment_lesson_progress")]


class CourseMaterial(models.Model):
    material_id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    course = models.ForeignKey(Course, on_delete=models.CASCADE, related_name="materials")
    title = models.CharField(max_length=180)
    original_name = models.CharField(max_length=255)
    object_key = models.CharField(max_length=1024, unique=True)
    content_type = models.CharField(max_length=150)
    size_bytes = models.PositiveBigIntegerField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at"]


class CourseReviewEvent(models.Model):
    event_id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    course = models.ForeignKey(Course, on_delete=models.CASCADE, related_name="review_events")
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
        related_name="course_review_events",
    )
    instructor_actor = models.ForeignKey(
        Instructor, null=True, blank=True, on_delete=models.SET_NULL,
        related_name="course_review_events",
    )
    from_status = models.CharField(max_length=20)
    to_status = models.CharField(max_length=20)
    note = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
