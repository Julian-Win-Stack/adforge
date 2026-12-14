"""The catalog and notice kinds shared by the paste-by-default steps (spec #1688)."""

from decimal import Decimal

from django.conf import settings

from gateway import catalog
from jobs import notices

REMOVED_PURPOSES = {"draw_look_test", "compare_product_look", "mark_hands_in_picture"}


def test_the_paste_flow_uses_the_catalog_models_prices_and_waits() -> None:
    purposes = {
        "see_in_picture": "fal-ai/sam-3/image",
        "cut_thing_from_photo": "fal-ai/sam-3/image",
        "split_photo_into_things": "gpt-6.2-sol",
        "sharpen_shop_photo": "fal-ai/recraft/upscale/crisp",
        "fix_hand_on_product": "gpt-image-2.5-sunburst",
        "relight_pasted_product": "fal-ai/nano-banana-pro/edit",
        "name_things_on_product": "gpt-6.2-sol",
    }
    assert {purpose: catalog.MODEL_FOR_PURPOSE[purpose] for purpose in purposes} == purposes
    assert catalog.PRODUCER_MODEL not in purposes.values()
    assert REMOVED_PURPOSES.isdisjoint(catalog.MODEL_FOR_PURPOSE)

    assert catalog.see_cost_usd(purposes["see_in_picture"]) == Decimal("0.005")
    assert catalog.see_cost_usd(purposes["cut_thing_from_photo"]) == Decimal("0.005")
    assert catalog.sharpen_cost_usd(purposes["sharpen_shop_photo"]) == Decimal("0.004")
    assert catalog.relight_cost_usd(purposes["relight_pasted_product"]) == Decimal("0.15")
    for purpose in ("see_in_picture", "cut_thing_from_photo", "sharpen_shop_photo"):
        assert catalog.SLOW_ANSWER_SECONDS[purpose] == 300
    # Relighting keeps the adapter's existing client timeout.
    assert settings.FAL_TIMEOUT_SECONDS == 300
    assert catalog.cost_usd(purposes["split_photo_into_things"], 1000, 100) > 0
    assert catalog.cost_usd(purposes["name_things_on_product"], 1000, 100) > 0
    assert catalog.picture_cost_usd(purposes["fix_hand_on_product"], 1000, 100, 900) > 0


def test_the_paste_flow_notice_kinds_are_for_the_developer() -> None:
    kinds = {
        "RECRAFT_NOT_USED": ("recraft_not_used", False),
        "HAND_FIX_NOT_KEPT": ("hand_fix_not_kept", False),
        "ON_PRODUCT_NOT_SEEN": ("on_product_not_seen", True),
        "PHOTO_SPLIT_FAILED": ("photo_split_failed", True),
        "IN_SCENE_PHOTO_FAILED": ("in_scene_photo_failed", True),
        "REAL_PRODUCT_NOT_PASTED_AGAIN": ("real_product_not_pasted_again", True),
    }
    for constant, (name, failure) in kinds.items():
        kind = getattr(notices, constant)
        assert isinstance(kind, notices.Kind)
        assert (kind.name, kind.for_owner, kind.failure) == (name, False, failure)
    registered = {value.name for value in vars(notices).values() if isinstance(value, notices.Kind)}
    assert {"product_look_tested", "product_look_test_failed", "paste_steps"}.isdisjoint(registered)
