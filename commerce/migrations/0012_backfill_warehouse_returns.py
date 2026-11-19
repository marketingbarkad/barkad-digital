from django.db import migrations


def recover_return_tasks(apps, schema_editor):
    deliveries = apps.get_model("commerce", "Delivery")
    lines = apps.get_model("commerce", "OrderLine")
    returns = apps.get_model("commerce", "WarehouseReturn")
    alias = schema_editor.connection.alias
    history = deliveries.objects.using(alias).filter(
        status__in=["failed", "partial"], warehouse_return__isnull=True,
    )
    for row in history.only("pk", "order_id", "status", "actual_lines").iterator(chunk_size=500):
        accepted = row.actual_lines if row.status == "partial" else {}
        if row.status == "partial" and not accepted:
            continue
        counts = lines.objects.using(alias).filter(order_id=row.order_id).values_list("sku", "quantity")
        expected = {sku: qty - accepted.get(sku, 0) for sku, qty in counts if qty > accepted.get(sku, 0)}
        if expected:
            returns.objects.using(alias).create(delivery_id=row.pk, expected_lines=expected)


class Migration(migrations.Migration):
    dependencies = [("commerce", "0011_contentimage_contentpage_image_contentrevision_image_and_more")]
    operations = [migrations.RunPython(recover_return_tasks, migrations.RunPython.noop)]
