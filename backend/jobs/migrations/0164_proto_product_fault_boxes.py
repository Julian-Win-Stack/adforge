# PROTOTYPE product-fault fix (never merged). Reverse before the box goes back to main:
# manage.py migrate jobs 0163
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("jobs", "0163_remove_plancard_photo_list")]

    operations = [
        migrations.AddField(
            model_name="scene",
            name="photo_this_way",
            field=models.CharField(blank=True, db_default="", default="", max_length=8),
        ),
        migrations.AddField(
            model_name="scene",
            name="shows_unseen",
            field=models.CharField(blank=True, db_default="", default="", max_length=3),
        ),
        migrations.AddField(
            model_name="scene",
            name="unseen_reason",
            field=models.TextField(blank=True, db_default="", default=""),
        ),
    ]
