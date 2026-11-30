from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("courses", "0012_course_coupon_and_invoice"),
    ]

    operations = [
        migrations.AddField(
            model_name="course",
            name="archived_at",
            field=models.DateTimeField(blank=True, db_index=True, null=True),
        ),
    ]
