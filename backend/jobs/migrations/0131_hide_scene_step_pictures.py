from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("jobs", "0130_scene_step_pictures")]

    operations = [
        migrations.AddField(
            model_name="scenestep",
            name="pictures_hidden",
            field=models.BooleanField(default=False, db_default=False),
        ),
    ]
