# Interface review (2026-11-29)

A design review of the desktop app and the exported web page, made with the
front-end design guidelines. Items marked **done** are in the app (5 to 9 chosen by the user on
2026-11-30); the last one is a rule for new parts.

## What the interface is for

- **Subject:** architectural survey. Point clouds become facades, sections
  and plans; 360 photos show the place; measurements check sizes.
- **Who uses it:** a surveyor or architect at a desk, often for hours,
  switching between drawing elements and checking the scan.
- **Main job:** place a cut exactly, see the result, export it. Everything
  else (renders, conversions) should run quietly in the background.

So the interface should feel like a precise drawing tool: calm, light on
decoration, with colour used only where it carries meaning.

## Proposed design tokens

| Name | Colour | Used for |
|---|---|---|
| Graphite | #1F2124 | dark panels and the panorama frame |
| Drafting paper | #F3F4F1 | light canvas behind the plan and elevation |
| Selection blue | #3584E4 | the one accent: selected element, active tool, progress |
| Survey yellow | #F2C230 | measurements only (points, lines, the distance) |
| Error red | #E03C3C | failures only |

- **Type:** the system font (Cantarell / Noto Sans on Fedora), so the app
  looks at home on GNOME. Three sizes only: body 13 px, section titles
  13 px bold, the measured distance 22 px bold. Coordinates in the
  monospace face so digits line up.
- **Layout:** tools on the left, the drawing in the middle, parameters on
  the right; status and background work in one line at the bottom.

```
+-------------+--------------------------------+---------------+
| Clouds      | Plan | Elevation | Panorama     | Parameters    |
| Elements    |                                |               |
|             |          the drawing           |               |
|             |                                |               |
+-------------+--------------------------------+---------------+
| short notes (left)          task name  ========== bar (right) |
+---------------------------------------------------------------+
```

- **Principle:** spend the boldness in one place: the measurement. Survey
  yellow appears nowhere else, so a measured distance is the most visible
  thing on screen, like a tape on a drawing. Everything else stays quiet.

Check against generic defaults: the palette is not a cream-and-clay or
neon-on-black scheme, there are no all-caps labels, no numbered markers and
no decorative gradients; cards are used only where the app already groups
tools.

## Suggestions

1. **Done.** The status bar's right side shows the running task with a thin
   bar, and keeps the last result ("Export DXF done") until the next task.
   Short notes stay on the left.
2. **Done.** One verb per kind of work in the Process menu: Render, Rebuild,
   Convert, Pause/Resume, Cancel.
3. **Done.** While the preview loads, the empty canvas says "Reading the
   point cloud ..." instead of "Add a point cloud to see it here."
4. **Done.** The web page matches the app: one simple panel (Station,
   Measure, Export), no list of scans, the station name at the top left of
   the view, the same blue for the active tool, a visible keyboard focus.
5. **Done: one meaning per colour.** The station dots on the Plan tab
   use the same blue as a selected element, so they compete. Draw stations
   as small white discs with a thin blue ring, and keep solid blue for the
   selection.
6. **Done: measurements in survey yellow everywhere.** The web page
   already draws measured points in yellow; use the same yellow for the
   desktop crosshairs and lines, and a small yellow mark next to the
   distance in the panel.
7. **Done: the Parameters panel folds away when nothing is selected.**
   Today it shows an empty card. Folding it gives the drawing more room
   without adding any text.
8. **Done: the web page follows the visitor's light or dark setting**
   (the app already follows the system). Today it is always dark.
9. **Done: the web page's title** shows the project code
   ("RUE - Pano Viewer") so a client with several projects open can tell
   the browser tabs apart.
10. **Rule: one radius per level.** Cards 8 px, buttons 5 px, bars fully
    round. The app and web page are close to this already; keep new parts
    to it.
