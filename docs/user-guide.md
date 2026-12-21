# ScanArc toolkit: user guide

How to use the app, step by step. Back to the [README](../README.md);
the project file and the FreeCAD macro are explained in
[reference.md](reference.md).

## Install

ScanArc toolkit comes as a Flatpak, which runs on any Linux system.

**Without installing:** download the `.AppImage` file of the
[latest release](https://github.com/glaciate-ruby-antelope/scanarc-toolkit/releases/latest),
right-click it, Properties, allow it to run as a program, and double-click
it. Keep it anywhere; to update, replace it with a newer one. It does not
appear in the app menu by itself (the app Gear Lever can add it). From the
command line it also works as `./ScanArc-toolkit-<version>-x86_64.AppImage
--cli run project.toml`.

**Installed:** download the `.flatpak` file of the
[latest release](https://github.com/glaciate-ruby-antelope/scanarc-toolkit/releases/latest)
and double-click it: your software centre installs it, with what it
needs from Flathub. To update, download a newer release and double-click
it again (there are no automatic updates yet). From the command line:

```bash
flatpak install --user ScanArc-toolkit-<version>.flatpak
```

**Or build it yourself:**

```bash
sudo dnf install -y flatpak-builder       # once
bash packaging/flatpak/build-flatpak.sh   # builds and installs it
```

The app then appears in your desktop's menu as **ScanArc toolkit**. The
build also leaves a file `ScanArc-toolkit-<version>.flatpak`; copy it to
another computer and double-click it there.

## Getting started

1. **New project.** File > New, and choose where to save the project file
   (for example `House.toml`).
2. **Add a point cloud.** Click *Add point cloud*. A preview of the cloud
   appears from above (Plan tab) and from the side (Elevation tab).
3. **Set the local zero** (only for georeferenced scans, LV95). The app asks
   for it: usually the main door threshold. It becomes 0 / 0 in your
   drawings.
4. **Draw the elements.**
   - *Add facade* or *Add section*, then drag a line on the Plan tab.
     Facades are drawn from left to right as you face them from outside.
   - For a floor plan, drag a band on the Elevation tab: its bottom and top
     heights.
   - Adjust with the handles, or type exact values in the Parameters panel
     that opens on the right when an element is selected.
   - Ctrl+C and Ctrl+V copy and paste the selected elements (also in the
     Edit menu and the right-click menu, beside Duplicate).
5. **Let it render.** Images render by themselves in the background after
   each change. Process > Render All Images Again re-renders everything.
6. **Export.** File > Export > FreeCAD Macro (or DXF, IFC, Images).

### In FreeCAD

1. Open FreeCAD and run the macro: Macro > Macros..., pick
   `House.FCMacro`, Execute.
2. Work in the Top view (numpad 2). Plans, facades and sections lie flat,
   each in its own group.
3. Double-click a group to draw into it with the Draft tools; double-click
   the document name when you are done.
4. After new renders, run the macro again. It updates the images in place.

ScanArc toolkit also brings small FreeCAD tools: Trim, To Draft Lines,
Surface to Space, Light/Dark, Export PDF and Export DXF. **File > Update FreeCAD Tools...**
puts them into FreeCAD as a **ScanArc button bar** that shows in every
workbench, and also into Macro > Macros.... Restart FreeCAD afterwards. Run
it again after updating ScanArc toolkit to get the newest tools.

Shortcuts in FreeCAD: **Q** Trim, **X, L** To Draft Lines, **X, S** Surface
to Space, **X, D** Light/Dark, **X, P** Export PDF, **X, X** Export DXF (press
X, then the letter). Change them in FreeCAD under Tools > Customize > Keyboard.

To Draft Lines turns a selected rectangle, polygon or wire into separate
Draft lines. The idea comes from ChrisCrusoK's
[2D-Shape to Draft-lines](https://forum.freecad.org/t/2d-shape-to-draft-lines-ref-fcb-lounge-interm-tut-part3/93252)
macro on the FreeCAD forum, which follows Tom's FreeCAD Draft course by
FCB Lounge. Thank you both.

More details: [reference.md](reference.md).

## The window

```
+-------------+--------------------------------+---------------+
| Clouds      | Plan | Elevation | Panorama     | Parameters    |
| Elements    |                                |               |
|             |          the drawing           |               |
+-------------+--------------------------------+---------------+
| short notes                      task name   ================ |
+---------------------------------------------------------------+
```

- **Plan** shows the scan from above, with a north sign in the top right
  corner, **Elevation** from the side, and
  **Panorama** the 360 photos. On the Panorama tab, the left panel holds the
  photo tools and the Parameters panel folds away. **Ctrl+1**, **Ctrl+2**
  and **Ctrl+3** switch between the three tabs.
- **Background work** (preview, photo conversion, renders, exports) shows at
  the bottom right: the task's name and a thin progress bar. When it ends,
  the same place says "Rendering done" or "Exported FreeCAD macro". Click it
  to see the element rendering now and the list of what is queued. When
  everything is done, it lists what was exported and where.
- Questions and messages close only with their buttons, never by a click
  beside them. File choosers stay above the main window.
- Work always runs in this order: the preview first, then the 360 photos,
  then the images. **Process > Pause Background Work** freezes everything
  where it is; **Cancel Running Task** stops it.

## 360 photos

- A project shows photos from an `.e57` file that contains them (often the
  scanner's own export) or from a folder of 360 `.jpg` files (BLK360, with
  their `.txt` files).
- An `.e57` with photos is converted once, by itself, after the preview.
  That takes a few minutes for a large scan.
- 360 `.jpg` photos are a project of their own: they are never shown
  together with point clouds. The app asks before mixing them.
- **Measure** has four icons: a crosshair for one point (its elevation), a
  vertical line for the height between two points, a horizontal line for the
  distance between two points, and a bin that
  removes the measurement and puts the tool away. Hold the mouse on an icon
  to read what it does. A point shows its height above (+) or below (-) the
  local zero, and its altitude when the project is georeferenced. The
  coordinates, in project and LV95 values, are folded below. Measurements
  are always yellow; nothing else is.
- **Visibility** (under Station) shows the blue circles of the scan positions up to
  that distance, from 0 to 30 m; at the far right it shows them all.
- **File > Export > Export View as JPG** (Ctrl+J) saves the photo on screen,
  without the blue circles, into the project's `Screenshots` folder.
- **File > Export > Export Web...** makes a private website of the photos. You only type a
  short project code; the website and the client's login PDF are written
  into the project's `Web` folder. The page looks like the app's Panorama
  tab, follows the visitor's light or dark setting, and speaks the
  visitor's language (English, German, French or Italian; add `?lang=fr`
  to the address to choose one). Upload the whole folder, including its
  hidden `.htaccess` and `.htpasswd` files. The web address, server folder
  and login name come from your office (see below).

## Your office

**Project settings > Office** holds who makes the drawings: name, address,
phone, email and website, the language of the clients' login PDF, where
your panorama websites are hosted, and, if you like, your own title blocks
(SVG) for A3 and A1. Without your own, the built-in title block shows the
office's name and address.

- **Save as office** keeps the details for other projects; then choose it
  from the **Office** list in any project. Tick **Default for new projects**
  and every new project, and every project without an office, starts with it.
- Each project keeps its own copy (and copies your title blocks into its
  folder), so it exports the same on another computer.
- **Export...** saves the office as a file (for a colleague or the office
  server); **Import...** adds one.

## Where files go

Everything ScanArc toolkit makes goes into one folder next to the project file:

```
House.toml                  your project file
House ScanArc toolkit/
    Renders/                the rendered images
    CAD/                    FreeCAD macro, DXF, IFC
    Images/                 exported copies of the images
    Panoramas/              converted 360 photos
    Screenshots/            views saved as JPG
    Web/                    client websites and their login PDFs
```

Your point clouds, your 360 photo folders and your FreeCAD file (`.FCStd`)
stay where you keep them. Projects made with older versions move into this
layout the next time you save them; run the FreeCAD macro once afterwards so
FreeCAD finds the images in their new place.

Projects started before the app was renamed keep their folder named
"House Cloud Viewer". Nothing needs to change.

## Command line

The same work can run without the window, for example on a server:

```
cloud2section init  "My House" scan.e57        new project file
cloud2section run   project.toml               render everything
cloud2section run   project.toml --only nord   render one element
cloud2section probe project.toml nord          why is this element empty?
cloud2section info  project.toml               what the project contains
cloud2section export dxf|ifc|macro|images project.toml
cloud2section export web project.toml --code 001
cloud2section pano import scan.e57             convert an .e57's 360 photos
```

In the Flatpak, start it with
`flatpak run --command=cloud2section com.scanarc.Cloud2Section ...`.

## Building from source

You need Rust ([rustup.rs](https://rustup.rs)).

```bash
cargo run --release --manifest-path rust-gui/Cargo.toml -- [project.toml]   # the app
cargo build --release --manifest-path rust-cli/Cargo.toml                   # the command line
```

Tests: `cargo test --release` in `rust/`, `rust-cli/` and `rust-gui/`.
Notes for developers are in [CLAUDE.md](../CLAUDE.md) and the `docs/` folder.
