# People playbook

This playbook gives advice. A line that code checks says so.

## Reminders

- When a person uses the product, give them one clear action unless the owner asks for a sequence.
- Draw the starting picture so it sets up that action.
- Say what each hand in the frame is doing and whose it is.
- Use shop photos for the parts, fit and styling you show.
- A hand pushing hair back, reaching for the next thing or wind in the hair and clothes can keep a person from looking frozen. A blink or a breath barely shows on film.

## Directing people

- Problems the viewer cannot see at a glance tend to film as nothing, so show a page-backed visible problem as it already looks before use. In a problem scene nobody touches the product.
- A hand only holding, placing, setting down, standing up or pointing at the product does not demonstrate its use. For a shot about where the product fits or how it looks, a still shot can work. For contents used on the body, the product held next to its result can work.
- Every clip starts from a starting picture and follows it.
- One product action per clip, except movements the owner explicitly asks for in their order; every redo keeps every step they asked for. A product action moves the product or changes its shape or state; her face, head and free-hand moves and camera moves don't count.
- The video model tends to skip the middle of multi-step uses, so pick the step that shows it working. Putting on, taking off, attaching, fitting or adjusting can each be the one move. Finishing steps such as putting it away or wiping up get no clip.
- The video model tends to freeze an action when told to hold still, so describe the moving hands or product and how what it touches reacts. A camera movement may accompany that action; it does not replace it. Describe the action the way the page words it.
- The model tends to guess complex use incorrectly, so use the library photos, video moments or words that show how it is done. Simple everyday handling can use the plain, ordinary version.
- A two-state claim needs two one-action clips joined by a cut.
- A result shows only where the product touches. B-roll may show a result the page states in words, where the product touched. A result is filmed happening, from before to after. A clean or finished thing with the product beside it, with no change filmed, never shows a result, except a result on her body that a page photo shows, where the product touched.
- The model tends to invent a one-sided brush's unseen back, so use a photo of its back and film bristles into hair, back to camera, with the brush over the section being done. Without a photo of its back, the finished hair with the brush held as photographed can show the result of using it.
- The model tends to get hair wrapping around a round brush, curler or iron wrong, so show the finished hair and make the difference visible.
- The picture model tends to draw cleaner from single pictures, so try them first. If a needed reference was left out of a scene, try a combined picture and check it before using it.
- The picture model tends to get the fit and styling wrong when it guesses, so look for a shop photo showing how the product is worn and use its outfit, styling and fit as reference.
- The picture model tends to add arms or hands when the request leaves them vague. What helps is naming each hand in the frame, whose it is and what it is doing, not taking hands out of the frame. For example: "Exactly two hands: her left hand holds the left edge of the box, her right hand enters from the right with one fingertip approaching the top." When shots happen in the same place, the shared picture can help keep the light consistent.
- The picture model tends to pinch or balance products oddly, so give a natural grip, and place the camera where it sees a photographed side. A small item can be held between thumb and fingers, a big one gripped in the whole hand, fingers wrapped around its side. A natural grip may cover part of a label.
- Unclear printed words tend to come out garbled, so show a photographed plain side instead of placing a hand over the words. A natural grip that happens to cover part of a label is fine.
- The video model starts repeating movements more naturally from a picture taken mid-action.
- The video model tends to shake the shot when told “handheld,” so for B-roll try “Live-action vertical phone footage, UGC.”
- A person can look frozen when given a mood word, so look for a recognisable movement after the task, for example a grip that relaxes or a breath let out. It is the end of an effort, not a reaction held for the camera, and nobody is put in a shot only to react. A person in the shot or just off camera can give them someone to react to. In a talking scene, delivery can give them that life.
- The picture model tends to invent inconsistent places and props, so try one shared reference with a clear angle and the size, count, colour and position of each item or mark the scenes need. Leaving out the person, product, action and added text can make the setting easier to reuse. Use the owner's wishes for its look.
- Use real-time speed. Open with “Film this in real-time speed.” The model tends to open on a still frame, so follow with “Movement starts from the very first frame, never a still opening.” Avoid clock times and “slowly” or “gently” in the opening. Save that motion wording for a product-alone shot filmed between a picture and its crop.

## Filming people

- Start the person who carries the ad from a candid phone picture in the scene, with real-looking skin.
- `draw_product_shots` draws each of an ad's product shots alone at full size from the shop's real photos, the cast pictures and your words, in two steps: first with the product bare and whole, then, when `on_product` names something, it adds what touches, holds or lies on the product, keeping the product as drawn. The picture model redraws a product wrong when something covers it or a hand holds it as it is first drawn. People, clothes, room and light stay matched through `people_place_light` and the cast pictures. Shots in different places can be listed together, each with its place in its own description. A shot that does not show the product is drawn with `draw_scene_picture`. A bad shot is redone alone with the same tool's `redo`; the other shots stay.
- In a product-shot ad with people, alternate product shots with people-only shots, where people move more naturally. In a story, once the product is in, each shot shows the person using or wearing it.
- Cut people-only shots on the action. Give them a specific prompt.
- People filmed between two fixed frames go stiff. Give them one clear movement.
- Match the energy the owner asked for.

## When the product is in view

- Film from a starting picture that shows the exact product.
- When you want no speech, say "no speech, no voices, no voiceover" and check that no words are heard.

## Two people in one picture

- Give each person a different job. Extra hands, blended faces and duplicated objects can show up in a group picture, so start with two or three people at most, say what each person's hands are doing, and inspect the picture at full size before filming.
- Touching is fine and can carry the feeling: a hand on a shoulder, a hand passing the product, a fingertip on the product. Name whose hand touches what.
- Viewers and the picture and video models can read two adults of about the same age as a couple when they lean on each other for a while or hold a long look. When they are friends or relatives, say who they are to each other in the starting picture and film requests, and choose their actions with that in mind.
- When a face appears in several scenes, save one plain portrait in soft, even light, or one whole-person picture when they wear the product. Use the saved picture for every scene with that person. A fresh description alone can let the face drift from one image to the next. When the face is barely seen, keep the words for hair, clothes, place and light the same between requests.
