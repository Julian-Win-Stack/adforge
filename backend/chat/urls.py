from django.urls import path

from . import ad_links, api, dev_notes, notes, sharing

urlpatterns = [
    path("folders/", api.folders),
    path("folders/<uuid:folder_id>/", api.folder),
    path("folders/<uuid:folder_id>/staff-statuses/", notes.folder_statuses),
    path("sessions/", api.sessions),
    path("sessions/<uuid:session_id>/", api.session),
    path("sessions/<uuid:session_id>/messages/", api.session_messages),
    path("sessions/<uuid:session_id>/messages/<int:seq>/", api.session_message),
    path("sessions/<uuid:session_id>/messages/<int:seq>/send-now/", api.send_message_now),
    path(
        "sessions/<uuid:session_id>/messages/<int:seq>/attachments/<int:position>/share/",
        sharing.share,
    ),
    path("sessions/<uuid:session_id>/ad-links/", ad_links.copy_ad_links),
    path("sessions/<uuid:session_id>/pause/", api.pause_session),
    path("sessions/<uuid:session_id>/notes/", notes.session_note),
    path("notes/", notes.notes),
    path("sessions/<uuid:session_id>/dev-note/", dev_notes.session_dev_note),
    path("dev-notes/", dev_notes.dev_notes),
    path("dev-notes/<uuid:session_id>/", dev_notes.dev_note),
    path("dev-notes/<int:old_id>/", dev_notes.old_dev_note),
    path("staff-statuses/", notes.statuses),
    path("staff-statuses/<int:status_id>/", notes.staff_status),
    path("sessions/<uuid:session_id>/copy/", api.copy_session),
    path("sessions/<uuid:session_id>/scenes/", api.scenes),
    path("sessions/<uuid:session_id>/scenes/<int:scene>/use/", api.use_version),
    path("sessions/<uuid:session_id>/scenes/<int:scene>/check/", api.check_clip),
    path("sessions/<uuid:session_id>/warnings/", api.session_warnings),
    path("sessions/<uuid:session_id>/ideas-wait/", api.ideas_wait_view),
    path("sessions/<uuid:session_id>/plan-cards/<int:card_id>/gift-box/", api.plan_card_gift_box),
    path("sessions/<uuid:session_id>/plan-cards/<int:card_id>/answer/", api.answer_plan_card),
    path("sessions/<uuid:session_id>/plan-cards/<int:card_id>/changes/", api.change_plan_card),
    path("sessions/<uuid:session_id>/plan-cards/<int:card_id>/draft/", api.plan_card_draft),
    path("shared/<str:token>/", sharing.shared),
]
