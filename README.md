# FreeWorks 0.5.3 release candidate 2, revision 1093

FreeWorks adds a ribbon, feature tree, sketch tools and property panels to FreeCAD 26.3. This Windows evaluation build is for testing on copies.

**To start FreeCAD without FreeWorks**, choose **Options > General > Switch to Stock FreeCAD... > Switch at Next Start**. Save your work, close FreeCAD normally and reopen it.

**If FreeCAD exits before you can open Options**, wait until FreeCAD is closed. In the installed `Mod/FreeWorks` folder, create an empty file named `ADDON_DISABLED` next to `InitGui.py`. Use uppercase letters and no extension. Check for a hidden `.txt` suffix. Restart FreeCAD. [Find the folder and turn FreeWorks back on](docs/INSTALL.md#disable-freeworks).

Read the [release notes and limitations](RELEASE-NOTES-0.5.3.md) first. Native parts, assemblies and drawings have experimental support. Keep original files and use FCStd for editable work.

## Install from source

For isolated testing, extract the archive so the test profile contains `Mod/FreeWorks/InitGui.py`. Start FreeCAD with that profile. Keep existing profiles and add-ons separate. See the [installation guide](docs/INSTALL.md) for folder locations. The public repository and earlier releases may contain different versions.

## Getting started

Create a part and start a sketch. Try Line or Circle and type a length or diameter with an explicit unit in the left panel. See [First 15 minutes](docs/FIRST-15-MINUTES.md). Fresh profiles use Recolored FreeCAD. Choose Icons V2 — classic in Options for the earlier icon set.

[License](LICENSE) · [Third-party components](THIRD-PARTY.md)

Use the [bug report form](https://github.com/PlasticBuild/FreeWorks/issues/new?template=bug_report.yml) for problems. See the [field guide](docs/FEEDBACK-TEMPLATE.md) for details.
