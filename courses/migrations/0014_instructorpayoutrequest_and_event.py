import uuid

from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [
        ("courses", "0013_course_archived_at"),
        ("instructors", "0001_initial"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="InstructorPayoutRequest",
            fields=[
                ("request_id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ("amount_paise", models.PositiveBigIntegerField()),
                ("method", models.CharField(choices=[("bank", "Bank transfer"), ("upi", "UPI")], max_length=8)),
                ("beneficiary_name", models.CharField(max_length=120)),
                ("destination_details", models.JSONField(default=dict)),
                ("status", models.CharField(choices=[("pending", "Pending review"), ("processing", "Processing"), ("paid", "Paid"), ("rejected", "Rejected")], db_index=True, default="pending", max_length=12)),
                ("admin_note", models.TextField(blank=True, default="")),
                ("payment_reference", models.CharField(blank=True, default="", max_length=160)),
                ("processed_at", models.DateTimeField(blank=True, null=True)),
                ("deleted_at", models.DateTimeField(blank=True, db_index=True, null=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("deleted_by", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="deleted_instructor_payouts", to=settings.AUTH_USER_MODEL)),
                ("instructor", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="payout_requests", to="instructors.instructor")),
                ("processed_by", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="processed_instructor_payouts", to=settings.AUTH_USER_MODEL)),
            ],
            options={"ordering": ["-created_at"]},
        ),
        migrations.CreateModel(
            name="InstructorPayoutEvent",
            fields=[
                ("event_id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ("action", models.CharField(max_length=20)),
                ("from_status", models.CharField(blank=True, default="", max_length=12)),
                ("to_status", models.CharField(blank=True, default="", max_length=12)),
                ("note", models.TextField(blank=True, default="")),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("actor", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="instructor_payout_events", to=settings.AUTH_USER_MODEL)),
                ("payout_request", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="events", to="courses.instructorpayoutrequest")),
            ],
            options={"ordering": ["-created_at"]},
        ),
        migrations.AddIndex(
            model_name="instructorpayoutrequest",
            index=models.Index(fields=["instructor", "status", "created_at"], name="payout_inst_status_time_idx"),
        ),
        migrations.AddIndex(
            model_name="instructorpayoutrequest",
            index=models.Index(fields=["status", "created_at"], name="payout_status_time_idx"),
        ),
    ]
