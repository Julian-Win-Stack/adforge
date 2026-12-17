from django.apps import AppConfig


class ActivityConfig(AppConfig):
    name = "activity"

    def ready(self) -> None:
        # Sign-ins and sign-outs are recorded from Django's own signals.
        from . import signals  # noqa: F401
