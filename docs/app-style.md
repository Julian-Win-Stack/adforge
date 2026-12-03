# App style

Warm dark greys, a soft Ember light behind the chat, white main buttons, Ember on the things you touch, a title font, areas split by shade and soft shapes. The shared values live on `:root` in `frontend/src/styles.css`. Use them by name.

1. Use eight text sizes, `--font-size-12`, `--font-size-13`, `--font-size-14`, `--font-size-15`, `--font-size-17`, `--font-size-20`, `--font-size-32` and `--font-size-52`. Use 17 for the brand name only. Use 20 for headlines and the question on the Ideas card. Use 52 only for the first-screen headline and size it down to 32 at 720px and under.
2. Use five corners. Use `--radius-6` for small marks, the logo and small pictures, `--radius-8` for rows, menu items and small buttons, `--radius-12` for cards, pictures, inputs, menus, popups and panels, `--radius-18` for chat bubbles, the message box and the Ideas card, and `--radius-pill` for buttons with words and chips. Use `0` for square edges and `50%` for intentional circles such as ticks, dots and rings.
3. Split areas by shade. The session list and right panel stay flat on `--bg-sidebar`. The chat sits on `--bg`, with `--glow` and faint film grain fixed at its top. The message box and the open Ideas card lift off that ground with `--box-ground`, a thin `--border-strong` edge and `--shadow-box`. Small things on the chat ground, including the owner's bubble, link chips, suggestions, the folded Ideas card and the finished-ad card, get a thin `--border` edge.
4. Put shadows under floating things such as menus, dialogs and the Reply pill and popup. The message box and open Ideas card get `--shadow-box`. The logo and ready send button get their named Ember shadows.
5. Use Ember on the logo, progress rings and spinners, a chosen answer's ground, edge and tick, the open scene, note marks, the Agent's pick pill, the Ideas card's progress bars, the active chat's dot, the ready send button, the New chat plus, links, the word “making” in the first-screen headline, the left edge of a notice that needs the owner and reply marks. Keep outlines and the grounds of buttons with words free of Ember.
6. Use `--main-button` with `--main-button-ink` for the main button of a screen, `--main-button-hover` on hover and grey when disabled. The round send button is the Ember button. Other buttons are grey-filled or outlined.
7. Draw the focus ring at 2px in `--border-strong`. Give the message box a `--border-strong` edge at rest and a `--border-focus` edge while focused.
8. Keep session list rows about 32px tall.
9. Use Inter for reading text, buttons and labels. Use `--font-display` for the brand name, the top bar's chat title, the first-screen headline, the question on the Ideas card and the ads panel title. Set titles at weight 600 or 700 with slightly tight letter spacing.

Text emphasis comes from `--text`, `--text-2` and `--text-3`. Render the agent's bold text as bold and keep passage replies tied to the exact source words.

The stylesheet test (`frontend/src/styles.test.ts`) names every rule that uses another text size, corner or shadow, or an Ember value outside its approved marks. The video caption stylesheet follows the rendered ad's typography and scales with the clip.
