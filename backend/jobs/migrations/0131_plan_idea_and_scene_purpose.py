from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("jobs", "0130_scene_step_pictures")]

    operations = [
        migrations.AddField(
            model_name="job",
            name="idea",
            field=models.TextField(blank=True, help_text="The ad's idea in one sentence, from its plan."),
        ),
        migrations.AddField(
            model_name="scene",
            name="purpose",
            field=models.TextField(blank=True, help_text="What this scene must show for the ad's idea to work."),
        ),
    ]
