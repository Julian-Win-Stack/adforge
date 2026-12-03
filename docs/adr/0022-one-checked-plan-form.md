# The Producer writes one checked plan form

This still applies under [0024](0024-one-agent-makes-the-whole-ad.md). The Producer saves one checked plan with free scene descriptions and derived scene choices.

The Producer sees the page and its numbered library, then writes each ad through
`write_plan`. What appears, the picture's starting reference, the sound and the duration
are choices for each scene. One plan can mix a person speaking, a product with voice-over
and the shop's own photo with music. Each ad keeps its own voice, saved person and music.

The form checks that the choices can be filmed before saving the plan or starting paid
work. The scene agents film along the saved paths. The Producer chooses cut windows,
writes the words page and joins the ad. Historical clips, per-scene overlays and
end-card parts remain usable through the same assembly tool.

This replaces the ad-wide production styles in [0016](0016-producer-sees-the-product-photos.md)
and the prescribed scene order in [0013](0013-more-broll-whole-clips.md).
The page and picture handoff follows [0018](0018-show-the-producer-the-product-library.md).
The words page follows [0019](0019-draw-the-words-page-in-chromium.md).

The earlier split sent some ads to a separate planner and restricted which scenes could
play together. The Producer already sees the evidence it needs to plan. The form puts
filming limits at the scene boundary, where code can check them.

See [#838](https://github.com/Julian-Win-Stack/adforge/issues/838) and
[#853](https://github.com/Julian-Win-Stack/adforge/issues/853).
