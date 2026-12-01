# Material surface textures

Every image in this folder comes from a CC0 1.0 Universal (public domain dedication) texture set:
https://creativecommons.org/publicdomain/zero/1.0/ . Attribution is not required; it is given here so a
maintainer can find the source again.

Each `<slug>/` folder holds two images taken from the 1K JPG download of its set, resized to 512 x 512 px and
saved as JPEG quality 85: `color.jpg` (the colour / albedo map) and `normal.jpg` (the OpenGL normal map, green
up: ambientCG `NormalGL`, Poly Haven `nor_gl`). Nothing else was changed. `swstyle/mattex.py` maps materials to
these folders and gives each its real-world tile size.

| Folder | Source asset | Source URL | Author | Licence |
|---|---|---|---|---|
| aluminium-brushed | ambientCG Metal009 | https://ambientcg.com/view?id=Metal009 | ambientCG (Lennart Demes) | CC0 1.0 |
| stainless-brushed | ambientCG Metal010 | https://ambientcg.com/view?id=Metal010 | ambientCG (Lennart Demes) | CC0 1.0 |
| steel-machined | ambientCG Metal003 | https://ambientcg.com/view?id=Metal003 | ambientCG (Lennart Demes) | CC0 1.0 |
| cast-iron | ambientCG Metal041A | https://ambientcg.com/view?id=Metal041A | ambientCG (Lennart Demes) | CC0 1.0 |
| copper | ambientCG Metal035 | https://ambientcg.com/view?id=Metal035 | ambientCG (Lennart Demes) | CC0 1.0 |
| brass | ambientCG Metal048A | https://ambientcg.com/view?id=Metal048A | ambientCG (Lennart Demes) | CC0 1.0 |
| titanium | ambientCG Metal059A | https://ambientcg.com/view?id=Metal059A | ambientCG (Lennart Demes) | CC0 1.0 |
| cfrp-twill | ambientCG Fabric004 | https://ambientcg.com/view?id=Fabric004 | ambientCG (Lennart Demes) | CC0 1.0 |
| plastic-textured | ambientCG Plastic004 | https://ambientcg.com/view?id=Plastic004 | ambientCG (Lennart Demes) | CC0 1.0 |
| plastic-fine | ambientCG Plastic013A | https://ambientcg.com/view?id=Plastic013A | ambientCG (Lennart Demes) | CC0 1.0 |
| plastic-waxy | ambientCG Plastic012A | https://ambientcg.com/view?id=Plastic012A | ambientCG (Lennart Demes) | CC0 1.0 |
| rubber | ambientCG Plastic003 | https://ambientcg.com/view?id=Plastic003 | ambientCG (Lennart Demes) | CC0 1.0 |
| pine | ambientCG Wood096 | https://ambientcg.com/view?id=Wood096 | ambientCG (Lennart Demes) | CC0 1.0 |
| plywood-edge | ambientCG Wood087 | https://ambientcg.com/view?id=Wood087 | ambientCG (Lennart Demes) | CC0 1.0 |
| particleboard | ambientCG Chipboard004 | https://ambientcg.com/view?id=Chipboard004 | ambientCG (Lennart Demes) | CC0 1.0 |
| oak | Poly Haven oak_veneer_01 | https://polyhaven.com/a/oak_veneer_01 | Jenelle van Heerden | CC0 1.0 |
| walnut | Poly Haven walnut_veneer | https://polyhaven.com/a/walnut_veneer | Jenelle van Heerden | CC0 1.0 |
| maple | Poly Haven white_maple_veneer | https://polyhaven.com/a/white_maple_veneer | Jenelle van Heerden | CC0 1.0 |
| plywood | Poly Haven plywood | https://polyhaven.com/a/plywood | Rob Tuytel | CC0 1.0 |
| water | FreeWorks' own procedural ripple (`water/make.py`) | (generated) | FreeWorks contributors | CC0 1.0 |

ambientCG licence: https://docs.ambientcg.com/license/ . Poly Haven licence: https://polyhaven.com/license .
Downloaded 1 December 2026 from https://ambientcg.com/get?file=<AssetID>_1K-JPG.zip and from the 1k JPG files
listed by https://api.polyhaven.com/files/<asset>.
