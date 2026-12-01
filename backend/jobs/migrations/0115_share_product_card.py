from itertools import groupby

from django.db import migrations, models


CARD_FIELDS = ("product_card_status", "product_card_screenshot", "product_card_attempts")


def share_card(apps, schema_editor):
    database = schema_editor.connection.alias
    products = apps.get_model("jobs", "Product").objects.using(database)
    jobs = apps.get_model("jobs", "Job").objects.using(database)
    rows = jobs.order_by("product_id", "number").values_list("product_id", *CARD_FIELDS)
    for product_id, group in groupby(rows.iterator(), key=lambda row: row[0]):
        _, status, screenshot, first_attempts = next(group)
        # The first ad supplied the shared page. Retain receipts for abandoned or alternate
        # reads too so a provider attempt is never repeated after the move.
        attempts = dict.fromkeys(first_attempts)
        for _, _, _, other_attempts in group:
            attempts.update(dict.fromkeys(other_attempts))
        if status or screenshot or attempts:
            products.filter(pk=product_id).update(
                product_card_status=status,
                product_card_screenshot=screenshot,
                product_card_attempts=list(attempts),
            )


def restore_card(apps, schema_editor):
    database = schema_editor.connection.alias
    products = apps.get_model("jobs", "Product").objects.using(database)
    jobs = apps.get_model("jobs", "Job").objects.using(database)
    for product in products.values("pk", *CARD_FIELDS).iterator():
        product_id = product.pop("pk")
        if any(product.values()):
            jobs.filter(product_id=product_id).update(**product)


class Migration(migrations.Migration):
    dependencies = [
        ("jobs", "0115_merge_shared_product_and_preserved_scenes"),
        ("jobs", "0115_merge_product_card_and_preserved_scenes"),
    ]

    operations = [
        migrations.AddField(
            model_name="product",
            name="product_card_status",
            field=models.CharField(
                blank=True,
                db_default="",
                help_text="The Product card is pending, ready or failed. Blank before the page is kept.",
                max_length=7,
            ),
        ),
        migrations.AddField(
            model_name="product",
            name="product_card_screenshot",
            field=models.CharField(
                blank=True,
                db_default="",
                help_text="The accepted page's screenshot for the Product card, blank when none was kept.",
                max_length=500,
            ),
        ),
        migrations.AddField(
            model_name="product",
            name="product_card_attempts",
            field=models.JSONField(
                blank=True,
                db_default=[],
                default=list,
                help_text="Checked sources already sent for a Product card, even if the worker stopped.",
            ),
        ),
        migrations.RunPython(share_card, restore_card),
        *(migrations.RemoveField(model_name="job", name=field) for field in CARD_FIELDS),
    ]
