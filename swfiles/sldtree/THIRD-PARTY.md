# Third-party notices

## FreeCAD SolidWorks Import plugin

`container.py` and `cfb.py` are reused from `djbarrow/freecad_solidworks_plugin`, reviewed at commit `01b766640315b3b172d5f53a072e4bb285c36636`.

- Copyright and authorship notices are retained in those files.
- License: LGPL-2.1-or-later.
- Source: https://github.com/djbarrow/freecad_solidworks_plugin

## cadmpeg

The native class/name/scalar, operation, frame, and sketch-record research is based on cadmpeg, reviewed at commit `d9ec7292a6060b6d8270cc7a81cbdd08d1af58f5`. The Python implementation in this package is independent and uses no Rust code or executable at run time.

- License for code and format research: Apache-2.0.
- Source: https://github.com/cadmpeg/cadmpeg
- Pull request #1545 informed the ordered feature-timeline, parameter, and configuration projection.

cadmpeg's Apache-2.0 license and notice requirements apply to the reused research and adapted layout logic. See https://www.apache.org/licenses/LICENSE-2.0

## Public validation specimens

Reader and rebuild tests use the CC0 SolidWorks 2021 specimens in cadmpeg's `corpus/sldprt`, authored by Timothy Zalusky, and the NIST public-domain specimens identified in cadmpeg's corpus notices. Specimen files are not redistributed with FreeWorks.

Other test parts are read from a local test corpus and are not redistributed with FreeWorks.
