from django.apps import AppConfig

from . import playbooks


class AgentsConfig(AppConfig):
    name = "agents"

    def ready(self) -> None:
        playbooks.load()
