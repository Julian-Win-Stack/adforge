import logging
import os
from urllib.parse import urlparse

from django.apps import AppConfig
from django.conf import settings

from adforge import tracing
from adforge.settings import azure_setting

from . import catalog

logger = logging.getLogger(__name__)


class GatewayConfig(AppConfig):
    name = "gateway"

    def ready(self) -> None:
        # Said as a warning so it shows without any logging set up: which servers answer is
        # never left to guess (no silent fallbacks).
        others = _host(settings.OPENAI_BASE_URL)
        if settings.OPENAI_PICTURES_KEY:
            pictures = _host(settings.OPENAI_PICTURES_BASE_URL)
            logger.warning(
                "Pictures are drawn on %s; text and vision calls go to %s", pictures, others
            )
            if settings.AZURE_PICTURES_KEY:
                logger.warning(
                    "Once OpenAI refuses a picture for money, that session's pictures are "
                    "drawn on %s (deployment %s), at most %s a minute",
                    _host(settings.AZURE_PICTURES_BASE_URL),
                    settings.AZURE_PICTURES_DEPLOYMENT or catalog.AZURE_PICTURE_MODEL,
                    settings.AZURE_PICTURES_PER_MINUTE,
                )
            else:
                logger.warning(
                    "ADFORGE_AZURE_OPENAI_KEY or ADFORGE_AZURE_OPENAI_BASE_URL is not set: a "
                    "picture OpenAI refuses for money fails, as nothing draws it instead"
                )
        else:
            logger.warning(
                "OPENAI_API_KEY is not set: every picture will fail (pictures are only drawn "
                "on OpenAI's own API); text and vision calls go to %s",
                others,
            )
        if settings.AZURE_SECOND_KEY and not settings.OPENAI_TEXT_ON_AZURE:
            logger.warning(
                "The second Azure account is set but the main one isn't (ADFORGE_AZURE_OPENAI_KEY, "
                "ADFORGE_AZURE_OPENAI_BASE_URL), so it isn't used"
            )
        elif settings.AZURE_SECOND_KEY:
            logger.warning(
                "Calls to %s go to %s, the second Azure account",
                ", ".join(sorted(settings.AZURE_SECOND_MODELS)),
                _host(settings.AZURE_SECOND_BASE_URL),
            )
        elif any(azure_setting(os.environ, name) for name in _SECOND_AZURE_SETTINGS):
            logger.warning(
                "Not all of %s (or the old AZURE_OPENAI_SECOND_*) are set, so every model "
                "stays on the main account",
                ", ".join(f"ADFORGE_AZURE_{name}" for name in _SECOND_AZURE_SETTINGS),
            )
        if settings.OPENAI_BEDROCK_API_KEY:
            logger.warning(
                "New %s Producer chats of staff accounts go to %s; every other account's do not",
                ", ".join(catalog.BEDROCK_GPT_MODELS),
                _host(settings.OPENAI_BEDROCK_BASE_URL),
            )
        tracing.say_if_off()


_SECOND_AZURE_SETTINGS = ("SECOND_KEY", "SECOND_BASE_URL", "SECOND_MODELS")


def _host(address: str) -> str:
    """Where calls to this address go. An empty address means OpenAI's own servers."""
    return urlparse(address).hostname or "api.openai.com"
