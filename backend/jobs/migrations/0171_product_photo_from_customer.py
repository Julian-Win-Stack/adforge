from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("jobs", "0170_merge_scene_and_shop_photo")]

    operations = [
        migrations.AddField(
            model_name="productphoto",
            name="from_customer",
            field=models.BooleanField(
                default=False,
                help_text="A photo from a customer section of the product's page.",
            ),
        ),
    ]
