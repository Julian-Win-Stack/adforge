from django.apps import AppConfig
from django.db.models.signals import post_save


class AccountsConfig(AppConfig):
    name = "accounts"

    def ready(self) -> None:
        from . import ad_limit

        # A typo in AD_LIMIT_FROM stops the app and its workers from starting, rather than
        # failing every chat page once they run.
        ad_limit.limit_from()
        post_save.connect(
            ad_limit.after_model_call,
            sender="gateway.ModelCall",
            dispatch_uid="accounts.ad_limit.after_model_call",
        )
