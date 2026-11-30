from django.db import migrations


def create_missing_paid_invoices(apps, schema_editor):
    PaymentOrder = apps.get_model("courses", "CoursePaymentOrder")
    Invoice = apps.get_model("courses", "CourseInvoice")
    for order in PaymentOrder.objects.filter(status="paid").iterator():
        if Invoice.objects.filter(order_id=order.payment_order_id).exists():
            continue
        Invoice.objects.create(
            order_id=order.payment_order_id,
            invoice_number=f"GOC-{order.updated_at:%Y%m%d}-{str(order.payment_order_id).split('-')[0].upper()}",
            billing_address=order.billing_address or {},
            list_amount_paise=order.list_amount_paise or order.amount_paise,
            discount_amount_paise=order.discount_amount_paise,
            paid_amount_paise=order.amount_paise,
        )


class Migration(migrations.Migration):
    dependencies = [
        ("courses", "0014_instructorpayoutrequest_and_event"),
    ]

    operations = [
        migrations.RunPython(create_missing_paid_invoices, migrations.RunPython.noop),
    ]
