from django.db import migrations

# The column stays one release so a rollback to the code before it still reads every chat.
# New chats leave it out, so the database fills it: every chat now uses the one Producer.
# Drop the column in the release after this one.


class Migration(migrations.Migration):
    dependencies = [
        ("chat", "0040_merge_picture_progress_and_chat_switch"),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            state_operations=[
                migrations.RemoveField(
                    model_name="session",
                    name="one_agent",
                ),
            ],
            database_operations=[
                migrations.RunSQL(
                    "ALTER TABLE chat_session ALTER COLUMN one_agent SET DEFAULT true",
                    "ALTER TABLE chat_session ALTER COLUMN one_agent DROP DEFAULT",
                ),
            ],
        ),
    ]
