"""What the Producer reads where it chooses crop or extend for a shop photo."""

from agents.one_agent_pictures import UseShopPhoto
from agents.scene_agent.silent import WHOLE_PRODUCT_FACT


def test_the_crop_or_extend_box_says_the_video_model_makes_up_a_cut_product() -> None:
    method = UseShopPhoto.model_json_schema()["properties"]["method"]["description"]

    assert WHOLE_PRODUCT_FACT in method
    assert "makes up" in WHOLE_PRODUCT_FACT and "outside the starting picture" in WHOLE_PRODUCT_FACT
    assert "whole product" in method
