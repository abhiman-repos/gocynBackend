import django.db.models.deletion
import uuid
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("courses", "0017_coursepromotioncampaign")]

    operations = [
        migrations.AlterField(
            model_name="coursepromotioncampaign", name="status",
            field=models.CharField(
                choices=[("pending_payment", "Payment pending"), ("pending", "Pending review"), ("active", "Active"), ("paused", "Paused"), ("rejected", "Rejected")],
                db_index=True, default="pending_payment", max_length=20,
            ),
        ),
        migrations.AddField(model_name="coursepromotioncampaign", name="budget_paise", field=models.PositiveBigIntegerField(default=0)),
        migrations.AddField(model_name="coursepromotioncampaign", name="cpc_paise", field=models.PositiveIntegerField(default=0)),
        migrations.AddField(model_name="coursepromotioncampaign", name="spent_paise", field=models.PositiveBigIntegerField(default=0)),
        migrations.AddField(model_name="coursepromotioncampaign", name="refunded_paise", field=models.PositiveBigIntegerField(default=0)),
        migrations.AddField(model_name="coursepromotioncampaign", name="billing_address", field=models.JSONField(blank=True, default=dict)),
        migrations.AddField(model_name="coursepromotionevent", name="cost_paise", field=models.PositiveIntegerField(default=0)),
        migrations.CreateModel(
            name="CoursePromotionPricing",
            fields=[
                ("settings_id", models.PositiveSmallIntegerField(default=1, editable=False, primary_key=True, serialize=False)),
                ("cpc_paise", models.PositiveIntegerField(default=500)),
                ("minimum_budget_paise", models.PositiveIntegerField(default=9900)),
                ("updated_at", models.DateTimeField(auto_now=True)),
            ],
        ),
        migrations.CreateModel(
            name="CoursePromotionPaymentOrder",
            fields=[
                ("payment_order_id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ("razorpay_order_id", models.CharField(max_length=128, unique=True)),
                ("razorpay_payment_id", models.CharField(blank=True, default="", max_length=128)),
                ("budget_paise", models.PositiveBigIntegerField()),
                ("discount_paise", models.PositiveBigIntegerField(default=0)),
                ("amount_paise", models.PositiveBigIntegerField()),
                ("billing_address", models.JSONField(default=dict)),
                ("status", models.CharField(choices=[("created", "Created"), ("paid", "Paid"), ("failed", "Failed")], db_index=True, default="created", max_length=12)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("campaign", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="payment_orders", to="courses.coursepromotioncampaign")),
                ("coupon", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="promotion_orders", to="courses.coursecoupon")),
            ],
            options={"ordering": ["-created_at"]},
        ),
        migrations.CreateModel(
            name="CoursePromotionInvoice",
            fields=[
                ("invoice_id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ("invoice_number", models.CharField(max_length=40, unique=True)),
                ("billing_address", models.JSONField(default=dict)),
                ("budget_paise", models.PositiveBigIntegerField()),
                ("discount_paise", models.PositiveBigIntegerField(default=0)),
                ("paid_amount_paise", models.PositiveBigIntegerField()),
                ("issued_at", models.DateTimeField(auto_now_add=True)),
                ("order", models.OneToOneField(on_delete=django.db.models.deletion.PROTECT, related_name="invoice", to="courses.coursepromotionpaymentorder")),
            ],
            options={"ordering": ["-issued_at"]},
        ),
    ]
