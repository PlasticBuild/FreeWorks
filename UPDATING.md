# Updating the FreeWorks add-on

## From this version on

- **At every start**, a few seconds after the window opens, FreeCAD asks GitHub (PlasticBuild/FreeWorks) for the
  latest stable release. This runs in the background, so FreeCAD never waits for it. If there is no internet, nothing
  is shown.
- **If a newer version exists**, a box shows the installed and the available version, with **Install Update** and
  **Later**. The box waits until you are not in a dialog, menu or PropertyManager. **Later** asks again at the next
  start. To stop being asked about that version, tick *Don't remind me about this version*.
- **Nothing is ever installed unless you click Install Update.** The update downloads in the background. It is
  checked against GitHub's SHA-256 checksum and the release's `.sha256` file, and its `package.xml` must name the
  same version. Both checksums come from the PlasticBuild/FreeWorks release on GitHub, so they prove the download
  is the file published there, not who published it: you are trusting that GitHub account, as with any download
  from the release page. It is put in place the next time FreeCAD starts, before any of the add-on loads. This takes a
  second or two: the folders are moved, not copied.
- **Restart Now** closes FreeCAD the normal way, so you are asked to save any changed documents, then starts it
  again. **Restart Later** installs the update at your next start.
- **Help > Check for Updates** shows the installed version, the latest release and what to do next: Install Update,
  Restart Now or Cancel Update for a downloaded update, Go Back, or Release Page. If GitHub can't be reached, it says
  so and offers Check Again. You can also turn the start-up check on or off there.

### What an update keeps

The update does not change your documents, your files or FreeCAD's settings. Restart Now starts the new FreeCAD
only after the old one has fully closed and saved its settings. In the add-on folder, the updater keeps
`.git`, `ADDON_DISABLED` and `__pycache__`. The version you had is kept in
`<FreeCAD user data>/FreeWorks-updates/previous/` so you can go back. Anything else you put into
`Mod/FreeWorks` by hand is replaced by an update.

The update is put in place only when no other FreeCAD window is open. If one is open, it waits for the next start.
Console FreeCAD (FreeCADCmd, used for scripts) is not counted as a window: don't start FreeCAD again to finish an
update while a script runs in FreeCADCmd with this add-on.

### Turning the check off

- Help > Check for Updates: untick *Check for updates every time FreeCAD starts*, or
- Options > General > Software updates: *Check for updates automatically*, or
- set the environment variable `FREEWORKS_NO_UPDATE_CHECK=1` (or `FREEWORKS_NO_NET=1`, which also stops other
  downloads).

### How you installed it matters

| Installed with | How it updates |
|---|---|
| install-freeworks.ps1, the release zip copied by hand, or an Addon Manager zip install | Install Update replaces the files |
| Addon Manager with git (the folder has `.git`) | The box offers **Open Addon Manager**. Pick FreeWorks there and click Update. The updater never overwrites a git copy. |

## If something goes wrong

- **The download or check fails**: nothing changes. The box says why. Try again from Help > Check for Updates, or
  download `FreeWorks-<version>.zip` from https://github.com/PlasticBuild/FreeWorks/releases.
- **The update can't be put in place at start-up**: the old files are moved back, and a box says what happened.
  It is tried only once.
- **You don't like the new version**: Help > Check for Updates > **Go Back to <version>**, or Options > General >
  Software updates > Go Back to Previous Version. It takes effect at the next start.
- **FreeCAD fails to start twice in a row after an update**: at the third start the previous version is put back
  automatically, and a box says so.
- **The update stops halfway** (FreeCAD was closed or crashed during the start, or the disk filled up): the copy
  that was in use stays in `<FreeCAD user data>/FreeWorks-updates/backup-now/`, and the next start puts it back by
  itself. No new update is put in place until that has worked. If FreeCAD still doesn't start, install the
  release by hand as described in the last section (the files of the version you had may be split between
  `backup-now` and `Mod/FreeWorks`, so don't copy just one of them back).
- **Manual recovery** (FreeCAD closed): copy everything in `<FreeCAD user data>/FreeWorks-updates/previous/tree/` over
  `<FreeCAD user data>/Mod/FreeWorks/`, then delete `FreeWorks-updates/pending.json` if it exists. On Windows the
  user data folder is usually `%APPDATA%\FreeCAD\v26-3` (or similar). In FreeCAD's Python console,
  `FreeCAD.getUserAppDataDir()` prints it.

## Versions 0.5.3 and older: update by hand once

Versions up to and including 0.5.3 can't update themselves. Their built-in updater has no repository set, so it never
checks. Even with `PlasticBuild/FreeWorks` typed into Options > General > Software updates, its download fails:
it asks GitHub for the source zip in a form that GitHub refuses ("HTTP Error 415: Unsupported Media Type"). Nothing
changes when that happens. That can't be fixed in the old versions, so update **once by hand** to a version with
the new updater. After that, updates are offered at start-up.

1. Close FreeCAD.
2. From https://github.com/PlasticBuild/FreeWorks/releases/latest download `FreeWorks-<version>.zip` and
   `FreeWorks-<version>.zip.sha256`. To check the zip on Windows, run
   `certutil -hashfile FreeWorks-<version>.zip SHA256` and compare it with the text in the `.sha256` file.
3. Unzip it. Then either
   - run `install-freeworks.ps1` from the unzipped `FreeWorks` folder. It finds FreeCAD's Mod folder and moves the
     old copy to `<FreeCAD user data>/FreeWorks-backups/` first. Or
   - by hand: move the old `<FreeCAD user data>/Mod/FreeWorks` folder somewhere outside `Mod` (keep it until the
     new one works), then move the unzipped `FreeWorks` folder into `Mod`.
4. Start FreeCAD. Help > Check for Updates should now be in the Help menu.

Settings and documents are not in the add-on folder, so they stay. On an Addon Manager *git* install, use
Tools > Add-Ins..., click Addon Manager..., pick FreeWorks and click Update instead.
