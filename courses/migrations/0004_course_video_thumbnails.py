from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("courses", "0003_coursevideo_media_metadata")]
    operations = [
        migrations.AddField(model_name="course", name="thumbnail_key", field=models.CharField(blank=True, default="", max_length=1024)),
        migrations.AddField(model_name="coursevideo", name="thumbnail_key", field=models.CharField(blank=True, default="", max_length=1024)),
    ]
