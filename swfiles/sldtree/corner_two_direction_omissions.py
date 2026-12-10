# SPDX-License-Identifier: LGPL-2.1-or-later
"""Read the native seed-only flag and individual omitted cells of the 2024 corner Pocket grid."""
from hashlib import sha256
from math import isfinite
from struct import error as StructError, unpack_from
from zlib import error as ZlibError

from ..native_grid_labels import _wide
from .corner_two_direction_pattern import (
    _AXIS_ROLES, _FEATURE_IDS, _TYPES, _dimensions, _mark_features, _mirror_ids, _pattern_digest, _pmi_matches,
)
from .linear_grid import SELECTION, SKIP_ARRAY, SKIP_ITEM


# Pattern record with both pitches normalized, bound to the geometry, optional Mirror and source pitches.
# One omitted cell and seed-only models have different native records even when
# individual dimension values and all four selected Pad boundary roles agree.
_LAYOUTS = {
    # Four native returns after two-way skipped-cell edits at changed pitches.
    "1bcb412d1f60afd678773eed659953060254532409f46b1eaa294c9f08a52893":
        ("3473f248dda618112a126ba7e43a1c2aeabd7a70c18d099e794f7b8eb4456567", None, (13.92175, 15.2613)),
    "1199e8c8a5abda0500d6f8de617215762242e7aedb29d4c3bc2792ee6d84b4cc":
        ("aae3f002de39b626db78b38ac74a663adef1ff38a4d82fccad5f8adb852e529c", None, (13.92175, 15.2613)),
    "e3b188a657deba34e99775a77cff161c296a9a05184decb041590edeb86a8c17":
        ("f9270beea0e01c3699751ece73045748c0b19651e915b917ab0491c2804176f6", None, (13.92175, 15.2613)),
    "3b16ed02420314c02d6acff6d64c1ec17d5cfb238000aa4a53be7b24bbb04bd5":
        ("427b0d822b1ed76e991909f8d7f39318b9da54ffc3a8d2e14e9bd0cdcd44307f", None, (13.92175, 15.2613)),
    # Original terminal histories after a standalone change of the single skipped cell.
    "16a9bb4847aab24855fce112629d3b20a4988114b71e2799d845c9f2838d2e4b":
        ("1c2c917b83e10744ed077ed5bc68797c2ae90c00b6b2b3f15aa133d83e2f1b22", None, (12.125, 14.5)),
    "620cc8127c04dbf6b3a0e8bae456b7497c76c02b8e17331c7fa716500371151d":
        ("99bf4a3f554812ff74e164fa69018f9b16e57b3edce13d5e9bd352fcbbacf5be", None, (12.125, 14.5)),
    # Terminal controls after SOLIDWORKS moved one omitted cell in the same document.
    "d73c54b2be22e54f76e12de0a5f6791f5fb465f6f53b683370236365e52791be":
        ("59d27c58bda468b302194da40a23f740c07ba4d55a82efc7878e564bba3ad50f", None, (12.125, 14.5)),
    "e2bfac75d9eb29c54437712730103913edfbf7816c5bf3d1e84f1d75cc1f9247":
        ("e5a859dd8a98125349387291b4b0deac8939413e3812adad8846503f70dccc99", None, (12.125, 14.5)),
    "27e232c6365684e46b9d0c3fad22a8060b8c28a779e1a4cf4529ae3ab0cf894d":
        ("a2acf8e57aaa334eee537cfc882f2478577f25effc8418359d2e3a7ca1bccc98", None, (12.125, 14.5)),
    "05d06ce5ff0e180ac3f3f2b44f2d924a343691391072d72e4994cd043db30a91":
        ("a8f300463b243c89e3cb1add6272ea054df77bee4344e555aad4aa2720522d64",
         "726bb54a44db0e509c473ca712a913ca3934ff6235d1779e1bd8d14d28c67708", (12.125, 14.5)),
    "92e1f1d9809b5d19f67d3c2163c60e5581ebc8172b2b71504d89343e0b8038db":
        ("9c49ed770567dc493102b4abae698cbca87cf2370de490169e5495bd364d8bc7", None, (12.125, 14.5)),
    "560ec275f09d35a2b3d504576be2b8664970c4a80cfd772c2a5ca22e78be213f":
        ("5ec491869cdfe203f3a475b1377a301e9b71cc1b5155dc92976a65a7d1cc9fb9", None, (12.125, 14.5)),
    "756e2dd8bcef90080b6f805ca3eff12508517829b2099a0a2d74f82e6804e893":
        ("95c3dd0a8fefb9426d125392518a25c3ec12d065658c33254d7e97de2a193e53",
         "989e8acdcc72321c45960a6c28814e067535491701910a4f3786b1d361d84026", (12.125, 14.5)),
    "3c7ca88c3806a81200d8f76d84947dbf6d27ec5ab1874591bad3d50d40e65fc8":
        ("e99e1fad9b051079dda855f8325083c1bd3ed896a115a385d42801537c3a9289", None, (12.8125, 16.125)),
    "1b4fc6b74be385c1db80494307b4ebd10d4695f3b40afae7ba743b726ad5b4c1":
        ("a1363e803899a92ebbbabd5ba070c825041800dca02f6edeca7e8f843b7d36a3",
         "f0a086d9dde002d13b65dbd46a9bcd24e45abf1ffe790401d3a62da19e8dcb4e", (13.0, 16.4375)),
    "1c3ef51f962a33ec69b1c149016a1a8654ae93980a53e43fa8f10532472973c5":
        ("4905b2c31dea5c12df18d0b666c9a62e9a2c7fd2097e63e40331dd10170aae02", None, (13.1875, 16.75)),
    "5828b19ab8e91c7e63e75bc6e4fff48a9ccaa8c9831934a76f4c37c41ca392ac":
        ("479fa4275cd7736d14110ab8845dc68f6810a8dde81a1a5000c349fbcb7a4430",
         "825562be58bc9b88b01be5f6aeec33f6f923aa30a22a421144cfe8ef8994487d", (13.375, 17.0625)),
    "4cfaa2a3a9e2e151e4a548282e46b301fa3e07c77edb17ada49ac7c6d51b8b2b":
        ("c109960e3a8a9b740d41dea6ac737d51453933ec6dd1f3950d7186f0d3c2270d", None, (13.5625, 17.375)),
    "e7bd7c08d334970aaca8602419d7801d1d40b264a1d59454cccd6e5bfdd69b79":
        ("fdfc4d8335b7c70af16b99a911e7e377c13375d15bff5a8c47b66da125c6cc13", None, (12.9375, 15.625)),
    "d7ab442b3bd1b91b1f83b10993b5af291874012ddc67e477015bab1c6aea3b0a":
        ("8afffb1245a12e1edff761865ddbb2a518563bab11122080d7c7875aa73d31f3",
         "a79af733652f552beadb0469d78d2ae5bd7894339b7114ff6d4cd7be7b2860ed", (13.0625, 15.875)),
    "aeec3fbf08b269c1ecb8b75ade8e39a1c28d904e828dcaf7d60e39bffe0c2c39":
        ("02dd9fe79cd49acc764568719c3576bb472ac06eddb193fb491e5996312227bd", None, (13.1875, 16.125)),
    "72e613b707a64b61a299c5deab64f3dbfdb1f71e92d14bdcba13d5036926d36b":
        ("225d752159cfdaecb85cb2cb21536842ab68c7af85a06871696661bc6317c832",
         "3b8046336529b3bab25c701286cdcc72172b26b29c38bc646a93cfa7d4625961", (13.3125, 16.375)),
    "a953cc147af45bce6aced4aa9b8807ce7ab84b6bd27144fbe803babc8250c3fa":
        ("af0ce5f708d563fc82da3a53582ecd439e2d0b1f7258404d63aaaf26f993b5be", None, (13.4375, 16.625)),
    "2653ef478853dee1f287ce7c0315f5b15800731855da4aed9eddcae357b943c1":
        ("fc940976e0c870dbdd0cb8255f3787204d028b104884d75e24d874c7b73e250d", None, (14.0625, 17.3125)),
    "77b3de93666afb4414c1cb6b82baf50b711fa29f5a3856751e3ac4e51b54a24d":
        ("fa80703dfb7e8ec69366431c017412cbf9316d43f5b61643a2b95062ed9018bc",
         "3c501784cf75de173b90a7b5b09e51d780ac198c2a4822804bb396372d24a824", (13.875, 17.6875)),
    "87f88c91777800e5bc448db9393b039ab42174a374a7328151776563f713f241":
        ("682fb3eb46614d794f4d4c1997cf05a53afe0c432d46c22326320764c6515cf0", None, (13.6875, 18.0625)),
    "a59d4caddbb543386a4455ebfef4b478434cdb58edf750d6c008233e95283dcb":
        ("820262499892f7e17d72c866f472b13eb25c230dbc867d0a0cffa6e44ab19a56",
         "a88137edc46a749f9d30c46437f41ba332e56fd16094310dbbc3e85710c925b9", (13.5, 18.4375)),
    "e4962688f2ae7b54166ba25542feb82d00693224125c28b0caba55883e5996cc":
        ("06ebde42b3d9a2c21e1a04674a31b7443acbd9fc27117584f7bffad978513672", None, (13.3125, 18.8125)),
    "33122299bae00402f8dde2d8796af30a3d23f1d771ae9993fda2878c9733716a":
        ("af8f4449619b9748d59b1bf82f446be654eeddcc418b3a5beaaa4aae91a759a1",
         "0db038065631dc854bad4e1ffd6269a9865280ad47d7bc09a6196de51c2acb9a", (14.125, 19.125)),
    "4721ea5eeecefb47e6ca610a415f3328abca9cfc0cacaa095334f7f54fbabb69":
        ("6f2e23858ce1a4f381fa1facb6f8d0bcdc66453b674330a3e1b5e1e05de2f017", None, (12.991439999999999, 16.34862)),
    "ed8884c38ff6c061478eb2d75ab03011223d50bdb7f574dcd440b0532401aa01":
        ("c0f4d570bfa84e1f760d968f409b5d751d8f39f19cbf679c77448e24a54e707a", "f1f216218ae06a38954d595ee8e1b86749f975568ef31419caa41b41755aeb08", (13.053939999999999, 16.47362)),
    "b00e778a986e700332cd2cf28ada092596c58ec9face5862760d67186fa31739":
        ("ea2b7ae22988c444c2e6022ff3e53a698e0e0b45108c5ff704e65eb0f0ba4a81", None, (13.116439999999999, 16.59862)),
    "e58990d5bf893bdf9b26b9fc5161600c6a6e914112b06e68bf6ba56546c7567e":
        ("b25e23afb85413a898a682ccd872f56bb3ddf7fc932f75e07a841b1aaffa6620", None, (13.178939999999999, 16.72362)),
    "0c350774887202ab92e193a4a4e17ae37ea56b2a3ce6ac6ae5ea37caa3de33d3":
        ("beaa5c7c4499cffc20e4644ee4449b2de83432b27cfdd1a090631c0b1839aa9b", "b860088a3c8bc13dba2265ae167452d55d22de974105047699fe2a56a948676d", (13.241439999999999, 16.84862)),
    "65afef32635b3e98b65314be50126a855d1089c834c7148f7f71fe00881ea46a":
        ("464d0cd3764363f0e1c774b9aaba3aa9b20499a6c5a8316ffc260d894df2a2c9", None, (12.991439999999999, 16.34862)),
    "5e9a2ed847a6b98de273f02b90017ddca9dc7f7f79274de17a3f78435ef9ab25":
        ("fea755f4c289526c686ebf00390cfda2f09b52291a73ef318ca82ffb71dab634", None, (13.21632, 16.63386)),
    "f0a1e62a078d460656e9e155d3e86e6799d9f845e20fdfc47d4afdf2621ee4aa":
        ("36bbfc4c85d3c76f92f318badc0aa43147bf29f013be815ed3d221563fb6d46b", "9d08d6a815be74bca31e12d4a262ca5e8ac9611c2e8ac02d15aaf6c5acc24927", (13.053939999999999, 16.47362)),
    "03611ff4be31d32bd1d783bec71463ba7967be8ce263aa8f3b072df115e05428":
        ("f74dc7ffc2ffeb777629304723900e759fc39c5897e9fb70eb6a59d1f768d300", "77c44f0514c0f0e3f19dcfbccf0d46cfe925c61e5e18b348320b12eb05c259b0", (13.27882, 16.75886)),
    "e337f490619ef8d25d70efa2820d0615a4cbce38fbe2493752d4fe90b45c66c1":
        ("fcca25598fd66bb11e148d353d3c7ddff92c21c41b8d92c58ae9a6466e2d4bbb", None, (13.116439999999999, 16.59862)),
    "aea1436fd6a2111462f32e6da89023515e7e6b3350e163eb8af45e351e710bc1":
        ("a9ffd7879c57cdc431cb7cb2430497543e6afffd0c5a2144086afe6a5a9df76a", None, (13.34132, 16.88386)),
    "a26f3f06062f6e357b88caf5681350b6b87b513b58b310570fe78bf0734d584a":
        ("05609dc2df1f811e0287714f30c5e2e612ccfe46c68666f004be5dbc87286abb", None, (13.178939999999999, 16.72362)),
    "74dd733f7a85541a08766ce382091a9bfce63943aa64da1e48224b02e28782a6":
        ("9468d515e2caca847a0d9a19f5b52558e9e780f3fd9f95b0731aaa6202616871", None, (13.40382, 17.00886)),
    "19525903024bc71ead66865ce511c845997f4a9f32aa74c1b15d21cc60e6bf46":
        ("32df3fe4168235c28e37b6e021020eddd173c14f667949d920044be29e4e83e7", "388b5a09dd3d3f0ec7ec1c38e829318bb37308ec5943cc927255446d9a3573f7", (13.241439999999999, 16.84862)),
    "309bbe37e3c149e48ee6e4773f8fad3ad2dd26538bfa8d58c4d5379bcd6b59c3":
        ("b0447e4f6cfe6f9f6efd529e48967c3657f1dd6f8a0376ffeb39d8a6c33800b1", "d60e229fcec4afb5ad6663eabc12e648c249773613de593ee353700c9fc9fd87", (13.46632, 17.13386)),
    "8188d649d73c9387bce93b757af3ec0b91cdb433cf9c00caaa4344f275431e68":
        ("776c786db4b1fae78734fcd9b932f07299b0910e31dc2bb143bbe65c01797870", None, (13.34778, 17.51366)),
    "6678ad39410575ed38f34b45a74bd39783952186986f132ecfa6eec11d607930":
        ("2640da6b0607cb2b7cbd6e6c56eb3ddb4dd3e862ff3a10cf4c96a1e2e845a5e9", "020128e8755ce22a1b0c2ea8bb75cca8cb51122ef71a4c0106501a9e6ac4a567", (13.44153, 17.70116)),
    "85cbf40e9b116d6a3fbd703742b23d4c8bbb842f7139ff78745903c5fb0395a8":
        ("deeecacbed6100aedf75814bab5fda36b776aa74a8e1bbc8c2ac1a6b551c8399", None, (13.53528, 17.88866)),
    "54948434dd72635b61cc1f5878c7c154f6cb11facd9c9bacca8afdf56f879020":
        ("f299fa4480fa3979f2620bbd38f4370bb498535e89514fb38a5bb18a62449fac", None, (13.62903, 18.07616)),
    "d641bc62d881afc4911dcd983f7a8b94926fce77ffe88c950e82204d2e1a84e3":
        ("0d625a2bcd4c42673eed2526db573f19f114bc003596f58e04e2172322ef7267", "19c3f9af0f542406c9758e541291fa29cc1021e4225187578273f7e0b32af44d", (13.72278, 18.26366)),
}
_DIM_NAMES = ("D1", "D3", "D2", "D4", "D5", "D6")


def _omissions(block, offsets):
    has_item = block.startswith(SKIP_ARRAY + b"\x01\x00" + SKIP_ITEM, 690)
    shift = 56 if has_item else 0
    base = (1678, 3178, 4914, 6410, 9065, 10647)
    if tuple(offsets.get(k) for k in _DIM_NAMES) != tuple(x + shift for x in base):
        return None
    if len(block) <= offsets["D4"] + 1951 or block.count(SKIP_ITEM) != int(has_item):
        return None
    seed_only = block[offsets["D4"] + 1951]
    if not has_item:
        return (True, []) if seed_only == 1 else None
    pos = 707 + len(SKIP_ITEM)
    column, row = unpack_from("<II", block, pos)
    if seed_only or (column, row) not in ((1, 0), (2, 0)) or block[pos+8:pos+17] != bytes(9):
        return None
    return False, [(column, row)]


def _directions(block, has_item, mirrored):
    shift = 56 if has_item else 0
    marks = (298, 7639 + shift, 8056 + shift)
    if (unpack_from("<I", block, 508)[0] != 44
            or unpack_from("<3H", block, 676) != ((0x8055, 1, 375) if mirrored else (0x8054, 1, 371))
            or block.count(SELECTION) != 3 or not all(block.startswith(SELECTION, at) for at in marks)):
        return False
    for start, fields, roles in zip(marks[1:], ((26, 50, 70, 90), (26, 46, 70, 90)), _AXIS_ROLES):
        for offset, role in zip(fields, roles):
            if unpack_from("<I4sI", block, start+offset) != (34, bytes.fromhex("12d7106b"), role):
                return False
    return True


def annotate(tree, history, names, scalars, partition, pmi):
    features = [f for f in tree["features"] if f.get("kind") != "plane"]
    if [f["type"] for f in features] not in (_TYPES, [*_TYPES, "MirrorPattern"]):
        return
    pattern = features[4]
    if (pattern.get("D1TotalInstances"), pattern.get("D2TotalInstances")) != (3, 2):
        return
    mirrored = len(features) == 6
    ids = (*_FEATURE_IDS, 52) if mirrored else _FEATURE_IDS
    owners = [r for r in names if r.object_id in (2, *ids)]
    rows = {r.object_id: r for r in owners}
    if (len(rows) != len(owners) or set(rows) != {2, *ids}
            or [rows[k].value for k in ids] != [f["name"] for f in features]
            or pattern.get("parents") != [rows[44].value, rows[34].value]):
        return
    pat = rows[51]
    if history[pat.offset-12:pat.offset] != b"moLPattern_c":
        return
    start = pat.offset + 2 + len(_wide(pat.value))
    stop = rows[52].offset if mirrored else len(history)
    block = history[start:stop]
    dims = [r for r in names if start <= r.offset < stop and r.value in _DIM_NAMES]
    if tuple(r.value for r in dims) != _DIM_NAMES:
        return
    offsets = {r.value: r.offset - start for r in dims}
    omissions = _omissions(block, offsets)
    if omissions is None or not _directions(block, bool(omissions[1]), mirrored):
        return
    layout = _LAYOUTS.get(_pattern_digest(block, offsets))
    if not layout or bool(layout[1]) != mirrored:
        return
    x, = unpack_from("<d", block, offsets["D3"]+32)
    y, = unpack_from("<d", block, offsets["D4"]+32)
    mm = (x*1000, y*1000)
    values = (3, x, 2, y)
    if (not all(map(isfinite, mm)) or mm != (pattern.get("D1Spacing"), pattern.get("D2Spacing"))
            or not _dimensions(block, offsets, values) or not _pmi_matches(pmi, pat.value, values)):
        return
    chosen = []
    if mirrored:
        tip = rows[52]
        if history[tip.offset-17:tip.offset] != b"moMirrorPattern_c":
            return
        chosen = _mirror_ids(history[tip.offset+2+len(_wide(tip.value)):], layout[1])
        if not chosen:
            return
    from ..native_corner_two_direction_labels import geometry_labels
    try:
        partition = geometry_labels(partition, {i: row.value for i, row in rows.items()}, 3, mirrored)
    except (ValueError, IndexError, KeyError, StructError, ZlibError):
        return
    if sha256(partition).hexdigest() == layout[0]:
        if mm != layout[2]:
            return
    else:
        try:
            from ..native_corner_omission_pitch_geometry import observed_partition_signature
            signature = observed_partition_signature(partition, *mm, seed_only=omissions[0],
                                                    skipped_cells=omissions[1], mirrored=mirrored)
        except (ImportError, StructError, ZlibError):
            return
        if signature != layout[0]:
            return
    _mark_features(features, history, names, scalars, partition, rows, chosen,
                   seed_only=omissions[0], skipped_cells=omissions[1])
