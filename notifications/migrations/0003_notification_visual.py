from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("notifications", "0002_notification_click_count_notification_clicked_at_and_more"),
    ]

    operations = [
        migrations.AddField(
            model_name="notification",
            name="icon",
            field=models.CharField(blank=True, default="bell", max_length=32),
        ),
        migrations.AddField(
            model_name="notification",
            name="image_key",
            field=models.CharField(blank=True, default="", max_length=1024),
        ),
    ]
