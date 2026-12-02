# App style

Warm dark greys, white main buttons, one small brand colour (Ember), areas split by shade, soft shapes. The shared values live on `:root` in `frontend/src/styles.css`; use them by name.

1. Use six text sizes: `--font-size-12`, `--font-size-13`, `--font-size-14`, `--font-size-15`, `--font-size-17` and `--font-size-20`. 17 is only for the question on the Ideas card; 20 for headlines.
2. Use five corners: `--radius-6` for small marks, the logo and small pictures; `--radius-8` for rows, menu items and small buttons; `--radius-12` for cards, pictures, inputs, menus, popups and panels; `--radius-18` for chat bubbles, the message box and the Ideas card; `--radius-pill` for buttons with words and chips. Use `0` for square edges and `50%` for intentional circles such as ticks, dots and rings.
3. Split areas by shade. The session list and the right panel sit on `--bg-sidebar` (#141415), the chat on `--bg` (#0f0f10), with no line between them. A box on the ground gets a surface, `--surface` (#1b1b1d), `--surface-2` (#242427) or `--surface-3` (#2e2e32), not a border. Keep lines (`--border`, 8% white; `--border-strong`, 16% white) only between things of the same shade that must be told apart (rows of a table or list), around inputs and around floating things.
4. Put a shadow only under a floating thing: a menu or a dialog.
5. Use the brand colour `--accent` (Ember, #ff7a45; `--accent-soft` is the same at 26%) only on the logo, the progress ring and spinners, picked things (a chosen answer's tick, the open scene, a note mark, the words "Agent's pick") and the left edge of a notice that needs the owner. Never as a button's ground, never as an outline.
6. Make the main button of a screen white with dark ink: `--main-button` (#f2f2f3) with `--main-button-ink` (#111112), `--main-button-hover` on hover, and plainly grey when it cannot be pressed. Other buttons are grey-filled or outlined.
7. Draw the focus ring in `--border-strong`, 2px. The message box shows a thin strong line when focused, not a coloured outline.
8. Keep session list rows about 32px tall.

Text emphasis comes from `--text` (#ededee), `--text-2` (#a9a9b0) and `--text-3` (#77777f). Render the agent's bold text as bold and keep passage replies tied to the exact source words.

The stylesheet test (`frontend/src/styles.test.ts`) names every rule that uses another text size, corner or shadow, or the brand colour outside its marks. The video caption stylesheet follows the rendered ad's typography and scales with the clip.
