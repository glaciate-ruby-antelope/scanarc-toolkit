# ScanArc toolkit

ScanArc toolkit turns 3D laser scans of a building into 2D images that you
trace in CAD: floor plans, facades and cut sections. It also shows the
scanner's 360 degree photos, lets you measure in them and publishes them as
a private website for your client. It runs on Linux and is free and open
source.

This application is optimized for the BLK360 laser scanners from Leica Geosystems and the output of Cyclone Register 360 (BLK edition).

![The Plan view: floor plans, facades and sections placed on the scan](docs/screenshotPlanView.png)
The plan view lets you setup section lines and facades view.

**Download** the latest release: [Releases](https://github.com/glaciate-ruby-antelope/scanarc-toolkit/releases/latest).
Two files, pick one:

- `ScanArc-toolkit-<version>-x86_64.AppImage`: nothing to install. Right-click it,
  Properties, allow it to run as a program, then double-click it.
- `ScanArc-toolkit-<version>.flatpak`: double-click it to install it (Linux with
  [Flatpak](https://flatpak.org/setup/)); it then sits in your app menu.

To update, do the same with a newer release. The Flatpak from the command line:

```bash
flatpak install --user ScanArc-toolkit-<version>.flatpak
```

**Or build it yourself** (needs `flatpak-builder`; takes a while the first time):

```bash
git clone https://github.com/glaciate-ruby-antelope/scanarc-toolkit.git && bash scanarc-toolkit/packaging/flatpak/build-flatpak.sh
```

## How it works

1. **Import** one or more point cloud (`.e57`, `.las` or `.laz`) or a set of 360
   degree photos.
2. **Place** your floor plans, facades and sections on the scan, seen from
   above and from the side.
3. **Get 2D images** of each slice of the point cloud, as an "X-ray" in grey
   (you see through the walls) or as the real coloured surface. They render
   by themselves in the background.
4. **Draw in CAD.** A FreeCAD macro puts every image at its true position
   and scale, ready to trace. DXF (other CAD programs), IFC (BIM) and plain
   images are also available.

## FreeCAD integration

- **Every image in place.** One macro loads all rendered images at their
  true position and scale: plans from above, facades and sections laid out
  beside them on one flat sheet, each in its own group (folder) ready for tracing.
- **Update any time.** Add or change elements, render again and re-run the
  macro: the images are replaced or added, and what you have drawn stays
  untouched.
- **Ready-made print pages.** Each element can get its own A3 or A1 page
  with a title block, drawing number, scale and north sign.
- **Useful tools.** A ScanArc button bar with click to Trim, convert to Draft Lines, Surface
  to Space (for adding surfaces and schedule to door, windows and rooms), Light/Dark converter for switching theme, Export PDF and Export DXF.

![FreeCAD: a floor plan traced over the render, with its print page and the ScanArc button bar](docs/screenshotFreeCAD.png)

## Requirements

Tested with point clouds of about **400 million points on a computer with
32 GB of RAM**. Bigger `.e57` files are read in pieces, so they need more
time rather than more memory; very big `.las`/`.laz` files may not fit.

---

![The Elevation view: floor plan heights and cut line](docs/screenshotElevationView.png)
In the elevation view choose the height of each floor and set separate regions for half levels floors.

![The Panorama view: 360 degree photos with measurements](docs/screenshotPanoramaView.png)
View panorama images from .e57 or directly as jpg, if the position for each scan is provided they will be overlayed as blue dots.

![Aligning the scan to the building's axes](docs/screenshotAlignement.png)
Rotate the scan for orthogonal orientation. The north signs are automatically updated.

---

**Install and use:** see the [user guide](docs/user-guide.md). Details of
the project file and the FreeCAD macro: [reference](docs/reference.md).

## Disclaimer

This app was 100% "vibe coded": it was written by an AI (Claude), and no
professional programmer has checked its code. It may contain errors that
delete or damage your files, install viruses or harm your computer in
other ways. Use it at your own risk and keep backups of your
data. I take no responsibility for any damage this app may cause to your
computer, your files or your work.

## Licence

[GNU AGPL v3.0 or later](LICENSE): you may use, change and share it, but
changed versions must stay open source under the same licence. It comes
without any warranty. The app builds on many open-source projects; their
licences are listed in [THIRD_PARTY_LICENSES.md](resources/THIRD_PARTY_LICENSES.md)
and in the app (About, then Third-party licences).

The To Draft Lines tool is based on an idea by ChrisCrusoK
([FreeCAD forum](https://forum.freecad.org/t/2d-shape-to-draft-lines-ref-fcb-lounge-interm-tut-part3/93252)).
Thank you.
