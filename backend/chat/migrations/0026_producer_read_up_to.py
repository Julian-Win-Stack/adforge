from django.db import migrations, models


def _mark_in_turn(handoff, messages):
    if not isinstance(handoff, dict) or not isinstance(handoff.get("conversation"), list):
        return 0
    heard = (
        event.get("text")
        for event in handoff["conversation"]
        if isinstance(event, dict) and event.get("kind") == "said" and event.get("by") == "user"
    )
    mark = 0
    # Producer turns kept all owner messages in order. Match the prefix, so a repeated
    # message queued during the turn can't be mistaken for the one it was given.
    for rendered, (seq, text, carries_files, answers_card) in zip(heard, messages, strict=False):
        if not isinstance(rendered, str):
            break
        prefix = f"{text}\n\n" if text else ""
        with_files = carries_files and rendered.startswith(f"{prefix}[Attached ")
        with_card_answer = answers_card is not None and rendered.startswith(
            f"{text}\n\n[The shop owner "
        )
        if rendered != text and not with_files and not with_card_answer:
            break
        mark = seq
    return mark


def mark_existing_reads(apps, schema_editor):
    Session = apps.get_model("chat", "Session")
    Message = apps.get_model("chat", "Message")
    Attachment = apps.get_model("chat", "Attachment")
    ToolCall = apps.get_model("agents", "ToolCall")
    ModelCall = apps.get_model("gateway", "ModelCall")
    database = schema_editor.connection.alias
    recorded_mark = (
        ToolCall.objects.using(database)
        .filter(session_id=models.OuterRef("pk"), agent="producer", read_up_to__isnull=False)
        .order_by("-read_up_to")
        .values("read_up_to")[:1]
    )
    latest_turn = (
        ModelCall.objects.using(database)
        .filter(
            session_id=models.OuterRef("pk"),
            purpose="produce",
            tool_call__isnull=True,
            handoff__has_key="conversation",
        )
        .order_by("-created_at", "-pk")
        .values("handoff")[:1]
    )
    sessions = Session.objects.using(database)
    existing = sessions.annotate(
        recorded_mark=models.Subquery(recorded_mark), latest_turn=models.Subquery(latest_turn)
    ).values_list("pk", "recorded_mark", "latest_turn")
    carried = Attachment.objects.using(database).filter(message_id=models.OuterRef("pk"))
    pending_updates = []
    for session_id, tool_mark, handoff in existing.iterator(chunk_size=100):
        said = (
            Message.objects.using(database)
            .filter(session_id=session_id, role="user", pasted_page=False)
            .order_by("seq")
            .annotate(carries_files=models.Exists(carried))
            .values_list("seq", "text", "carries_files", "answers_plan_card_id")
            .iterator(chunk_size=100)
        )
        mark = max(tool_mark or 0, _mark_in_turn(handoff, said))
        if mark:
            pending_updates.append(Session(pk=session_id, producer_read_up_to=mark))
        if len(pending_updates) == 100:
            sessions.bulk_update(pending_updates, ["producer_read_up_to"])
            pending_updates.clear()
    if pending_updates:
        sessions.bulk_update(pending_updates, ["producer_read_up_to"])


class Migration(migrations.Migration):
    dependencies = [
        ("agents", "0020_asked_changes"),
        ("chat", "0025_merge_0024_ad_style_choice_0024_plan_card"),
        ("gateway", "0005_modelcall_session"),
    ]

    operations = [
        migrations.AddField(
            model_name="session",
            name="producer_read_up_to",
            field=models.PositiveIntegerField(
                default=0,
                db_default=0,
                help_text="The last message number included when the producer's conversation was built.",
            ),
        ),
        migrations.RunPython(mark_existing_reads, migrations.RunPython.noop),
    ]
