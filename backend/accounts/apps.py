from django.apps import AppConfig


class AccountsConfig(AppConfig):
    name = "accounts"

    def ready(self) -> None:
        from . import ad_limit

        # A typo in AD_LIMIT_FROM stops the app and its workers from starting, rather than
        # failing every chat page once they run.
        ad_limit.limit_from()
