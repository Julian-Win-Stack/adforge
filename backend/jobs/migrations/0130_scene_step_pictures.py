from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("jobs", "0129_merge_20261202_0815")]

    operations = [
        migrations.AddField(
            model_name="scenestep",
            name="pictures",
            field=models.JSONField(
                default=list,
                blank=True,
                help_text="Pictures shown with the result, by label and file key.",
            ),
        ),
    ]
