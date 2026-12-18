# Deadband — screenshot tour

Five pages of the real app, each wearing a different one of the six built-in
theme presets (Settings → Theme; every color is also individually
customizable). Step through them one at a time with the ◀ ▶ links on each
page — or start here:

**[▶ Start the tour — Rebinds](tour-1-rebinds.md)**

| # | Page | Theme |
|---|------|-------|
| 1 | [Rebinds — live controller view](tour-1-rebinds.md) | GameSir Red (default) |
| 2 | [Lighting & keyframe animations](tour-2-lights.md) | Violet |
| 3 | [Stick curves & deadzones](tour-3-sticks.md) | Cobalt |
| 4 | [G502 X — buttons & G-Shift](tour-4-mouse-buttons.md) | Emerald |
| 5 | [G502 X — onboard macro editor](tour-5-mouse-macros.md) | Slate (light) |

Shots are rendered from the app itself in demo mode. To regenerate the whole
set (screenshots, header, and gallery.gif) after a UI change:

```sh
python3 docs/screenshots/generate_shots.py
```

Or just the README header (`header.qml`): add `--header`. Its pattern and card
shadows need real graphics, so it's drawn inside an invisible KWin session
(`kwin_wayland --virtual`); without KWin it renders flat.
