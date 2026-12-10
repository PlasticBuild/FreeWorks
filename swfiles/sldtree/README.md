# Standalone native part-tree reader

`sldtree` reads `.sldprt` feature history from file bytes and returns the tree dictionary consumed by FreeWorks `ApiRebuilder`. It uses Python 3.11's standard library only. It does not start an authoring application, load a vendor library, access a network, install a package, or write files.

## Install

Copy the `sldtree` directory into the existing `Mod/FreeWorks/swfiles` directory. Keep the existing `swfiles/__init__.py`; the handoff does not replace it.

The public entry point is:

```python
from swfiles import sldtree

tree = sldtree.read_tree(path)
```

The existing open path can select it without changing the API-backed route:

```python
tree = read_feature_tree(path) if swapp.use_solidworks() else sldtree.read_tree(path)
if tree is not None and rebuild_tree(doc, tree, bodies, base):
    how = "tree"
else:
    add_imported(doc, bodies, base)
```

`read_tree` returns `None` for an unreadable or unsupported file. A partial tree contains an `errors` list whose entries identify skipped or ambiguous records. The exact-solid path remains the final fallback, and the existing volume check decides whether a rebuilt tree is shown.

## Optional rebuilder patches

Apply these six patches from the FreeWorks repository root when the corresponding native fields are used:

```sh
git apply rebuild_api_start_reverse.patch
git apply rebuild_api_end2_through_all.patch
git apply rebuild_api_dressup_guard.patch
git apply rebuild_api_dome.patch
git apply part_dressup_tolerance.patch
git apply rebuild_api_single_edge_fallback.patch
```

- `rebuild_api_start_reverse.patch` honors optional `start_reverse` for a native type-5 offset start.
- `rebuild_api_end2_through_all.patch` handles a blind first direction and a through-all second direction by searching the exact solid's parallel-face distances.
- `rebuild_api_dressup_guard.patch` drops heuristic fillets and chamfers that make the rebuilt shape worse instead of keeping them.
- `rebuild_api_dome.patch` reconstructs exact-sphere-confirmed circular caps and exact-solid-checked non-circular Dome candidates, requiring a strict mismatch improvement.
- `part_dressup_tolerance.patch` implements the documented 2% acceptance limit only when every failed feature is a fillet, chamfer, or thread; all other cases retain the 0.5% limit.
- `rebuild_api_single_edge_fallback.patch` tries individual-edge fillet or chamfer variants only after the complete edge selection fails. A variant is retained only when the existing exact-shape guard accepts it; successful full-selection dress-ups are unchanged.

Existing trees that do not contain these optional fields follow the original code paths.

## Decoded data

- Modern block and OLE2 compound containers, including compressed `__ZLB` streams.
- Feature history names, source IDs, types, suppression, dimensions, properties, and profile links.
- Named native scalars with unique feature ownership and metre/radian units.
- Extrusion join/cut, blind, two-direction, mid-plane, through-all, up-to-vertex, guarded up-to-surface, reverse, and offset-start settings.
- Front, Top, Right, stored reference, guarded custom-plane, and guarded direct-face sketch frames.
- Guarded offset datum-plane origins, custom-plane object references, and native solid-mirror identification where the record witnesses agree.
- Current line, arc, circle, ellipse, parabola, point, handle, and roster records with native direction and construction flags.
- Short and padded wide-body roster layouts, including the shared current and legacy-prefix forms.
- Generic framed raw point/segment tables, including positional service rows, old/live and construction flags, line and arc index references, and validation before emission.
- Thin-extrusion type and wall thickness, chamfer distance/angle, and preceding-feature parent links.
- Linear-pattern type, instance counts, spacing, and candidate seed links, with native type preservation for circular and mirror patterns.
- `Multi_CAD_Imported`, `Imported`, and stock-only documents with no following parametric operation history, represented as imported bodies rather than recovered parametric histories. Stock followed by parametric history remains `kind = "stock"`.
- Native dress-up reference paths and generating-feature owners; model-space edge samples remain withheld without a proven persistent join.

See `FORMAT-NOTES.md` for byte layouts and unresolved records. Assembly mates, `.sldasm` reconstruction, and `.sldprt` writing are outside this package.

## Inspection tools

List container streams:

```sh
python -m swfiles.sldtree.dump part.sldprt
```

Inspect one stream and print the tree:

```sh
python -m swfiles.sldtree.dump part.sldprt --stream ResolvedFeatures --tree
```

Compare two revisions:

```sh
python -m swfiles.sldtree.dump step-01.sldprt --compare step-02.sldprt
```

## Tests

From the handoff root:

```sh
python -m unittest discover -s tests -v
python tests/sldtree_bench.py CORPUS_DIR OUTPUT_DIR
```

Corpus-dependent unit tests skip when the development corpus is absent. Reader-only benchmarks report timing, features, sketches, segments, and diagnostics; they do not label a tree shape-accepted.

The FreeCAD integration scripts use the real `ApiRebuilder` and exact-solid reader. Set `FREEWORKS_TEST_ROOT` to a directory containing the test copy's `FreeWorks` package, then set `SLDTREE_SOURCE` and `SLDTREE_OUTPUT` before running `tests/freecad_rebuild_one.py` or `tests/freecad_open_one.py` with `freecadcmd`. `tests/freecad_bench.py` runs each part in an isolated process with a timeout.

## Validation

The final real-world batch accepted **36 of 48 valid reference solids (75%)**, or 36 of all 51 files (70.59%). All 31 previously accepted parts were preserved. The focused public corpus passed **20 of 20 parts**, and the source unit run had **177 passed and 1 skipped**. The reader returned all 51 trees with no contract exceptions, recovering 587 model feature nodes, 164 framed sketches, and 705 segments.

These figures include exact imported-body recoveries, which are not claimed as recovered parametric histories. Validation results, acceptance criteria, and known limits are recorded in `VALIDATION.md` and `FORMAT-NOTES.md`. The demonstration document `Piston Pin native.FCStd` was produced through `part.open_part` with the standalone reader and the authoring-application fallback disabled.

## License and credits

Package code is LGPL-2.1-or-later. Every Python source file carries its SPDX identifier. See `LICENSE`, `LICENSE-cadmpeg-Apache-2.0.txt`, and `THIRD-PARTY.md`.
