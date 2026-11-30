from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("courses", "0010_course_certificate_delivery")]
    operations = [migrations.AddField(model_name="courselesson", name="is_preview", field=models.BooleanField(default=False))]
