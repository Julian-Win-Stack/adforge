# Limitations

Things AdForge doesn't do yet, on purpose. Don't build these without Julian's go.

## Can't do (told to the producer)

- **Can't do:** Captions use automatic timing and fixed styling. Titles, labels and the end card can be changed through the words page.
- **Can't do:** Logos and other pictures on the words page must come from retained shop branding or the library. Spoken lines are English.
- **Can't do:** Exact length. Offer fewer scenes or shorter lines and report the resulting length.
- **Can't do:** Stop a clip once filming starts. It still finishes and is paid for. Change the next try instead.
- **Can't do:** Side-by-side versions. Offer Make a copy after completion.
- **Can't do:** Follow a reference ad by link alone. Attach a video file within the watch limit of 3 minutes. For a video link, the Producer asks for the attachment. It picks the music mood without hearing the reference music. It follows the shot structure with straight cuts. Transitions, split screens and speed changes are unavailable. The video model receives none of the reference footage. The cut detector can miss a slow cross-fade or split a shot at a flash or very fast movement.

- **Can't do:** Compare more than five product links at once. Ask which links to compare. Every ad in a chat uses the product whose page was read for the ad. A comparison can advise on other products, and a new product needs a new chat.

## Audio across clips

- On-set sound belongs to each clip. An ad cannot share room sound across clips.
- H3 makes speech with the clip. AdForge cannot lip-sync a separate voice track to saved footage.

## Developer notes

- **Minimum footage.** Every video scene still in the plan needs a kept clip before the ad can
  join. If the Producer takes scenes out and fewer than half the saved video-scene count play,
  the join goes ahead and its answer names the shortfall. Text-only scenes and the end card
  do not count toward that number.

- **Shop logo:** A logo found on the product page goes to the Producer as its own picture.

- **Product-shots ads show the shop's model as photographed.** A product photo with the shop's own model is used as it is, face included, with no face swap and no made-up person. Only when the owner asks for a made-up person is one created and swapped into the scenes whose photo shows the model, and only those scenes are made again. Person-talking ads still swap every stranger's face for the presenter. (#775, 2026-11-27.)

- **A note can fix a wrong guess.** An ad needs a readable page and a product photo before it can start. Changing the voice or refilming an old version requires the owner's agreement. (#662, 2026-11-15.)



- The start-picture judge checks the product and the objects it touches. It does not catch a wrong background object, such as a toilet that isn't a normal toilet (4 graded cases, 0 of 5 caught by every model tried, Oct 10).
- **A check cannot guarantee a fix worked.** The Producer can inspect the new picture or clip through `see`. Code shows the new ad with the change it made (Route B step 1, 2026-10-11). The judge checks the new starting picture or clip for the change (#131, 2026-10-13).
- **An asked change closes on a scene after three tries.** It stays closed there for the rest of the session. A successful try counts too. If later remakes undo the result, requests to fix it again can use up the remaining tries. The count covers changes filed as scene notes. Editing the plan and filming can still happen outside that count. [How asked changes work](how-it-works.md#asked-changes)
- **A new line's clip is made again.** When the shop owner changes what a scene says, the scene keeps its starting picture and how its clip moves, but its voice, transcript and clip are made again. Planning checks report length problems on the new line. Filming a scene still requires the line to fit in one clip. The Producer can split the scene or revise the line before filming. (Route B step 1, #138, 2026-10-12. Julian confirmed keeping the picture on 2026-10-17.)
- **Owner photos guide a scene's starting picture.** A photo sent with a scene note enters the library and can guide the Producer's work on that scene. In a talking scene it guides the product she holds or shows, or the action the owner asks for; it is never sent raw to the video model. (#552, 2026-11-11.)
- **Owner videos are watched into moments.** A video sent in the chat or with a scene's note is watched into moments, and a moment can be a movement reference for a B-roll or talking scene. When the owner asks for it, a stretch of their video can also play in the ad as it was filmed (an owner footage shot, `use_owner_footage`; spec #1608); a video too long to watch still can, when the owner names the seconds. The video model takes at most 3 pieces of 2 to 15 seconds, 15 seconds in all. Videos over the watch limit (3 minutes today) aren't watched; the owner is told why and the ad continues without the video unless the owner names seconds to play as filmed. (#551, 2026-11-11.) Size isn't limited, only length: the chat takes a video of any size up to a 2 GB safety stop, the same as the never-ending fetch stop below, and stores an H.264 copy scaled down only as far as it still covers the ad's 1080 x 1920 frame (`backend/jobs/owner_video_shrink.py`). A WebM is stored as it was sent, since WebM can't hold H.264, and so is a video over the watch limit. The copy is CRF 18 at preset medium, so it looks like the source (Julian, 2026-12-11). An upload still going when the backend restarts for a deploy is cut off, and the owner sends it again. (#1612, 2026-12-11.)
- **A photo of something other than the product, sent before the ad is planned, isn't added.** Before the plan every photo is a product photo. A photo of something else is left out with a plain reason; the ad continues with its product photos. (Julian 2026-10-15 17:55.)
- **About half the B-roll prompt-writer rules were never graded.** A rule is one sentence in the instructions the prompt writer or the planner gets. "Graded" means Julian watched a clip or picture made under it and said good or bad. The rules below came from a design talk or an audit, and no clip made under them has been graded. They may help, hurt or do nothing. Dropping them one at a time and grading enough ads to tell is about 20 rules times several ads at $1.40-3 each plus grading time, so it is not done now. They stay as they are; a rule that shows up behind a graded fail in round 5 or later gets tested then. Full list with marks: the "How a B-roll scene is made" page (Oct 17). Never graded: "shows" decides which movement is filmed; show the product, don't describe its looks; never write "no sound", "no speech", "no text"; follow the producer's note, owner chat for wishes, facts only from what is shown; take only the product from the chosen photo, the setting in words; an unusual pose is said once with its effect on the label; owner clean copies win over other pictures; putting the product on before a tool is never filmed; a screen result has no numbers or words; showcase shows no result the page doesn't prove; three kinds, no fit means not B-roll; a finishing step never gets its own scene; a B-roll line has at least about 10 words; at most 5 pictures per scene; the product-category guide; clip from a note keeps the picture and changes only the movement. (Decided 2026-10-18; the judge-remake writer's rule went with the remakes, Oct 19.)
- **I have sometimes hardcoded a rule in a prompt when one product failed.** That fixes the one product, does nothing for the next, and can break others. The right way: find the cause behind the fail, check it holds for more than one product, and fix that cause with a rule that would be true for a product never seen. (Julian 2026-10-18.)
- **Some shops can't be read at all.** In the Oct 19 test of 126 product pages, 12 gave no photos: TikTok Shop and Firecrawl refuse each other, and Chewy, Target, Temu, an Amazon page and a few small shops showed our reader a block or robot-check page instead of the product. Their ads can't be made from the link today; asking the owner for the page text and photos is designed separately. (Page photo + video picking, 2026-10-19.)
- **A before/after demo that lives only in a YouTube video on the product page is never seen.** The app reads gallery videos only (the ones placed with the product photos), and YouTube refuses video downloads from a server (tested 2026-10-19: forbidden twice, the proxy wasn't the blocker; again 2026-11-03 with yt-dlp, 3 of 3 videos "Sign in to confirm you're not a bot", with and without the free PO-token helper; only a paid residential proxy is reported to work). Other embedded players (Vimeo, Wistia, Vidyard) are downloaded (#300); a YouTube one is kept as its link and thumbnail. Example: Lemi Shine Shower + Tile Cleaner, whose gallery video is a 2.7 s bottle clip and whose before/after demo is a YouTube embed in the page body, so its B-roll has no before/after view (failed rounds 1 and 2). (Julian 2026-10-19.)
- **Long gallery videos are skipped.** A gallery video over 3 minutes is not watched, so nothing in it reaches the planner; the shop owner is told which, with its length. There is no byte cap (length is the only cut); only a link that never ends, such as a live stream, is stopped, at 2 GB or 10 minutes of fetching, and the shop owner is told which. None of the 19 gallery videos in the Oct 19 test was over 60 s. (Julian 2026-10-19; 3 minutes and no byte cap, requirement 23, Julian 2026-10-27.)
- **A page the reader can't open needs the shop owner's paste.** When the page can't be fetched, or its text is a loading screen, cookie wall, bot check or error page, the shop owner pastes the page's text and attaches its photos in the page panel, or sends a working link. The app doesn't make such shops readable itself, and the shop owner can't send videos there. (Julian 2026-10-19.)
- **An ad can't start with no product photo.** The page panel needs at least one photo until the build that draws the whole product from the page text for the shop owner to approve. (Julian 2026-10-19.)
- **A part no photo shows is drawn from its ordinary looks.** The planner invents the part's looks; the app draws and checks its own picture, shows what it drew and films without waiting for the owner's yes. It can be wrong, and the owner can correct it afterwards with a note. (#662, 2026-11-15.)
- **A thin, hand-held product can be filmed being used without being told how it is held.** The planner films an everyday use anyone can picture without asking, but its plan names only the use, not which hand holds what and what moves. For a thin thing held in both hands, the video model can then draw it wrongly, such as one strand turning into two. The planner now chooses the ordinary way to hold and move it without asking. (#662/#663; fixed, not tested in a real run yet.) (Planner general rules build, Julian 2026-10-19 19:34.)
- **After a failed assembly the shop owner can't ask for it again.** A healthy ad is put together by itself once its last scene is made. If putting it together fails for another reason (ffmpeg, a full disk, an app error), asking for it again in the chat plans no change and wakes nobody. (Round 6 dead ends; Julian 2026-10-22 19:18 "just skip".)
- **A colour mark doesn't stop a wrong-colour picture.** The plan marks the photos that show the product in the ad's colour, and the picture's writer is told them and the colour, but any product photo can be picked, and nothing checks the picture's colour. A wrong colour is fixed with a note. Add a check only after a graded failure. (Colour as advice, Julian 2026-10-22 19:17.) Narrowing by **product option** (#780) is a hard filter where the colour mark is advice: once the shop owner picks an option on the plan card, photos labelled as another option are never offered to the Producer, side picker or end card. It doesn't stop a wrong colour within the chosen option, a photo the picker or labelling call labelled with the wrong option, a look frame from a page video (it records no option, so it stays usable for every option), or a picture the producer makes from its own words.
- **A photo a page no longer shows stays.** A page read again only adds the photos the job doesn't have; it never removes one, so a wrong old link's photos stay until a later agent can clean up and plan again. (Julian 2026-10-22 19:01.)
- **The words page runs offline.** It uses HTML and inline CSS, shipped fonts, library pictures, and retained shop branding. Its end card plays over music alone. Ads without a words page use scene overlays and the end card from parts.
- **An empty brand isn't checked against the page.** A page whose text never writes its brand, such as Krave Beauty's cleanser page with "KraveBeauty" only in its link, plans with no brand, and its last line needn't say one. Code can't tell that page from one whose text does write the brand, so a plan that leaves the brand empty for such a page isn't sent back, and its ad may never say the brand. (#423, 2026-11-06.)

- **A plain shop photo's new place keeps the photo's view.** The product appears only in the view a shop photo has, so a shop with few photos gets few different product views. Product areas the same colour as the photo's background (a white label on white) are not pasted and stay the picture model's copy there. Words or a logo the shop printed over the photo's background may be pasted back as if they were product. Only the first frame and a pinned last frame are real pixels; the video model draws the product in between. (#1506, #1510, 2026-12-10.)

- **Real product in scenes: what still gets drawn or can look pasted.** In the 12-product
  round, 40 of 47 shots held the real product and 38 of those looked right. The two wrong
  pastes were of a ring worn at an angle. [Spec #1688](https://github.com/Julian-Win-Stack/adforge/issues/1688) · [ADR 0036](adr/0036-paste-the-real-product-by-default.md)

  - A side or state absent from the shop photos is drawn. The photo of a closed tin cannot
    show its contents as opened. When a drawing turns the product away from the photo's view,
    the picture can keep a stand-in or a drawing and the Producer is told. Of 26 failed or
    outline-fitted pastes, 12 lined up within 2 px by hand and 11 of those looked right. Five
    needed a perspective fit. The true-size step dropped 5 of 40 good line-ups for smaller
    stand-ins, and all five failed the picture check.
  - A small product worn at an angle can paste as a flat strip. The ring lined up in 0 of 9 tries.
    The new physics example caught 4 of 6 rechecks on the two bad pictures, with 0 of 27 false
    alarms on good pictures. The Producer can draw the shot or fit a shop photo that already
    shows the product worn. The outline guard refused one of five wrong fits in a set of seven.
  - A stand-in can show its cover on a busy surface. The relight was kept on 7 of 10 pictures in
    the earlier round. It gives the product broad brightness while the original colour stays
    under strongly coloured light. Busy print at around 270 px tall can still trip the outline test.
  - A hand fix that moves the product leaves the plain paste with the put-back. It was kept on
    10 of 14 held products. A hand or prop in the shop photo leaves a gap in the product. Covering
    the same spot in the scene looked right on two measured photos, with 1.0 and 3.2 px fit error.
    The paste leaves the absent pixels missing when the spot is exposed.
  - For later pictures from a fitted shop photo, touching things keep one shared fit. A missed
    line-up sends all the things back to that shared fit. One fit for three jars had 6–10 px of
    drift, while individual fits measured 0.78, 1.30 and 1.23 px. Matching a look-alike thing to
    the wrong copy can go undetected. First pastes, true-size and in-scene pastes, and closer
    crops use their existing placement.
  - A naming model that calls the product a thing on itself leaves that area drawn. In the
    measured round this happened in 1 of 13 with the smaller model and 0 of 25 with GPT-6.2 Sol.
    A missed thing can be pasted over. Tracing too much can leave product pixels drawn, as on
    watch links inside a traced wrist. Tracing too little can paste over parts of a thing. Five
    named things need five traces. Food on a board and fibre beside a hand tool were measured
    only for naming, without a finished paste.

- **Drawing the product bare first still has limits.** Drawing a watch side the photos did not
  show got 0 of 1 right. A printed name appeared on the wrong side in 3 of 4 first draws, and a
  misplaced handle appeared twice. Four shots needed five redos. A description can contradict
  its own `on_product` box and put hands on the bare picture. The box was filled in 9 of 9 shots,
  and 7 of 9 still ended right. The board showed no clear gain across three shots and three tries
  per method. An early add call covered print in 1 of 3 tries, before the final keep-print line.
  In 20 prototype chats, `draw_product_shots` was called six times in three chats, compared with
  20 one-step drawings and 99 uses of shop photos. The prior panel failed the picture check on
  6 of 12 product shots. The two-call path is used by `draw_product_shots`. In 28 trials the
  one-step tool already got the hand tool's head proportions within 1.42–1.55, compared with
  1.45–1.57 in the two-call trial. This evidence comes from five products by hand, two in the
  code bench, and three with the Producer, with two or three pictures per case. [ADR 0037](adr/0037-draw-a-product-shot-bare-first-with-no-wide-guide.md)

- **A lone bare-first drawing can drift from other shots.** The one-step choice remains and its
  frequency on main is unmeasured. A one-shot call matches by the words and cast pictures, without
  a first shot of the same call for props and light. On the two by-hand pictures, background props
  were missing in one and thinner in the other. The added call took about 26 seconds before app
  overhead. A ring that one step drew right was 6 of 6 right with either method. Part 18 tested
  two requests for one product and three scenes of another, with two pictures per method.
  [Spec #1688 part 18](https://github.com/Julian-Win-Stack/adforge/issues/1688#issuecomment-7713719888)

- **With the naming call down, a hand fix is paid for and thrown away.** What lies on a
  pasted product is named by a vision model (`name_things_on_product`). When that call fails
  before the paste, a scene where a drawn hand comes to the product still runs the hand fix
  (`fix_hand_on_product`); if naming fails again on the fix's answer, the fix is not kept and
  the plain paste stands. The fix is not skipped on purpose: the gateway already retries each
  call, the second naming call can succeed where the first failed, and a skip would be one more
  branch for a path nobody has measured. How often the naming call fails is not measured; the
  `on_product_not_seen` and `hand_fix_not_kept` notices count it. (Spec #1688 part 17.5,
  2026-12-14.)

- **A checked take can still have findings.** The Producer can keep an imperfect clip and
  report the finding with the clean seconds. Each direct run has six starting pictures,
  six end pictures and up to four filmed tries. [H3 limits](h3-limits.md)

- **A gallery thumbnail cut off-centre can be kept as a second photo.** Every photo of the
  shop's own gallery list is kept, and two files count as copies only when their colour grid
  matches part by part (at most 8 apart per cell). A thumbnail the shop cut from an off-centre
  part of a big photo, rather than from its centre, top, bottom or sides, can miss that match,
  so the same shot is kept twice. Not measured on a real shop; the 12-product test on main
  looks for a photo kept twice. (Spec #1688 part 1.5, 2026-12-14.)

- **Redrawing only the product can leave a fault when something covers it.** In a test on
  three pictures of two products, a covered product's fault stayed in 2 of 2 product-only
  redraws (46 and 60 seconds). Drawing the product bare first fixed the same scene in
  2 of 2 pictures. On the other pictures, the redraw improved the proportions in 2 of 2
  tries and kept an already-correct product right in 2 of 2 tries. The rate of faults left
  by this fix on covered products in real ads is unknown. (Spec #1688 part 21, 2026-12-14.)


