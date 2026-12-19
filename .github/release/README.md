# Release files (not in the release zip: .github/ is export-ignored)

To publish version X.Y.Z as a full release:
1. Set `<version>X.Y.Z</version>` in package.xml.
2. Add `.github/release/vX.Y.Z/notes.md` (the release page text; HTML comments are removed, a leading `# ` title line
   is dropped, and the zip's SHA-256 is added at the end).
3. Optionally put files to attach in `.github/release/vX.Y.Z/assets/` (for example the updating guide). Files the
   public-tree check refuses (.exe, .dll, ...) can't go here.
4. Push the tag `vX.Y.Z`. The "Release zip" workflow builds FreeWorks-X.Y.Z.zip + .sha256 from the tag and publishes
   the release as Latest, not a pre-release.
Without notes.md the workflow makes a pre-release with generated notes, as before.

Upgrader (for 0.5.3-and-older installs): keep its C# source in `tools/upgrader/source/` (FreeWorksUpgrader.csproj) and
the macro in `tools/upgrader/FreeWorks-Update.FCMacro`. For a full release the workflow builds FreeWorks-Upgrader.exe
from that source (SDK pinned by tools/upgrader/source/global.json), checks it against the reviewed exe's sha256 in
`.github/release/vX.Y.Z/upgrader.sha256` (`<sha256>  FreeWorks-Upgrader.exe`; missing or different = the job fails and
nothing is attached), then attaches it with its .sha256 and the macro. `tools/upgrader/` is export-ignored (not in the zip).
