from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("chat", "0037_message_first_reply")]

    operations = [
        migrations.AddField(
            model_name="session",
            name="one_agent",
            field=models.BooleanField(
                default=False,
                editable=False,
                help_text="Whether this chat uses the one-agent Producer, set when created.",
            ),
        ),
    ]
