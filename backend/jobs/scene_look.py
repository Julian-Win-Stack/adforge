"""What the plan says about place, light and look, as each drawn picture request carries it."""

from agents.models import PLAN_DETAIL

from .models import Job, Scene
from .plan_form import LIGHT_PER_SHOT

SETTING_LINE = "Product setting: {setting}"
# Scenes before the product has done anything are drawn too, some without it.
OWN_LIGHT_SETTING_LINE = "This shot's own place, light and look: {setting}"


def with_ad_look(job: Job, prompt: str) -> str:
    return f"{prompt}\n\n{job.look}" if job.look else prompt


def light_per_shot(job: Job) -> bool:
    """Whether the plan says the product changes the light or the look, so each scene has its
    own and no picture request may ask for another scene's."""
    detail = (job.chosen_plan or {}).get(PLAN_DETAIL) or {}
    return str(detail.get("place") or "").strip().casefold().startswith(LIGHT_PER_SHOT)


def setting_line(scene: Scene) -> str:
    """The scene's own setting, as its picture request says it (empty when it has none)."""
    if not scene.product_setting:
        return ""
    line = OWN_LIGHT_SETTING_LINE if light_per_shot(scene.job) else SETTING_LINE
    return line.format(setting=scene.product_setting)


def distance_line(scene: Scene) -> str:
    """How far the camera is, as the scene's picture request says it (empty when it doesn't)."""
    if not scene.distance or "distance" not in scene.drawn_frame_choices():
        return ""
    return f"Shot distance: {scene.distance}."
