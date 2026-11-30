from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ("users", "0001_initial"),
    ]

    operations = [
        migrations.RunSQL(
            sql="""
                ALTER TABLE users
                ALTER COLUMN profile_completed DROP NOT NULL;
            """,
            reverse_sql=migrations.RunSQL.noop,
        ),
    ]