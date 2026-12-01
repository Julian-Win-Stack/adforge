from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("jobs", "0118_merge_cut_windows_and_checked_edits")]

    operations = [
        migrations.AddField(
            model_name="job",
            name="words_page",
            field=models.JSONField(
                blank=True, null=True,
                help_text="The ad's saved words page and drawing (jobs.ad_words).",
            ),
        ),
    ]
