# SPDX-License-Identifier: LGPL-2.1-or-later
"""Move owned copies in the measured 3 by 2 seed-only and skipped Pocket grids."""
from functools import partial
from hashlib import sha256
from struct import pack

from . import native_corner_two_direction_pitch_geometry as rows
from . import native_corner_two_direction_x_pitch_geometry as columns
from .native_body_position import require
from .native_corner_pattern_pitch_geometry import pitch_m
from .native_patterned_cut_radius_rollback import frame


# Replayed mesh-independent geometry, including the complete native journal,
# paired to the measured source partition used by the pattern record reader.
_LAYOUTS = {
    # Four native returns after two-way skipped-cell edits at changed pitches.
    "71b9dae4b18a7e02c56c4f447917027c4bf71239e60ea39a42e3208ee70c7a68": "3473f248dda618112a126ba7e43a1c2aeabd7a70c18d099e794f7b8eb4456567",
    "caecfb8119db143e5bcf06f7aced61906a859feddb1e35176b8af057d8b806e3": "aae3f002de39b626db78b38ac74a663adef1ff38a4d82fccad5f8adb852e529c",
    "d4a2c1da9568ff2de06e42d56b144a18f452f4864110dfdd1ad84c0e10ed0660": "f9270beea0e01c3699751ece73045748c0b19651e915b917ab0491c2804176f6",
    "591561040fa8042a9be155c13ae7cebd4ab2970c85e994a02d45ad405123ca58": "427b0d822b1ed76e991909f8d7f39318b9da54ffc3a8d2e14e9bd0cdcd44307f",
    "e0b153aefda5b12640b3919480f892d3d97f686bd5fdd7b1b61711edf1d893da": "0d625a2bcd4c42673eed2526db573f19f114bc003596f58e04e2172322ef7267",
    "5fd480daa46d16999d9ce848147bcda79d90ecca8b62f9717a677226abd7b322": "deeecacbed6100aedf75814bab5fda36b776aa74a8e1bbc8c2ac1a6b551c8399",
    "a7e44788fa159b75147e247f2cba78709d3f1b561a0e35f7db618436218ee3e1": "f299fa4480fa3979f2620bbd38f4370bb498535e89514fb38a5bb18a62449fac",
    "6e2bbe2b320b95e0a0829c2d275f1e70b70cb57d5c6d7863a468bf6f8654b2a0": "776c786db4b1fae78734fcd9b932f07299b0910e31dc2bb143bbe65c01797870",
    "fd6a899a5730dd88854237f37f84a3797fed4c0ecbcebbd374f0dd1fbc2cdad8": "2640da6b0607cb2b7cbd6e6c56eb3ddb4dd3e862ff3a10cf4c96a1e2e845a5e9",
    "8f2a99b6429a3eccb4a46132be911da3028e6879670cb9c9461e20ce1b7f6015": "32df3fe4168235c28e37b6e021020eddd173c14f667949d920044be29e4e83e7",
    "81d634be344d677f32761f953cb2aa6aeee6070d6bc81bd7c759e8f1d2204f55": "b0447e4f6cfe6f9f6efd529e48967c3657f1dd6f8a0376ffeb39d8a6c33800b1",
    "6468a8f9d15597de135a5103a3508f05ba3dcbd47b326b563c6d7ca2f3b212d9": "36bbfc4c85d3c76f92f318badc0aa43147bf29f013be815ed3d221563fb6d46b",
    "b29f586a4ebeb5d31f5c236cc53fb05f687ed9909fafea29384e0f81ab24fa82": "f74dc7ffc2ffeb777629304723900e759fc39c5897e9fb70eb6a59d1f768d300",
    "92cf85ccd1f39fa7440d6a6b33416a9f311c0741fad9a277e3b647a4bd51a797": "fcca25598fd66bb11e148d353d3c7ddff92c21c41b8d92c58ae9a6466e2d4bbb",
    "23dd93a50ec88591fc6c836e4ecc47b40b91a9869358b20658431153b8b3c687": "a9ffd7879c57cdc431cb7cb2430497543e6afffd0c5a2144086afe6a5a9df76a",
    "cc410fc209f6c21fe25487e21eddd348a6c42ad41033fb4ba481dd85b5a5e46e": "05609dc2df1f811e0287714f30c5e2e612ccfe46c68666f004be5dbc87286abb",
    "cb859fe881ba227e3a098b86789e46ddb9028de96506e1f6235cb66c88c2edfe": "9468d515e2caca847a0d9a19f5b52558e9e780f3fd9f95b0731aaa6202616871",
    "42ada78808f1625edae63806916d1b2f3a4a2b3138bc732cdd8848a2accc143d": "464d0cd3764363f0e1c774b9aaba3aa9b20499a6c5a8316ffc260d894df2a2c9",
    "ce81199f3414db4ea5fa62ffbe7b136227c1338c58741565ebad6221e8dcb806": "fea755f4c289526c686ebf00390cfda2f09b52291a73ef318ca82ffb71dab634",
    # A moved boundary copy retains its own original entity references.
    "5fce8d2c536b4264986e8d5e0d280049b2b8ec8cb2f3d60fa5ccf71bd18c96ba": "1c2c917b83e10744ed077ed5bc68797c2ae90c00b6b2b3f15aa133d83e2f1b22",
    "17b7b711687f23f98c4897248d5153eb1ec0bb0f92e8eaf61ad3e16f7bc55507": "99bf4a3f554812ff74e164fa69018f9b16e57b3edce13d5e9bd352fcbbacf5be",
    # Five fresh standalone omission models after a native mixed-spacing edit and cold reopen.
    "3ff8b28d87557689e3c42c178a9d7b7546c3aba50cf8b5727959256a6c82a661": "beaa5c7c4499cffc20e4644ee4449b2de83432b27cfdd1a090631c0b1839aa9b",
    "74190763fca83fc9c74b34bf13cd77f30b1568340ffe2851e889bb011cd7d939": "b25e23afb85413a898a682ccd872f56bb3ddf7fc932f75e07a841b1aaffa6620",
    "c2c9bf8a6149be2d46665c40387bd7c6f9359cd010f37e65a4c50cea387ef51e": "ea2b7ae22988c444c2e6022ff3e53a698e0e0b45108c5ff704e65eb0f0ba4a81",
    "2147ba25dc45a4644b60af4a3f0d404d9db4858b4848e29bbbe12ed69d2e4c67": "c0f4d570bfa84e1f760d968f409b5d751d8f39f19cbf679c77448e24a54e707a",
    "e5e81e782ea9cc8b4b29c7d0b0cf65dc4c32d233bb7483d55de4e3fbf26d1227": "6f2e23858ce1a4f381fa1facb6f8d0bcdc66453b674330a3e1b5e1e05de2f017",
    # The third native edit and cold reopen, including a separate GUI-authored
    # skipped Mirror. Every trimmed boundary matched through all saved marks.
    "41f8e65320a861e43d30464f21d0331f661a501f6d09c9182251e98e32eeb601": "fc940976e0c870dbdd0cb8255f3787204d028b104884d75e24d874c7b73e250d",
    "450a99a291e46ff6fc5af88fdf6d2b4cb787cee26900617946894ef52ca0fb76": "fa80703dfb7e8ec69366431c017412cbf9316d43f5b61643a2b95062ed9018bc",
    "8928ab382fe8b3518e3693618dd8220900d73b26ab7d08e214607c05606da265": "682fb3eb46614d794f4d4c1997cf05a53afe0c432d46c22326320764c6515cf0",
    "015fa23c219f8a7a8c9eaac0f19a18cc5788d084d588e85a0e49e378caff103f": "820262499892f7e17d72c866f472b13eb25c230dbc867d0a0cffa6e44ab19a56",
    "e0dda1df431aa347ac97a8f1b7ada5ee5c33c314d2c47cb98898ffe8977747d8": "06ebde42b3d9a2c21e1a04674a31b7443acbd9fc27117584f7bffad978513672",
    "3abf2a4714ad65442d5859cb98e3f41b9c61b4a628e96f719fc747ef03e16097": "af8f4449619b9748d59b1bf82f446be654eeddcc418b3a5beaaa4aae91a759a1",
    # Same-part native edit exchanging skip 2 and skip 4. The complete five
    # stages were compared, with native resolution of all 104 prior entities.
    "b367de81ee2f0ecd2dada4cb268e74edad410ffc4bc7c78c9216ca8779ca4728": "59d27c58bda468b302194da40a23f740c07ba4d55a82efc7878e564bba3ad50f",
    "6af10a1821374d83a87c5b0383e52a0a4b24f93978c94b9929fd51b79127f531": "e5a859dd8a98125349387291b4b0deac8939413e3812adad8846503f70dccc99",
    "7cf8c41baad6b680fe0eb4bb6462253ca2d034dffb206a09fc80a12386d67256": "a8f300463b243c89e3cb1add6272ea054df77bee4344e555aad4aa2720522d64",
    "204fd2c7591d826b727904b2a6bd86d9378d95657b52596930274098d7f75be6": "a2acf8e57aaa334eee537cfc882f2478577f25effc8418359d2e3a7ca1bccc98",
    "bb16c1a1456a1dcb15daa924e2266e3541f63d9e07d1c46058bc9faef7961cec": "9c49ed770567dc493102b4abae698cbca87cf2370de490169e5495bd364d8bc7",
    "031f802ac86fe633f1404c2ac3e9259efb6f940c0bf9483647b84180338017a5": "95c3dd0a8fefb9426d125392518a25c3ec12d065658c33254d7e97de2a193e53",
    "705ce56c8f641970685e6222555d92c67e913e3fdfec1103a9322bc6530274a4": "5ec491869cdfe203f3a475b1377a301e9b71cc1b5155dc92976a65a7d1cc9fb9",
    # The same five models after independent SOLIDWORKS X/Y edits, complete
    # boundary and reference verification, native Save and cold reopen.
    "fce396af9d41b4a37b23cd595d9c30116ce164466c981b7c34e475bc52a47d4d": "e99e1fad9b051079dda855f8325083c1bd3ed896a115a385d42801537c3a9289",
    "5ca6be21c44194168f19825c5019a56204605070a914b846eff35214cb802a2f": "a1363e803899a92ebbbabd5ba070c825041800dca02f6edeca7e8f843b7d36a3",
    "c66d099004f637bceaf1a026d99419b5611e6de1dc0b017ef8cdf14bc0f181b7": "4905b2c31dea5c12df18d0b666c9a62e9a2c7fd2097e63e40331dd10170aae02",
    "7a144850a67b4a965779062452e2f312b25d5e48863740322ef2bbfb5c2eb697": "479fa4275cd7736d14110ab8845dc68f6810a8dde81a1a5000c349fbcb7a4430",
    "e4cf80448ab3001a292796e79585dd677b5829def529e1e1e946cc145bd41251": "c109960e3a8a9b740d41dea6ac737d51453933ec6dd1f3950d7186f0d3c2270d",
    # Native XY resave after two registered offline edits of each omission.
    "d0f184e50e6cec50e47f0c5730a9b0741be02696ad6f688259bdb77248bc052e": "fdfc4d8335b7c70af16b99a911e7e377c13375d15bff5a8c47b66da125c6cc13",
    "96f3b223ccfb161de31a67d70f9f30c6a1642660934f96511705d6b759e02154": "8afffb1245a12e1edff761865ddbb2a518563bab11122080d7c7875aa73d31f3",
    "45e883fce9b6dfdb8c5f1e971798fe0e41bdb683faf3418348a9f608aa3a8fa1": "02dd9fe79cd49acc764568719c3576bb472ac06eddb193fb491e5996312227bd",
    "989b38ce869ca7f8739b64c209ec32e0321f5bed762212f1fdc9411ca0e33016": "225d752159cfdaecb85cb2cb21536842ab68c7af85a06871696661bc6317c832",
    "a1331151e92f1378d1d722ca97f85ed411713db5126aab4ca272698b4d110ed3": "af0ce5f708d563fc82da3a53582ecd439e2d0b1f7258404d63aaaf26f993b5be",
}


def _cells(seed_only, skipped_cells, mirrored):
    skipped = tuple(tuple(cell) for cell in skipped_cells)
    if seed_only and not skipped:
        return {(1, 0), (2, 0), (0, 1)}
    require(not seed_only and (skipped == ((2, 0),) or (skipped == ((1, 0),) and not mirrored)),
            "Unknown skipped-cell layout or seed-only Mirror")
    return {(1, 0), (2, 0), (0, 1), (1, 1), (2, 1)} - set(skipped)


def _pitches(x_mm, y_mm):
    x, y = pitch_m(3, x_mm), pitch_m(2, y_mm)
    require(min(x_mm, y_mm) >= 10.0005, "Leave 0.0005 mm between the repeated Pocket cuts")
    return x, y


def _read_columns(partition, x, y, cells, mirrored):
    reader = partial(columns._column_geometry, y_pitch=y, cells=cells)
    return rows._inspect(partition, 3, x, mirrored, grid_reader=reader)


def _read_rows(partition, x, y, cells, mirrored):
    reader = partial(rows._cell_geometry, x_pitch=x, cells=cells)
    source = rows._inspect(partition, 3, y, mirrored, grid_reader=reader)
    corner, slope = rows._row_corner(source, y, mirrored)
    require(corner["pvec"][0] == slope * (y + .01), "Wrong native sketch-edge intersection in the last row")
    return source, corner, slope


def _key(source, y, cells, mirrored):
    original_x = columns._encode(source, .012125)
    row_source, corner, slope = _read_rows(original_x, .012125, y, cells, mirrored)
    active, history = rows._encode(row_source, .0145, corner=corner, corner_x=slope * (.0145 + .01))
    return sha256(pack(">I", len(active)) + active + history).hexdigest()


def observed_partition_signature(partition, x_mm, y_mm, *, seed_only=False, skipped_cells=(), mirrored=False):
    """Return the original measured native partition ID used to bind its feature record."""
    try:
        cells = _cells(seed_only, skipped_cells, mirrored)
        x, y = _pitches(x_mm, y_mm)
        source = _read_columns(partition, x, y, cells, mirrored)
        return _LAYOUTS.get(_key(source, y, cells, mirrored))
    except (KeyError, IndexError, TypeError, ValueError):
        return None


def rewrite_partition(partition, old_x_mm, old_y_mm, new_x_mm, new_y_mm, *, seed_only=False, skipped_cells=(), mirrored=False):
    """Change the two spacings with the recorded occupancy and every preceding feature intact."""
    cells = _cells(seed_only, skipped_cells, mirrored)
    old_x, old_y = _pitches(old_x_mm, old_y_mm)
    new_x, new_y = _pitches(new_x_mm, new_y_mm)
    source = _read_columns(partition, old_x, old_y, cells, mirrored)
    key = _key(source, old_y, cells, mirrored)
    require(key in _LAYOUTS, "Unknown omitted Pocket grid geometry or feature history")
    if (old_x, old_y) == (new_x, new_y):
        return partition
    result = columns._encode(source, new_x) if old_x != new_x else partition
    if new_y != old_y:
        row_source, corner, slope = _read_rows(result, new_x, old_y, cells, mirrored)
        active, history = rows._encode(row_source, new_y, corner=corner, corner_x=slope * (new_y + .01))
        result = frame(active) + frame(history)
    verified = _read_columns(result, new_x, new_y, cells, mirrored)
    require(_key(verified, new_y, cells, mirrored) == key, "The saved edit changed other native data")
    return result
