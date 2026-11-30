import uuid

from django.conf import settings
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    initial = True
    dependencies = [migrations.swappable_dependency(settings.AUTH_USER_MODEL)]
    operations = [
        migrations.CreateModel(
            name="Opportunity",
            fields=[
                ("opportunity_id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ("kind", models.CharField(choices=[("internship", "Internship"), ("job", "Job")], db_index=True, max_length=16)),
                ("title", models.CharField(max_length=180)),
                ("company", models.CharField(max_length=180)),
                ("company_logo_url", models.URLField(blank=True, default="", max_length=1000)),
                ("description", models.TextField()),
                ("responsibilities", models.TextField(blank=True, default="")),
                ("requirements", models.TextField()),
                ("skills", models.JSONField(blank=True, default=list)),
                ("career_interest", models.CharField(db_index=True, max_length=100)),
                ("location", models.CharField(max_length=180)),
                ("workplace_type", models.CharField(choices=[("remote", "Remote"), ("hybrid", "Hybrid"), ("onsite", "On-site")], default="remote", max_length=12)),
                ("employment_type", models.CharField(choices=[("full_time", "Full time"), ("part_time", "Part time"), ("contract", "Contract"), ("internship", "Internship")], default="full_time", max_length=16)),
                ("experience_level", models.CharField(blank=True, default="Entry level", max_length=32)),
                ("duration", models.CharField(blank=True, default="", max_length=80)),
                ("compensation_min", models.DecimalField(blank=True, decimal_places=2, max_digits=12, null=True, validators=[MinValueValidator(0)])),
                ("compensation_max", models.DecimalField(blank=True, decimal_places=2, max_digits=12, null=True, validators=[MinValueValidator(0)])),
                ("currency", models.CharField(default="INR", max_length=3)),
                ("compensation_period", models.CharField(default="monthly", max_length=16)),
                ("openings", models.PositiveSmallIntegerField(default=1, validators=[MinValueValidator(1), MaxValueValidator(999)])),
                ("application_deadline", models.DateField(blank=True, db_index=True, null=True)),
                ("status", models.CharField(choices=[("draft", "Draft"), ("active", "Active"), ("closed", "Closed")], db_index=True, default="draft", max_length=12)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("created_by", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="created_opportunities", to=settings.AUTH_USER_MODEL)),
            ],
            options={"ordering": ["-created_at"]},
        ),
        migrations.CreateModel(
            name="OpportunityApplication",
            fields=[
                ("application_id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ("full_name", models.CharField(max_length=150)),
                ("email", models.EmailField(max_length=254)),
                ("phone", models.CharField(max_length=24)),
                ("city", models.CharField(blank=True, default="", max_length=120)),
                ("education", models.CharField(max_length=255)),
                ("graduation_year", models.CharField(blank=True, default="", max_length=4)),
                ("skills", models.JSONField(blank=True, default=list)),
                ("linkedin_url", models.URLField(blank=True, default="", max_length=500)),
                ("portfolio_url", models.URLField(blank=True, default="", max_length=500)),
                ("experience_summary", models.TextField(blank=True, default="")),
                ("cover_letter", models.TextField(blank=True, default="")),
                ("resume_key", models.CharField(max_length=1024)),
                ("resume_name", models.CharField(max_length=255)),
                ("resume_type", models.CharField(max_length=120)),
                ("resume_size", models.PositiveIntegerField()),
                ("status", models.CharField(choices=[("applied", "Applied"), ("reviewing", "Reviewing"), ("shortlisted", "Shortlisted"), ("interview", "Interview"), ("rejected", "Rejected"), ("accepted", "Accepted")], db_index=True, default="applied", max_length=16)),
                ("admin_note", models.TextField(blank=True, default="")),
                ("submitted_at", models.DateTimeField(auto_now_add=True, db_index=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("opportunity", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="applications", to="opportunities.opportunity")),
                ("user", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="opportunity_applications", to=settings.AUTH_USER_MODEL)),
            ],
            options={"ordering": ["-submitted_at"]},
        ),
        migrations.AddIndex(model_name="opportunity", index=models.Index(fields=["status", "kind", "created_at"], name="opportunity_status_kind_idx")),
        migrations.AddConstraint(model_name="opportunityapplication", constraint=models.UniqueConstraint(fields=("opportunity", "user"), name="uniq_user_opportunity_application")),
        migrations.AddIndex(model_name="opportunityapplication", index=models.Index(fields=["opportunity", "status", "submitted_at"], name="opp_app_status_date_idx")),
    ]
