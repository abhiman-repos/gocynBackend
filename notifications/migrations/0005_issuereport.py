from django.conf import settings
from django.db import migrations, models
from django.db.models.deletion import SET_NULL


class Migration(migrations.Migration):
    dependencies = [
        ("notifications", "0004_notificationreport"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="IssueReport",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("reporter_email_snapshot", models.EmailField(blank=True, default="", max_length=254)),
                ("category", models.CharField(choices=[("account", "Account or profile"), ("course", "Course or program"), ("internship", "Internship"), ("job", "Job application"), ("payment", "Payment"), ("technical", "Technical problem"), ("safety", "Safety or inappropriate content"), ("other", "Other")], db_index=True, max_length=20)),
                ("subject", models.CharField(max_length=180)),
                ("description", models.TextField(max_length=5000)),
                ("page_url", models.CharField(blank=True, default="", max_length=500)),
                ("status", models.CharField(choices=[("open", "Open"), ("reviewing", "Reviewing"), ("resolved", "Resolved"), ("closed", "Closed")], db_index=True, default="open", max_length=16)),
                ("admin_note", models.TextField(blank=True, default="", max_length=2000)),
                ("created_at", models.DateTimeField(auto_now_add=True, db_index=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("reviewed_at", models.DateTimeField(blank=True, null=True)),
                ("user", models.ForeignKey(blank=True, null=True, on_delete=SET_NULL, related_name="issue_reports", to=settings.AUTH_USER_MODEL)),
            ],
            options={"ordering": ["-created_at", "-id"]},
        ),
    ]
