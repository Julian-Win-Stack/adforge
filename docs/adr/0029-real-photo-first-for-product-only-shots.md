# Real photo first for product-only shots; a plain photo gets a new place

Decided by Julian on Dec 9, 2026. [Spec #1506](https://github.com/Julian-Win-Stack/adforge/issues/1506), [ticket #1511](https://github.com/Julian-Win-Stack/adforge/issues/1511)

[#1142](https://github.com/Julian-Win-Stack/adforge/issues/1142) (Dec 3) pushed product shots
away from plain shop photos: the plan check advised "starts from a plain shop photo, choose
another or draw it" unless a `plain_photo_reason` was written, and the playbooks said to draw
the product where it is used. It worked too well. In two real chats 12 of 12 product shots
were drawn and none started from a shop photo, and the drawn products were wrong: 11 of 12
first pictures of a card kit failed the picture check, and a viewer saw a bracelet's clasp
was the wrong kind.

Now, for a new product-only shot (no person, no hand) that is drawn, the plan names the shop
photo that already shows the shot (`photo_showing_shot`, a library number or `"none"`). When
it names one, the shot starts from that photo unless `draw_reason` says why it is drawn. Only
a blank box is sent back (`backend/jobs/plan_checks.py:real_photo_first_problems`); what is
written is not judged. The plain-photo finding and `plain_photo_reason` are gone. The
Producer is told one fact at the plan box and at `draw_scene_picture`: a drawn product is
close to the real one and never the same; a shop photo is the real product.

The look #1142 fixed does not come back, because a plain photo is not shown as it is: code
keeps the real product where the photo has it, draws the place and light of
`product_setting` around it and pastes the photo's own pixels back (new place, from the
other tickets of #1506). So `product_setting` is still asked of a shot that starts from a
plain photo, and not of one whose photo already shows a real place.

## Consequences

- The product can appear only in the views a shop photo has; a shop with few photos gets
  few product views. A hand, a person or a new view is still drawn.
- A new, added or changed product-only shot is asked, in `write_plan`, `edit_scene` and
  `add_scene`. A shot that keeps its view and its answer (a new length, say) is not asked
  again and keeps the answer it had, so scenes saved before the box existed stay editable
  (`backend/jobs/plan_edits.py:needs_photo_check`).
- Calls saved with `plain_photo_reason` still load; code drops the retired box.
- This ticket merges only after the new-place ticket is on `main`, because without it every
  plain-photo shot would be the catalogue look Julian rejected.
