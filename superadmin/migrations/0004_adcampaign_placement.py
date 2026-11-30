from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("superadmin", "0003_adcampaign"),
    ]

    operations = [
        migrations.AddField(
            model_name="adcampaign",
            name="placement",
            field=models.CharField(
                choices=[("hero", "Homepage hero"), ("modal", "Popup ad")],
                db_index=True,
                default="modal",
                max_length=12,
            ),
        ),
    ]
