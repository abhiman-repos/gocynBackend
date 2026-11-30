from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("courses", "0009_coursereview"),
    ]

    operations = [
        migrations.AddField(
            model_name="course",
            name="certificate_delivery",
            field=models.CharField(
                choices=[("automatic", "Automatic after completion"), ("manual", "Instructor sends manually")],
                default="manual",
                max_length=12,
            ),
        ),
    ]
