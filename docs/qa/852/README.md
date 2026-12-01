# Choosing several Ideas

Both screenshots are from the React app replaying the Django API responses and media captured during `test_three_ideas_keep_filming_when_one_ad_finishes_and_another_fails`. The Producer and outside services were scripted for that test.

- [Ideas card](ideas-do-all.png) shows the **Do all 3** button. The browser sent all three Idea indices in one answer.
- [Ads filming](three-ads-filming.png) shows the numbered answer and the chat while each of ads 1, 2, and 3 has its own scene 1 running. The sidebar in this capture groups the three scene signals by scene number. The sidebar that separates those signals by ad is tracked in [#815](https://github.com/Julian-Win-Stack/adforge/issues/815).
