# Reference

Details behind the [README](../README.md): the project file, how the images
look, and what the FreeCAD macro creates.

## Coordinates

- Metres everywhere; the FreeCAD macro uses millimetres.
- 0 / 0 / 0 is the project's local zero, usually the main door threshold.
  For a georeferenced scan (Swiss LV95) the app asks for it once.
- *Align to Building Axes* (Process menu) turns the project so the building
  lines up with the drawing axes; the north arrow follows.

## Point cloud formats

| Format | Notes |
|---|---|
| `.e57` | Leica's format; every scan's position is applied. Very large files are read in pieces, so memory stays low. |
| `.laz` | Compressed; smaller and faster than `.las`. |
| `.las` | Uncompressed. |

Scans are merged into one file before (for example in Cyclone Register 360).

## The project file

The app writes the project file for you. You can also edit it by hand:

```toml
[project]
name       = "My House"
cell_size  = 0.005     # metres per pixel (the app offers 2 to 10 mm)
files      = "My House ScanArc toolkit"   # the project's folder (set by the app)
output_dir = "My House ScanArc toolkit/Renders"
# panoramas = "scan.e57"   # 360 photos: an .e57, or a folder of 360 jpgs

[[clouds]]
name = "scan"
path = "cloud/scan.e57"   # relative to the project file

[[facades]]               # drawn left to right, facing the facade from outside
name   = "Nord"
points = [[x1, y1], [x2, y2]]
render_mode = "surface"   # colour surface; "xray" for the grey look

[[sections]]              # a cut: shows 2 m in front of the line by default
name   = "A - A"
points = [[x1, y1], [x2, y2]]
# w_front = 2.0 ; w_back = 0.10

[[plans]]                 # a floor plan between two heights
name     = "Erdgeschoss"
z_bottom = -0.10
z_top    = 1.20
# cut_z  = 1.00           # height of the bold cut line

[office]                  # who makes the drawings (Project settings > Office)
name     = "My Office"
company  = "My Office Ltd" ; contact = "Name" ; phone = "..." ; email = "..."
address1 = "Street 1" ; address2 = "1000 Town"
website  = "https://example.com"
language = "en"           # clients' login PDF: en, de, fr, it

[office.web]              # where panorama websites are hosted
url         = "https://example.com/panoramas"
server_path = "/var/www/panoramas"   # the same folder on the server
user        = "client"               # login name

[office.templates]        # own title blocks, relative to the project file
A3 = "My House ScanArc toolkit/Office/Title_A3.svg"
```

An own title block is an SVG like the built-in `Title_Block_A3.svg`: text
marked `freecad:editable="..."` is filled in by the macro (`ProjectName`,
`PlanNr`, `OfficeName`, `OfficeAddress1`, ... ; see the built-in file).
Keep its `NorthSign` and `Block_Scale_bar_50` / `_100` groups.

Each facade, section and plan can also set its own `cell_size`,
`render_mode`, `point_size`, `clouds` (which clouds to use), `building`,
`drawing_number` and `include_layout` (its own print page).

### Which look to choose

| Look | What you see | Good for |
|---|---|---|
| X-ray (`xray`) | grey, all points in the slab, dense = dark | sections, plans, most facades |
| Surface (`surface`) | the real colours of the nearest surface | facades, roofs seen from outside |

### Which pixel size to choose

| Drawing | Pixel size |
|---|---|
| Facade at 1:50 | 5 mm |
| Facade at 1:100 | 10 mm |
| Plan at 1:50 | 10 mm |
| Plan at 1:100 | 20 mm |

An image larger than 400 million pixels is made a little coarser on its own,
with a warning.

## What the FreeCAD macro creates

Everything lies flat (Z = -10 cm); work in the Top view. Images cannot be
clicked by accident; show or hide one with Space.

- **Floor plans** sit at their real position, on top of each other. Each
  has two crosses, *Datum A* and *Datum B*, at opposite corners.
- **Facades and sections** stand in a row above, each with its own Datum A
  and B and its section line. The black *Z0 Level* line marks floor height,
  so the same height lines up across all of them.
- **Placing a plan next to a facade:** duplicate the plan group, move its
  Datum A onto the facade's Datum A, then rotate around it until both
  Datum B crosses meet.
- **Re-running** the macro updates images in place and adds new ones. It
  never deletes anything and never touches what you have drawn. Elements
  removed from the project must be deleted in FreeCAD by hand.

## ScanArc tools for FreeCAD

File > Update FreeCAD Tools... does two things, after asking:

- It installs the **ScanArc button bar**: a small FreeCAD add-on (folder
  `Mod/ScanArc` in FreeCAD's data folder, one per FreeCAD version). The bar
  has one button per tool and shows in every workbench; View > Toolbars >
  ScanArc hides or shows it. The add-on folder is replaced as a whole on
  every update, so do not change files in it.
- It copies the same `ScanArc*.FCMacro` tools into every FreeCAD macro
  folder it finds: the one set in FreeCAD (Preferences > Macro) and the
  usual ones of FreeCAD and its Flatpak. Only tools of the same name are
  replaced; every other file stays (an old tool under a former name too;
  delete it by hand).

Restart FreeCAD afterwards.

## An element shows nothing

```bash
cloud2section probe House.toml Nord
```

prints where the scan's points are compared with the element's line, so you
can see whether the line misses the building.
