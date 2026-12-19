from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("jobs", "0167_libraryitem_words")]

    operations = [
        migrations.AddField(
            model_name="libraryitem",
            name="person",
            field=models.CharField(blank=True, default="", max_length=10),
        ),
        migrations.AddField(
            model_name="productphoto",
            name="person",
            field=models.CharField(blank=True, default="", max_length=10),
        ),
    ]
