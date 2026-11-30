import uuid

from django.conf import settings
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models


class Opportunity(models.Model):
    class Kind(models.TextChoices):
        INTERNSHIP = "internship", "Internship"
        JOB = "job", "Job"

    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        ACTIVE = "active", "Active"
        CLOSED = "closed", "Closed"

    class Workplace(models.TextChoices):
        REMOTE = "remote", "Remote"
        HYBRID = "hybrid", "Hybrid"
        ONSITE = "onsite", "On-site"

    class Employment(models.TextChoices):
        FULL_TIME = "full_time", "Full time"
        PART_TIME = "part_time", "Part time"
        CONTRACT = "contract", "Contract"
        INTERNSHIP = "internship", "Internship"

    opportunity_id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    kind = models.CharField(max_length=16, choices=Kind.choices, db_index=True)
    title = models.CharField(max_length=180)
    company = models.CharField(max_length=180)
    company_website_url = models.URLField(max_length=1000, blank=True, default="")
    company_logo_url = models.URLField(max_length=1000, blank=True, default="")
    description = models.TextField()
    responsibilities = models.TextField(blank=True, default="")
    requirements = models.TextField()
    skills = models.JSONField(default=list, blank=True)
    career_interest = models.CharField(max_length=100, db_index=True)
    location = models.CharField(max_length=180)
    workplace_type = models.CharField(max_length=12, choices=Workplace.choices, default=Workplace.REMOTE)
    employment_type = models.CharField(max_length=16, choices=Employment.choices, default=Employment.FULL_TIME)
    experience_level = models.CharField(max_length=32, blank=True, default="Entry level")
    duration = models.CharField(max_length=80, blank=True, default="")
    compensation_min = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True, validators=[MinValueValidator(0)])
    compensation_max = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True, validators=[MinValueValidator(0)])
    currency = models.CharField(max_length=3, default="INR")
    compensation_period = models.CharField(max_length=16, default="monthly")
    openings = models.PositiveSmallIntegerField(default=1, validators=[MinValueValidator(1), MaxValueValidator(999)])
    application_deadline = models.DateField(null=True, blank=True, db_index=True)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.DRAFT, db_index=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="created_opportunities")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["status", "kind", "created_at"], name="opportunity_status_kind_idx")]

    def __str__(self):
        return f"{self.get_kind_display()}: {self.title} at {self.company}"


class OpportunityApplication(models.Model):
    class Status(models.TextChoices):
        APPLIED = "applied", "Applied"
        REVIEWING = "reviewing", "Reviewing"
        SHORTLISTED = "shortlisted", "Shortlisted"
        INTERVIEW = "interview", "Interview"
        REJECTED = "rejected", "Rejected"
        ACCEPTED = "accepted", "Accepted"

    application_id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    opportunity = models.ForeignKey(Opportunity, on_delete=models.CASCADE, related_name="applications")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="opportunity_applications")
    full_name = models.CharField(max_length=150)
    email = models.EmailField()
    phone = models.CharField(max_length=24)
    city = models.CharField(max_length=120, blank=True, default="")
    education = models.CharField(max_length=255)
    graduation_year = models.CharField(max_length=4, blank=True, default="")
    skills = models.JSONField(default=list, blank=True)
    linkedin_url = models.URLField(max_length=500, blank=True, default="")
    portfolio_url = models.URLField(max_length=500, blank=True, default="")
    experience_summary = models.TextField(blank=True, default="")
    cover_letter = models.TextField(blank=True, default="")
    resume_key = models.CharField(max_length=1024)
    resume_name = models.CharField(max_length=255)
    resume_type = models.CharField(max_length=120)
    resume_size = models.PositiveIntegerField()
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.APPLIED, db_index=True)
    admin_note = models.TextField(blank=True, default="")
    submitted_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-submitted_at"]
        constraints = [models.UniqueConstraint(fields=["opportunity", "user"], name="uniq_user_opportunity_application")]
        indexes = [models.Index(fields=["opportunity", "status", "submitted_at"], name="opp_app_status_date_idx")]

    def __str__(self):
        return f"{self.full_name} — {self.opportunity.title}"
