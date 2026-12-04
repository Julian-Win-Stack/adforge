from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("jobs", "0143_printed_text_and_product_motion")]

    operations = [
        migrations.AddField(
            model_name="scene",
            name="clean_seconds",
            field=models.JSONField(
                blank=True,
                help_text="The exact clip row and its clean stretch: {clip, start, end}.",
                null=True,
            ),
        ),
        migrations.AddField(
            model_name="scene",
            name="key_moment_seconds",
            field=models.JSONField(
                blank=True,
                help_text="The exact clip row and the marked moment: {clip, start, end}, or {required}.",
                null=True,
            ),
        ),
    ]
