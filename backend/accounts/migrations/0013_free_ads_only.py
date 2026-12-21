from django.db import migrations, models


class Migration(migrations.Migration):
    """Apart from 0012 so its rows are written before the tables change (Postgres refuses an
    ALTER TABLE with pending foreign key checks in the same transaction)."""

    dependencies = [("accounts", "0012_free_ads_per_account")]

    operations = [
        migrations.RemoveField(model_name="adallowance", name="added"),
        migrations.RemoveField(model_name="moneystopmail", name="for_added"),
        migrations.AlterField(
            model_name="adallowance",
            name="free_ads",
            field=models.PositiveIntegerField(),
        ),
        migrations.AlterField(
            model_name="moneystopmail",
            name="for_free_ads",
            field=models.PositiveIntegerField(),
        ),
    ]
