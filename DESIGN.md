# VIGIL design system

Read before any change to a screen. New screens use only these tokens; if something new is needed,
add it here first. The source of truth in code is `C` and `s` in ios-app/App.tsx.

## Character
Calm, clinical-grade, for families of older people. Quiet dark surfaces, one accent (green = healthy /
go), color used only to carry meaning. Plain words, never engineering terms. Nothing blinks, bounces or
glows unless it means something (the LIVE dot, the box's light).

## Color (dark only, by choice: the app is used at night beside someone sleeping)
| Token | Value | Use | Contrast on card |
|---|---|---|---|
| bg | #050807 | page | - |
| card | #121A16 | grouped sections, cards (no outline) | - |
| cardHi | #18221D | floating things (toast), pressed rows | - |
| fill | #1E2924 | inputs, chips, secondary buttons | - |
| hair | rgba(255,255,255,0.07) | separators inside a section only | - |
| text | #F2F6F3 | primary text | 16.2:1 |
| sub | #A3B0A9 | secondary text | 7.9:1 |
| muted | #84918A | captions, chevrons, placeholders | 5.4:1 |
| green | #32D74B | the one accent: primary button, healthy, selected | 9.2:1 |
| red | #FF453A | falls, errors, destructive | 5.2:1 |
| orange | #FF9F0A | warnings, stillness | 8.6:1 |
| blue | #409CFF | links and text buttons | 4.9:1 |
| purple / teal | #BF5AF2 / #3DD6E3 | alert kinds only (bed, routine) | - |

Rule 60-30-10: bg and card are the 60/30; green is the 10. Only the main action is green.

## Type (SF Pro, the system font; scales with the iPhone's text size, capped at 1.7x)
| Role | Size / weight |
|---|---|
| Page title (pageTitle) | 34 bold |
| Section header (secHeader) | 22 bold |
| Sheet title | 20-22 bold |
| Body | 15-17 regular |
| Secondary (pageSub, notes) | 13-15 regular, color sub |
| Metric value (metVal) | 28 bold, tabular numbers |
| Caption / unit | 11-13, color muted |
| Button | 16 bold (primary), 15-17 (text buttons, blue) |
Inputs and body text are never below 15.

## Shape and space
- Corners: cards 20, grouped settings sections 14, inputs 12, buttons fully round (pill). Always
  `borderCurve:'continuous'` (iOS squircle). Inner radius = outer radius minus padding.
- Spacing: page side margin 16; inside cards 16-18; between sections 24-32; related items 8-12 apart.
- No outlines on cards or rows. Separators are hairlines inside a section, inset to the text.
- Shadows only on things that float above content (toast, sheet); never on cards.
- Tap targets at least 44 pt (minHeight 48 for tab items, 50 for primary buttons, hitSlop on small text buttons).

## Components (in App.tsx)
- `Sym` (SF Symbols), `Glyph`, `Check`, `TabIcon`: icons. Filled symbol when selected.
- `SheetBar` + `presentationStyle="pageSheet"`: every sheet. Close at top left.
- `toast(text, {detail, undo})` + `ToastHost`: results and Undo, instead of alerts.
- `haptic(kind)`: success / warning / error / selection, on real moments only.
- `s.btnPrimary` (green pill), `s.btnSecondary` (fill pill), `s.settGrp` (inset grouped section),
  `s.card`, `s.metCard`, `s.empty` (empty state: icon, one line, what to do next).

## Motion
Springs for things appearing (toast, success burst), 200-300 ms fades otherwise. Respect Reduce Motion
(`REDUCE_MOTION`): no decorative loops. Show progress for anything over 400 ms.

## Before shipping a screen
Squint test (headline, main button and the numbers still stand out blurred), 5-second test (a family
member can say what the screen is for), delete test (remove anything that does not change the message).
