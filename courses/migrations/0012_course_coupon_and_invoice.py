import uuid
from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [("courses", "0011_courselesson_is_preview"), migrations.swappable_dependency(settings.AUTH_USER_MODEL)]
    operations = [
        migrations.AddField(model_name="coursepaymentorder", name="list_amount_paise", field=models.PositiveIntegerField(default=0)),
        migrations.AddField(model_name="coursepaymentorder", name="discount_amount_paise", field=models.PositiveIntegerField(default=0)),
        migrations.AddField(model_name="coursepaymentorder", name="billing_address", field=models.JSONField(blank=True, default=dict)),
        migrations.CreateModel(name="CourseCoupon", fields=[("coupon_id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)), ("code", models.CharField(max_length=40, unique=True)), ("discount_type", models.CharField(choices=[("percent", "Percentage"), ("fixed", "Fixed amount")], max_length=10)), ("discount_value", models.DecimalField(decimal_places=2, max_digits=8)), ("active", models.BooleanField(db_index=True, default=True)), ("starts_at", models.DateTimeField(blank=True, null=True)), ("expires_at", models.DateTimeField(blank=True, null=True)), ("max_redemptions", models.PositiveIntegerField(blank=True, null=True)), ("redemption_count", models.PositiveIntegerField(default=0)), ("created_at", models.DateTimeField(auto_now_add=True)), ("course", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.CASCADE, related_name="coupons", to="courses.course")), ("created_by", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="created_course_coupons", to=settings.AUTH_USER_MODEL)), ("instructor", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.CASCADE, related_name="course_coupons", to="instructors.instructor"))], options={"ordering": ["-created_at"]}),
        migrations.AddField(model_name="coursepaymentorder", name="coupon", field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="orders", to="courses.coursecoupon")),
        migrations.CreateModel(name="CourseInvoice", fields=[("invoice_id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)), ("invoice_number", models.CharField(max_length=32, unique=True)), ("billing_address", models.JSONField(default=dict)), ("list_amount_paise", models.PositiveIntegerField()), ("discount_amount_paise", models.PositiveIntegerField(default=0)), ("paid_amount_paise", models.PositiveIntegerField()), ("issued_at", models.DateTimeField(auto_now_add=True)), ("order", models.OneToOneField(on_delete=django.db.models.deletion.PROTECT, related_name="invoice", to="courses.coursepaymentorder"))], options={"ordering": ["-issued_at"]}),
    ]
