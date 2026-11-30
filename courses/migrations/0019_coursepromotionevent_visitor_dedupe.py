from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("courses", "0018_coursepromotionbilling")]

    operations = [
        migrations.AddField(
            model_name="coursepromotionevent",
            name="visitor_hash",
            field=models.CharField(blank=True, default="", max_length=64),
        ),
        migrations.AddIndex(
            model_name="coursepromotionevent",
            index=models.Index(
                fields=["campaign", "kind", "visitor_hash", "created_at"],
                name="promo_visitor_dedupe_idx",
            ),
        ),
    ]
