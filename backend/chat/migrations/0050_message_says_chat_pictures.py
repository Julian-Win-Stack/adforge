from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("chat", "0049_merge_marked_video_and_sharing")]

    operations = [
        # Messages from before keep their words as the Producer was given them.
        migrations.AddField(
            model_name="message",
            name="says_chat_pictures",
            field=models.BooleanField(default=False, db_default=False),
        ),
        migrations.AlterField(
            model_name="message",
            name="says_chat_pictures",
            field=models.BooleanField(
                default=True,
                db_default=True,
                help_text=(
                    "Its files note names its pictures' chat picture numbers too. False for a "
                    "message given to the Producer before it did (#1424): what was sent stays "
                    "as sent."
                ),
            ),
        ),
    ]
