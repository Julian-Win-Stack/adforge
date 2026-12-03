from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("gateway", "0013_servicepace"),
    ]

    operations = [
        migrations.AlterField(
            model_name="modelcall",
            name="outcome",
            field=models.CharField(
                choices=[("started", "Started"), ("succeeded", "Succeeded"), ("failed", "Failed")],
                max_length=10,
            ),
        ),
    ]
