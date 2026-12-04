from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("jobs", "0142_product_shot_choices")]

    operations = [
        migrations.AddField(
            model_name="libraryitem",
            name="printed_text",
            field=models.CharField(blank=True, default="", max_length=25),
        ),
        migrations.AddField(
            model_name="productphoto",
            name="printed_text",
            field=models.CharField(blank=True, default="", max_length=25),
        ),
        migrations.AddField(
            model_name="scene",
            name="product_motion",
            field=models.CharField(blank=True, default="", max_length=9),
        ),
    ]
