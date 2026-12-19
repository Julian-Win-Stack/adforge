from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("jobs", "0167_libraryitem_words")]

    operations = [
        migrations.AddField(
            model_name="scene",
            name="plan_photo_this_way",
            field=models.CharField(
                blank=True,
                null=True,
                max_length=8,
                help_text="Original plan choice when photo_this_way holds a draw's source.",
            ),
        ),
    ]
