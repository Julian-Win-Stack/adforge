# Limitations

Things AdForge doesn't do yet, on purpose. Don't build these without Julian's go.

## Can't do (told to the producer)

- **Can't do:** Captions use automatic timing and fixed styling. Titles, labels and the end card can be changed through the words page.
- **Can't do:** Logos and other pictures on the words page must come from retained shop branding or the library. Spoken lines are English.
- **Can't do:** Exact length. Offer fewer scenes or shorter lines and report the resulting length.
- **Can't do:** Stop a clip once filming starts. It still finishes and is paid for. Change the next try instead.
- **Can't do:** Side-by-side versions. Offer Make a copy after completion.
- **Can't do:** Follow a reference ad by link alone. Attach a video file within the watch limit of 3 minutes. For a video link, the Producer asks for the attachment. It picks the music mood without hearing the reference music. It follows the shot structure with straight cuts. Transitions, split screens and speed changes are unavailable. The video model receives none of the reference footage. The cut detector can miss a slow cross-fade or split a shot at a flash or very fast movement.

- **Can't do:** Compare more than five product links at once. Ask which links to compare. Every ad in a chat uses the chat's product. A second item can be joined to it, from its product page or from the owner's photos of it, when the owner wants the two shown together. A comparison can advise on other products, and a different product gets an ad in a chat of its own, which the app opens by itself: for a link the owner sends it looks at the page first, and for a product they only name call find_product. Never ask the owner to open one.

- **Can't do:** Change the product's size with the named part fix. If its size is wrong, redraw the shot at the right size. When no real photo shows the part, change the shot to keep it out of view.

## Audio across clips

- On-set sound belongs to each clip. An ad cannot share room sound across clips.
- H3 makes speech with the clip. AdForge cannot lip-sync a separate voice track to saved footage.

## Developer notes

- **Minimum footage.** Every video scene still in the plan needs a kept clip before the ad can
  join. If the Producer takes scenes out and fewer than half the saved video-scene count play,
  the join goes ahead and its answer names the shortfall. Text-only scenes and the end card
  do not count toward that number.

- **A joined page or item** ([ADR 0059](adr/0059-two-products-shown-together-are-one-product-with-two-pieces.md)) is built and tested only for two clothing items worn together by one person. It can't be taken out of a chat again: the owner starts a new chat. Sizes, options and the shop's price come from the first page only. A shot that shows the pieces without a person wearing them is drawn from its one photo. Whether a product is tiny is measured on the first item only. An item drawn small can still fail its check after its redraw, as in a one-item ad: in two real runs (207 and 326 px, then 377 px on the longer side) no small item passed after it (2026-12-23).

- **A clothes ad cut in the same answer that makes its music.** The app tells the Producer the music's beats at its next turn. When the Producer makes the music and sets the cuts in one answer, the beats come after those cuts. The answer to the cuts still says how far each one is from a beat when the beats are saved, so the Producer can cut again. It didn't happen in the 5 test ads. (Spec #2160, 2026-12-29.)

- **Shop logo:** A logo found on the product page goes to the Producer as its own picture.

- **Product-shots ads show the shop's model as photographed.** A product photo with the shop's own model is used as it is, face included, with no face swap and no made-up person. Only when the owner asks for a made-up person is one created and swapped into the scenes whose photo shows the model, and only those scenes are made again. Person-talking ads still swap every stranger's face for the presenter. (#775, 2026-11-27.)

- **A real picture can only show the product it contains.** A model would invent product beyond a cut edge, so drawing around or extending beside that edge is refused. The Producer reads this limit in the real-picture list and sees the cut edges named before filming. Movement inside the picture can keep the product as photographed. (#1850, #1876.)

- **A note can fix a wrong guess.** An ad needs a readable page and a product photo before it can start. Changing the voice or refilming an old version requires the owner's agreement. (#662, 2026-11-15.)



- The start-picture judge checks the product and the objects it touches. It does not catch a wrong background object, such as a toilet that isn't a normal toilet (4 graded cases, 0 of 5 caught by every model tried, Oct 10).
- **A check cannot guarantee a fix worked.** The Producer can inspect the new picture or clip through `see`. Code shows the new ad with the change it made (Route B step 1, 2026-10-11). The judge checks the new starting picture or clip for the change (#131, 2026-10-13).
- **An asked change closes on a scene after three tries.** It stays closed there for the rest of the session. A successful try counts too. If later remakes undo the result, requests to fix it again can use up the remaining tries. The count covers changes filed as scene notes. Editing the plan and filming can still happen outside that count. [How asked changes work](how-it-works.md#asked-changes)
- **A new line's clip is made again.** When the shop owner changes what a scene says, the scene keeps its starting picture and how its clip moves, but its voice, transcript and clip are made again. Planning checks report length problems on the new line. Filming a scene still requires the line to fit in one clip. The Producer can split the scene or revise the line before filming. (Route B step 1, #138, 2026-10-12. Julian confirmed keeping the picture on 2026-10-17.)
- **Owner photos guide a scene's starting picture.** A photo sent with a scene note enters the library and can guide the Producer's work on that scene. In a talking scene it guides the product she holds or shows, or the action the owner asks for; it is never sent raw to the video model. (#552, 2026-11-11.)
- **The shot's plan needs to match how the product is used in the source photo.** Starting a product shot from a photo helped when the new plan chose a matching photo. In the prototype, old saved plans written for product-alone references still steered the drawing away from the source photo. Starting from a chosen photo applies to `draw_product_shots`. `draw_scene_picture` still uses its existing references. (#1783, 2026-12-16.)
- **Owner videos are watched into moments.** A video sent in the chat or with a scene's note is watched into moments, and a moment can be a movement reference for a B-roll or talking scene. When the owner asks for it, a stretch of their video can also play in the ad as it was filmed (an owner footage shot, `use_owner_footage`; spec #1608); a video too long to watch still can, when the owner names the seconds. The video model takes at most 3 pieces of 2 to 15 seconds, 15 seconds in all. Videos over the watch limit (3 minutes today) aren't watched; the owner is told why and the ad continues without the video unless the owner names seconds to play as filmed. (#551, 2026-11-11.) Size isn't limited, only length: the chat takes a video of any size up to a 2 GB safety stop, the same as the never-ending fetch stop below, and stores an H.264 copy scaled down only as far as it still covers the ad's 1080 x 1920 frame (`backend/jobs/owner_video_shrink.py`). A WebM is stored as it was sent, since WebM can't hold H.264, and so is a video over the watch limit. The copy is CRF 18 at preset medium, so it looks like the source (Julian, 2026-12-11). An upload still going when the backend restarts for a deploy is cut off, and the owner sends it again. (#1612, 2026-12-11.)
- **A photo of something other than the product, sent before the ad is planned, isn't added.** Before the plan every photo is a product photo. A photo of something else is left out with a plain reason; the ad continues with its product photos. (Julian 2026-10-15 17:55.)
- **About half the B-roll prompt-writer rules were never graded.** A rule is one sentence in the instructions the prompt writer or the planner gets. "Graded" means Julian watched a clip or picture made under it and said good or bad. The rules below came from a design talk or an audit, and no clip made under them has been graded. They may help, hurt or do nothing. Dropping them one at a time and grading enough ads to tell is about 20 rules times several ads at $1.40-3 each plus grading time, so it is not done now. They stay as they are; a rule that shows up behind a graded fail in round 5 or later gets tested then. Full list with marks: the "How a B-roll scene is made" page (Oct 17). Never graded: "shows" decides which movement is filmed; show the product, don't describe its looks; never write "no sound", "no speech", "no text"; follow the producer's note, owner chat for wishes, facts only from what is shown; take only the product from the chosen photo, the setting in words; an unusual pose is said once with its effect on the label; owner clean copies win over other pictures; putting the product on before a tool is never filmed; a screen result has no numbers or words; showcase shows no result the page doesn't prove; three kinds, no fit means not B-roll; a finishing step never gets its own scene; a B-roll line has at least about 10 words; at most 5 pictures per scene; the product-category guide; clip from a note keeps the picture and changes only the movement. (Decided 2026-10-18; the judge-remake writer's rule went with the remakes, Oct 19.)
- **I have sometimes hardcoded a rule in a prompt when one product failed.** That fixes the one product, does nothing for the next, and can break others. The right way: find the cause behind the fail, check it holds for more than one product, and fix that cause with a rule that would be true for a product never seen. (Julian 2026-10-18.)
- **Some shops can't be read at all.** In the Oct 19 test of 126 product pages, 12 gave no photos: TikTok Shop and Firecrawl refuse each other, and Chewy, Target, Temu, an Amazon page and a few small shops showed our reader a block or robot-check page instead of the product. Their ads can't be made from the link today; asking the owner for the page text and photos is designed separately. (Page photo + video picking, 2026-10-19.)
- **YouTube demos need the download fallback and must be picked from the product page.** The picker takes videos alongside the product photos or in the product page's customer sections. Direct downloads from the server fail on YouTube (Oct 19 and Nov 3, 2026). When `APIFY_TOKEN` is set, a picked YouTube video that our own fetch cannot download can go through Apify if it fits the watcher’s duration limit and the page’s download allowance (#1842). A video without a file stays as a link and thumbnail when available. Other embedded players (Vimeo, Wistia, Vidyard) and page HLS streams (`.m3u8`) use the existing download path (#300, #1800). A DASH stream (`.mpd`) in a `<video>` is still unsupported.
- **Page videos over 20 minutes are skipped.** The developer notice identifies the video and gives its length. Page videos over 3 minutes and up to 20 minutes are watched whole at one still per second, so a quick action can fall between stills. Fetching a page video stops at 2 GB or 10 minutes as a safeguard against links that never end, such as live streams. (#1841.)
- **A page the reader can't open needs the shop owner's paste.** When the page can't be fetched, or its text is a loading screen, cookie wall, bot check or error page, the shop owner pastes the page's text and attaches its photos in the page panel, or sends a working link. The app doesn't make such shops readable itself, and the shop owner can't send videos there. (Julian 2026-10-19.)
- **An ad can't start with no product photo.** The page panel needs at least one photo, unless only a link is pasted, until the build that draws the whole product from the page text for the shop owner to approve. (Julian 2026-10-19.)
- **A polished photo is a close copy.** The shot's product and framing may change even though the request asks the picture model to preserve them. The Producer gets the number of the original to compare. The 250-real-pixel polish threshold comes from tests on one product. (#1854.)
- **The models invent product parts or states the pictures do not show.** The Producer is told to plan the closest shot the available photos support, make the ad, and tell the owner at delivery which photo would make their requested shot possible. A request that still asks a model to show an unseen part can give the product the wrong appearance. (Spec #1776, 2026-12-16.)
- **A thin, hand-held product can be filmed being used without being told how it is held.** The planner films an everyday use anyone can picture without asking, but its plan names only the use, not which hand holds what and what moves. For a thin thing held in both hands, the video model can then draw it wrongly, such as one strand turning into two. The planner now chooses the ordinary way to hold and move it without asking. (#662/#663; fixed, not tested in a real run yet.) (Planner general rules build, Julian 2026-10-19 19:34.)
- **After a failed assembly the shop owner can't ask for it again.** A healthy ad is put together by itself once its last scene is made. If putting it together fails for another reason (ffmpeg, a full disk, an app error), asking for it again in the chat plans no change and wakes nobody. (Round 6 dead ends; Julian 2026-10-22 19:18 "just skip".)
- **A colour mark doesn't stop a wrong-colour picture.** The plan marks the photos that show the product in the ad's colour, and the picture's writer is told them and the colour, but any product photo can be picked, and nothing checks the picture's colour. A wrong colour is fixed with a note. Add a check only after a graded failure. (Colour as advice, Julian 2026-10-22 19:17.) Narrowing by **product option** (#780) is a hard filter where the colour mark is advice: once the shop owner picks an option on the plan card, photos labelled as another option are never offered to the Producer, side picker or end card. It doesn't stop a wrong colour within the chosen option, a photo the picker or labelling call labelled with the wrong option, a look frame from a page video (it records no option, so it stays usable for every option), or a picture the producer makes from its own words.
- **A photo a page no longer shows stays.** A page read again only adds the photos the job doesn't have; it never removes one, so a wrong old link's photos stay until a later agent can clean up and plan again. (Julian 2026-10-22 19:01.)
- **The words page runs offline.** It uses HTML and inline CSS, shipped fonts, library pictures, and retained shop branding. Its end card plays over music alone. Ads without a words page use scene overlays and the end card from parts.
- **An empty brand isn't checked against the page.** A page whose text never writes its brand, such as Krave Beauty's cleanser page with "KraveBeauty" only in its link, plans with no brand, and its last line needn't say one. Code can't tell that page from one whose text does write the brand, so a plan that leaves the brand empty for such a page isn't sent back, and its ad may never say the brand. (#423, 2026-11-06.)

- **A plain shop photo's new place keeps the photo's view.** The product appears only in the view a shop photo has, so a shop with few photos gets few different product views. Product areas the same colour as the photo's background (a white label on white) are not pasted and stay the picture model's copy there. Words or a logo the shop printed over the photo's background may be pasted back as if they were product. Only the first frame and a pinned last frame are real pixels; the video model draws the product in between. (#1506, #1510, 2026-12-10.)

- **The shop's real product pasted into a scene keeps some of its photo.** It keeps the view
  it has in the shop photo: code may turn it in the frame to follow the model's copy, but never
  shows another side of it. A stand-in covers the model's copy with the surface beside it, which can
  show on a busy surface (a pattern, a weave). The relight was kept on 7 of 10 measured pictures;
  on the rest the plain paste stays, with the photo's own light. The relight's outline test can also refuse a
  relight that moved nothing when the product has a busy print and is about 270 px or more tall
  (edges inside the print fit a slightly smaller outline better); found Dec 13, held for
  Julian's call. Clips pinned to a close picture
  made from the real product held it in 8 of 10. When a fixed last frame does not fit, a 2 to
  4 second clip helps if the product stays large and unobstructed, facing the same way. A product
  used, bent, worn as cloth or held in a closed hand stays drawn. (Spec #1640, ADR 0035 and ADR 0046.)

- **A checked take can still have findings.** The Producer can keep an imperfect clip and
  report the finding with the clean seconds. Each direct run has six starting pictures,
  six end pictures and up to four filmed tries. [H3 limits](h3-limits.md)

- **A gallery thumbnail cut off-centre can be kept as a second photo.** Every photo of the
  shop's own gallery list is kept, and two files count as copies only when their colour grid
  matches part by part (at most 8 apart per cell). A thumbnail the shop cut from an off-centre
  part of a big photo, rather than from its centre, top, bottom or sides, can miss that match,
  so the same shot is kept twice. Not measured on a real shop; the 12-product test on main
  looks for a photo kept twice. (Spec #1688 part 1.5, 2026-12-14.)

- **A video sent to a shop as an attached file gets no follow-up**, by itself or on To send:
  attachments aren't kept, so the app sees no video in that email. A watch link, a Drive link or
  an .mp4 link is seen. (Spec #2174 review, 2026-12-30.)
