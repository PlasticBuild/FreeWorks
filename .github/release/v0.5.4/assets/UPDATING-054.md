# Updating to FreeWorks 0.5.4

FreeWorks 0.5.4 is the first version that can update itself. Coming from **0.5.3 or older**, you update **once**, with
the upgrader or by hand (section 1). From 0.5.4 on, FreeCAD offers new versions for you.

Your documents and FreeCAD's settings are not stored in the add-on's folder, so an update does not touch them.

## 1. From 0.5.3 or older: update once

Versions up to and including 0.5.3 can't update themselves: their updater has no place set to look for releases, and
even when one is typed in, GitHub refuses the download it asks for ("HTTP Error 415"). Nothing breaks when that happens,
but nothing gets installed either. This can't be fixed in the old versions, so update once in one of these ways.

### The quick way (Windows): FreeWorks-Upgrader.exe
1. Close FreeCAD.
2. Download `FreeWorks-Upgrader.exe` from https://github.com/PlasticBuild/FreeWorks/releases/latest and run it.
   Windows may say "Windows protected your PC" because the program isn't signed: click **More info**, then **Run anyway**.
3. It lists the FreeWorks copies it found and the newest version. Click **Upgrade**. It downloads the release, checks
   it against the published checksum, moves your old copy to `<FreeCAD user data>\FreeWorks-backups\` and puts the new
   one in place. If FreeCAD is still open it asks you to close it first.
4. Start FreeCAD. **Help > Check for Updates** shows version 0.5.4.
- **Go Back...** in the same program puts the copy you had back.
- An Addon Manager install made with git (the folder has `.git` inside) is left alone: update it in the Addon Manager.

### The quick way (any system): FreeWorks-Update.FCMacro
1. Download `FreeWorks-Update.FCMacro` from the release page.
2. In FreeCAD: **File > Open**, pick the macro, then press the green **Run** button (Macro > Execute macro).
3. Click **Install Update**, then **Restart Now**. FreeCAD closes the normal way (you're asked to save changed
   documents) and starts again with 0.5.4. **Restart Later** uses the new version the next time you start FreeCAD.
- Running the macro again offers **Go Back** to the copy you had.

Either way, files you put inside the `FreeWorks` folder yourself stay in the backup folder; copy them back if you need them.

### By hand
If you'd rather not run a program, do it yourself:

#### Find the add-on folder
FreeWorks lives in a folder named `FreeWorks` inside the `Mod` folder of FreeCAD's user data folder. To see where
that is on your computer: in FreeCAD, open **View > Panels > Python console**, type `FreeCAD.getUserAppDataDir()` and
press Enter. The add-on is in the `Mod/FreeWorks` folder inside the folder it prints.
- **Windows:** usually `%APPDATA%\FreeCAD\v26-3\Mod\FreeWorks` (the `v26-3` part follows your FreeCAD version).
- **Linux (FreeCAD 1.1):** `~/.local/share/FreeCAD/v1-1/Mod/FreeWorks`. If you came from FreeCAD 1.0 and have no
  `v1-1` folder yet, it is still `~/.local/share/FreeCAD/Mod/FreeWorks`. (`~/.FreeCAD/Mod` is not used. If you start
  FreeCAD with `FREECAD_USER_HOME` set, the folder is under that one instead.)

#### What to keep
- Your documents and FreeCAD's settings: nothing to do, they are not in the add-on folder.
- **Anything you put into `Mod/FreeWorks` yourself** (your own macros, icons or files): copy it somewhere else first.
  The new version replaces that folder.
- Keep the old `FreeWorks` folder (moved out of `Mod`) until you have started FreeCAD with 0.5.4 and are happy with it.

#### Steps
1. Close FreeCAD.
2. From https://github.com/PlasticBuild/FreeWorks/releases/latest download `FreeWorks-0.5.4.zip` and
   `FreeWorks-0.5.4.zip.sha256`.
3. Check the download (optional, recommended). The `.sha256` file holds the expected checksum.
   - Windows: `certutil -hashfile FreeWorks-0.5.4.zip SHA256`
   - Linux: `sha256sum -c FreeWorks-0.5.4.zip.sha256`
   The checksum it prints must be the same as the one in the `.sha256` file.
4. Unzip it. You get a folder named `FreeWorks`.
5. Put it in place:
   - **Windows, the easy way:** run `install-freeworks.ps1` from the unzipped `FreeWorks` folder (right-click >
     Run with PowerShell). It finds FreeCAD's Mod folder and moves your old copy to
     `<FreeCAD user data>\FreeWorks-backups\` first.
   - **By hand (Windows or Linux):** move the old `Mod/FreeWorks` folder somewhere outside `Mod` (for example to your
     desktop), then move the new unzipped `FreeWorks` folder into `Mod`.
   - **If you installed with the Addon Manager using git** (the folder has a `.git` folder inside): don't copy files.
     Use **Tools > Add-Ins...**, click **Addon Manager...**, pick FreeWorks, and click **Update**.
6. Start FreeCAD. **Help > Check for Updates** is now in the Help menu, and it shows version 0.5.4.

**Going back to 0.5.3:** close FreeCAD, move the 0.5.4 `FreeWorks` folder out of `Mod`, and put your old folder (or
the copy in `FreeWorks-backups`) back.

## 2. From 0.5.4 on: updates are offered for you

- **At every start**, a few seconds after the window opens, FreeCAD checks GitHub (PlasticBuild/FreeWorks) for the
  latest stable release, in the background. FreeCAD never waits for it. Without internet, nothing is shown.
- **If there is a newer version**, a box shows your version and the new one, with **Install Update** and **Later**. It
  waits until you are not in a dialog, menu or property panel. **Later** asks again at the next start; tick
  *Don't remind me about this version* to skip that version.
- **Nothing is installed unless you click Install Update.** The download is checked against the checksums published
  with the release, and it must say the same version. The new files are put in place at the next start, before the
  add-on loads; this takes a second or two.
- **Restart Now** closes FreeCAD normally (you are asked to save changed documents) and starts it again.
  **Restart Later** installs the update the next time you start FreeCAD.
- **Help > Check for Updates** shows your version and the latest one at any time, and what you can do next. You can also
  turn the start-up check on or off there, or in **Options > General > Software updates**.
- An update keeps your documents and settings. In the add-on folder it keeps `.git`, `ADDON_DISABLED` and
  `__pycache__`; anything else you put in `Mod/FreeWorks` by hand is replaced.
- If another FreeCAD window is open, the update waits for the next start.

## 3. Going back to the version you had (Go Back)

After an update, the version you had is kept in `<FreeCAD user data>/FreeWorks-updates/previous/`.
- **Help > Check for Updates > Go Back to <version>**, or **Options > General > Software updates > Go Back to Previous
  Version**. It takes effect at the next start.
- **If FreeCAD fails to start twice in a row after an update,** the previous version is put back by itself at the third
  start, and a box tells you.
- **If an update stops halfway** (FreeCAD closed or crashed during start-up, or the disk was full), the next start puts
  the copy you had back by itself. If FreeCAD still won't start, install 0.5.4 by hand as in section 1.
- **By hand** (FreeCAD closed): move the `Mod/FreeWorks` folder out of `Mod` (keep its `.git` folder if it has one),
  copy the folder `<FreeCAD user data>/FreeWorks-updates/previous/tree` into `Mod` and rename the copy `FreeWorks`, then
  delete `FreeWorks-updates/pending.json` if it is there. Don't copy the old files over the existing folder: files the
  newer version added would stay behind.

## 4. If start-up looks slower

- **The first start after an update is usually slower.** The new files are read for the first time (on Windows the
  virus scanner checks each one) and Python prepares them. The second start should be back to normal.
- If start-up stays slower than with 0.5.3, please report it on the issues page with both start times, your FreeCAD
  version and your system.

## If the download or check fails

Nothing changes; the box says why. Try again from **Help > Check for Updates**, or download
`FreeWorks-<version>.zip` from https://github.com/PlasticBuild/FreeWorks/releases and install it by hand as in section 1.
