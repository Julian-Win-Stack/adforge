from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("jobs", "0133_merge_20261202_2310"),
    ]

    operations = [
        migrations.AddField(
            model_name="job", name="cast", field=models.JSONField(blank=True, null=True)
        ),
        migrations.AddField(
            model_name="scene", name="people", field=models.JSONField(blank=True, null=True)
        ),
        migrations.AddField(
            model_name="scene", name="speaker", field=models.CharField(blank=True, max_length=100)
        ),
        migrations.AddField(
            model_name="produceditem",
            name="cast_name",
            field=models.CharField(blank=True, max_length=100),
        ),
    ]
