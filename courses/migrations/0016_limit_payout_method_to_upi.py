from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("courses", "0015_backfill_paid_course_invoices"),
    ]

    operations = [
        migrations.AlterField(
            model_name="instructorpayoutrequest",
            name="method",
            field=models.CharField(choices=[("upi", "UPI")], max_length=8),
        ),
    ]
