from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("jobs", "0123_merge_words_and_card_correction")]

    operations = [
        migrations.AlterField(
            model_name="scene",
            name="kind",
            field=models.CharField(
                choices=[
                    ("talking", "Talking"),
                    ("broll", "B-roll"),
                    ("silent", "Silent"),
                    ("text", "Text only"),
                ],
                default="talking",
                max_length=10,
            ),
        ),
    ]
