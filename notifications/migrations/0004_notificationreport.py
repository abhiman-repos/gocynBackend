from django.conf import settings
from django.db import migrations, models
from django.db.models.deletion import SET_NULL


class Migration(migrations.Migration):
    dependencies = [
        ("notifications", "0003_notification_visual"),
        ("instructors", "0001_initial"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="NotificationReport",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("notification_id_snapshot", models.PositiveBigIntegerField(db_index=True)),
                ("notification_title_snapshot", models.CharField(max_length=180)),
                ("notification_message_snapshot", models.TextField(max_length=1000)),
                ("reporter_id_snapshot", models.CharField(max_length=64)),
                ("reporter_email_snapshot", models.EmailField(blank=True, default="", max_length=254)),
                ("reporter_type_snapshot", models.CharField(max_length=16)),
                ("reason", models.CharField(choices=[("spam", "Spam or irrelevant"), ("misleading", "Misleading or inaccurate"), ("inappropriate", "Inappropriate content"), ("broken_link", "Broken link or action"), ("duplicate", "Duplicate notification"), ("other", "Other")], max_length=32)),
                ("feedback", models.TextField(max_length=2000)),
                ("status", models.CharField(choices=[("open", "Open"), ("reviewing", "Reviewing"), ("resolved", "Resolved"), ("dismissed", "Dismissed")], db_index=True, default="open", max_length=16)),
                ("admin_note", models.TextField(blank=True, default="", max_length=2000)),
                ("created_at", models.DateTimeField(auto_now_add=True, db_index=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("reviewed_at", models.DateTimeField(blank=True, null=True)),
                ("notification", models.ForeignKey(blank=True, null=True, on_delete=SET_NULL, related_name="reports", to="notifications.notification")),
            ],
            options={
                "ordering": ["-created_at", "-id"],
                "constraints": [
                    models.UniqueConstraint(fields=("notification_id_snapshot", "reporter_type_snapshot", "reporter_id_snapshot"), name="uniq_notif_reporter_once"),
                ],
            },
        ),
    ]
