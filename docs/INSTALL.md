# Install, disable or update FreeWorks

This Windows evaluation build targets FreeCAD **26.3**. Linux and macOS support remains unverified. Use a separate test profile and copies of your files.

## Disable FreeWorks

**To start FreeCAD without FreeWorks**, choose **Options > General > Switch to Stock FreeCAD... > Switch at Next Start**. Save your work, close FreeCAD normally and reopen it.

**If FreeCAD exits before you can open Options**, wait until FreeCAD is closed. In the installed `Mod/FreeWorks` folder, create an empty file named `ADDON_DISABLED` next to `InitGui.py`. Use uppercase letters and no extension. Check for a hidden `.txt` suffix. Restart FreeCAD.

FreeCAD checks this file before loading the add-on. You can leave the add-on folder and your preferences in place. If the marker already exists, leave it alone and check that you found the profile and copy of FreeWorks that FreeCAD actually uses.

- **Find the folder.** Look in the profile where you installed FreeWorks. Use the folder containing both `InitGui.py` and `swstyle`. On Windows a common location is `%APPDATA%\FreeCAD\v26-3\Mod\FreeWorks`. On Linux, show hidden files and look under the FreeCAD data directory in `~/.local/share` (for FreeCAD 26.3 usually `~/.local/share/FreeCAD/v26-3/Mod/FreeWorks`). Sandboxed applications and custom profiles can use different locations. If the Python console opens, enter `App.getUserAppDataDir()` and look under `Mod` in the returned folder.
- **Turn it back on.** With FreeCAD closed, rename only the `ADDON_DISABLED` marker you created manually or through the switch to an unused name such as `ADDON_DISABLED.off`. Start FreeCAD again.
- **If the list looks empty.** This candidate also offers **Tools > Add-Ins... > Switch to Stock FreeCAD...**. FreeCAD’s own **Addon Manager** is a separate catalog. A manually installed copy can be active even when that catalog has no entry for it; see [FreeCAD's Addon Manager](#freecads-addon-manager) to list it there if you want.

If the crash continues with FreeWorks disabled, record which copy you disabled, the FreeCAD version, your operating system and when the crash occurs. Remove personal paths before sharing any logs.

## Manual installation

1. Use the ZIP supplied for this evaluation. For a published build, choose a compatible package from [GitHub Releases](https://github.com/PlasticBuild/FreeWorks/releases).
2. With FreeCAD closed, extract the add-on into an empty test profile’s `Mod` folder. Check that the result is `Mod/FreeWorks/InitGui.py`, with just one FreeWorks folder. Keep any previous version backed up outside `Mod`.
3. Start FreeCAD with that test profile. See the [first sketch walkthrough](FIRST-15-MINUTES.md).

## Windows installation script

The extracted folder includes `install-freeworks.ps1`. To preview the destination, close FreeCAD, open PowerShell in that folder and replace the example path below with your test profile’s `Mod` directory.

```powershell
.\install-freeworks.ps1 -Target 'F:\FreeCAD-Test\Mod' -DryRun
```

Check the output before installing. Running the same command without `-DryRun` copies FreeWorks to the specified folder. The script moves any previous FreeWorks folder to `FreeWorks-backups` next to `Mod`. Keep that backup until you are satisfied with the new version.

## Other versions

The [source repository](https://github.com/PlasticBuild/FreeWorks) may differ from this evaluation ZIP between releases. Keep a separate profile for each comparison. When updating manually, close FreeCAD and back up the old add-on outside `Mod` before installing the new version in an empty folder.

## FreeCAD's Addon Manager

FreeCAD's Addon Manager lists only its online catalog and the entries under **Addon Manager > Preferences > Custom repositories**, so it does not show FreeWorks on its own. Listing it there is optional and off by default. FreeWorks never changes this setting at start-up.

- **To list it**, open **Tools > Add-Ins...**, click **Show in Addon Manager...** and confirm with **Add to Addon Manager**. This adds one line to Custom repositories: `https://github.com/PlasticBuild/FreeWorks main`. The Addon Manager then shows FreeWorks as installed, with **Disable**, **Update** and **Uninstall**. **Cancel** or closing the question changes nothing.
- Your other entries are kept in their order. Nothing is added when Custom repositories already has an entry for a repository named FreeWorks (yours or a fork), or when FreeWorks does not run from your profile's `Mod/FreeWorks` folder.
- **To undo**, click **Remove from Addon Manager...** in the same place. Only the line FreeWorks added is removed. If you edit or remove the line yourself in the Addon Manager's preferences, that is fine too.
- **After Uninstall in the Addon Manager**, the line stays in Custom repositories (FreeWorks then shows as not installed) and FreeWorks forgets that it added it. Remove it in the Addon Manager's preferences if you do not want it.
- **Two update offers.** With the line added, the Addon Manager's **Update** and FreeWorks' own update check (Options > General > Software updates) both install the latest release. Use either one.
- **Release rule (maintainers).** The Addon Manager installs the `main` branch as it is. `main` may only move at a release and must then hold exactly the released version, so the Addon Manager never offers an unreleased build.

## Restore toolbars

To restore stock toolbars while FreeWorks is running, use the add-on’s **Uninstall** button. If a toolbar is still hidden, right-click the toolbar area and select the toolbar you want.
