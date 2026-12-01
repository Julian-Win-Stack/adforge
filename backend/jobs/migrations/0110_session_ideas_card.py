import django.db.models.deletion
from django.db import migrations, models
from django.db.models import OuterRef, Subquery
from django.db.models.functions import Coalesce


def move_to_sessions(apps, schema_editor):
    card = apps.get_model("jobs", "PlanCard")
    tools = apps.get_model("agents", "ToolCall").objects.using(schema_editor.connection.alias)
    card.objects.using(schema_editor.connection.alias).update(
        session_id=Subquery(tools.filter(pk=OuterRef("tool_call_id")).values("session_id")[:1])
    )


def move_back_to_jobs(apps, schema_editor):
    card = apps.get_model("jobs", "PlanCard")
    database = schema_editor.connection.alias
    tools = apps.get_model("agents", "ToolCall").objects.using(database)
    jobs = apps.get_model("jobs", "Job").objects.using(database)
    card.objects.using(database).update(
        job_id=Coalesce(
            Subquery(tools.filter(pk=OuterRef("tool_call_id")).values("job_id")[:1]),
            Subquery(
                jobs.filter(session_id=OuterRef("session_id")).order_by("pk").values("pk")[:1]
            ),
        )
    )


class Migration(migrations.Migration):
    dependencies = [
        ("chat", "0025_merge_0024_ad_style_choice_0024_plan_card"),
        ("jobs", "0109_merge_clip_cap_and_video_transcripts"),
    ]

    operations = [
        migrations.AlterField(
            model_name="plancard",
            name="job",
            field=models.ForeignKey(
                null=True,
                on_delete=django.db.models.deletion.CASCADE,
                related_name="plan_cards",
                to="jobs.job",
            ),
        ),
        migrations.AddField(
            model_name="plancard",
            name="session",
            field=models.ForeignKey(
                null=True,
                on_delete=django.db.models.deletion.CASCADE,
                related_name="plan_cards",
                to="chat.session",
            ),
        ),
        migrations.RunPython(move_to_sessions, move_back_to_jobs),
        migrations.AlterField(
            model_name="plancard",
            name="session",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.CASCADE,
                related_name="plan_cards",
                to="chat.session",
            ),
        ),
        migrations.RemoveField(model_name="plancard", name="job"),
        migrations.AlterField(
            model_name="plancard",
            name="tool_call",
            field=models.OneToOneField(
                blank=True,
                help_text="The producer's show_plan_card call.",
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="+",
                to="agents.toolcall",
            ),
        ),
        migrations.AlterField(
            model_name="job",
            name="chosen_plan",
            field=models.JSONField(
                blank=True,
                help_text="The ad's chosen Idea, any words of the owner's own idea, and their "
                "answers, including the picked product option (agents/plan_card.py).",
                null=True,
            ),
        ),
    ]
