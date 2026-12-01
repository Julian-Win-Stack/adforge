"""Machine rules the scene forms must still present to the scene agent."""

from agents.scene_forms import EditForm, PictureForm, VideoForm


def test_camera_and_pose_respect_the_photographed_product() -> None:
    side_rule = "Never show a side or part no photo shows."
    pose = PictureForm.model_fields["pose"].description or ""
    camera = VideoForm.model_fields["camera"].description or ""
    assert side_rule in pose
    assert side_rule in camera
    assert (
        "The product is shown ready for its action (a pack torn, a cap off) only when a page "
        "photo shows what it looks like open (the dropper, the pump, the powder)."
    ) in pose


def test_a_form_can_leave_a_box_out_and_uses_its_extra_box_for_uncovered_details() -> None:
    for form in (PictureForm, EditForm, VideoForm):
        extra = form.model_fields["anything_else"].description or ""
        assert "never to repeat a box" in extra
        assert '"not needed here"' in extra
