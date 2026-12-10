# SPDX-License-Identifier: LGPL-2.1-or-later
"""Resolve both stock edges of the measured native 2024 rectangular Pocket pattern."""
from copy import deepcopy
from hashlib import sha256
from math import isfinite
from struct import error as StructError, pack_into, unpack_from
from zlib import error as ZlibError

from ..native_grid_labels import _wide
from ..native_counterbore_pmi import caption_offset, caption_string
from ..native_patterned_pmi import PAGE_SIZE, read_hash_rows
from .linear_grid import SELECTION, SKIP_ITEM
from .named_rectangles import annotate as annotate_rectangles


_TYPES = ["ProfileFeature", "Extrusion", "ProfileFeature", "Cut", "LPattern"]
# Native partitions, complete pattern records with six D4 values normalized, and Mirror records.
# A matching boundary alone cannot distinguish the two original lists on a Mirror.
_LAYOUTS = {
    (2, False): ("055e4c223a7f9c4f29ee7b2220f0e13a51577a4031ea907e86abe860584afa9f",
                 "54f7c673ff7d9c8466c7e09843d140eb883850f4afbc41024745cfccc4240523", None,
                 "6b17d882c08770d3533e0a1a0ad8014bd444b72c4843ff0b8f9657cce51b8c18"),
    (3, False): ("b20cccef880f2ce37b98a69913a62a5209102e1cea7867449d0754af57996e7f",
                 "d2f65a7b3039d7ed087e46866ef23cbc61a42a6bae75af239fe333e8ee96f906", None,
                 "652311df1a7879e52f17e1d4873c3ea88abba844320db31bdf001dc83daa7b8a"),
    (2, True): ("456626ee78a388a7ecad5b6e34301bb4a8ec0fb00b1cddd7e15ffb2fe3934d26",
                "9ec62eb3a7ab65855116f011cd1f52d32cdc0efc8db46fe774894dae61ee9883",
                "e193fd324ddab1f7af98235e71dad8f0c27b704b948fca0c9c7f02a789ec3521",
                "67565028b6daf11510a9530d50112dfad549f563cab19ab78871c53422b2b479"),
    (3, True): ("f2ec8b4e51e07e9591e58c164835b5d52ed8e68cf555dac0cb814f643adb9389",
                "23e935206c0c9ec0faa5ce53b34a7ec4ed498c28728adeda38a6ddbeafceacc8",
                "257d732139c9c1bb13c1165c4b4ccef04b89931b6bc6e59da66dfae85a9376c1",
                "a0cb46e46c60779e88c2dc5ea61acdd653df59c30dd01439a3aabd06c736253e"),
}
# Pair complete pattern/Mirror records from the same independently reopened native D4 revision.
_RETURNED_RECORDS = {
    (2, False): {"0db32add9c9b7f7a3f024be5e9b4e16c20fdb83243eeb102bef9a0ca7b75865e":
                 (None, "ec4f87a89e084388253e7b83165bad1b9990b0b85918226c3a67b397857b29f7"),
                 "89d2fb61688d8091e4a871f687ad9f3c34eccc664ddc5a2c55bda4f556ab0e29":
                 (None, "dee1a8bb7156eca1a0df8b773c19fedb5edf02afb9d98d3e111ac5e5317b9552"),
                 "9227a08ff6a4efa7140e8a7709fc3fc7830df4351fb16fc6288923bd16b3a218":
                 (None, "84ec8c62f0fa52088444ff59663f96bc86d46d7a5464e82524ee28f29d42d7ae"),
                 "6b47f6bc5590c18e01f8f8ec2c134b594babcc64f8c967d1d528f72af21f11bd":
                 (None, "4cab6086c52d822273649354d5c74b566f7719351af1c82671b99899b7d712d1"),
                 "1228c2b084587353e20666d7ad480b641a8687700f357e87f34b75aaa9425612":
                 (None, "c7c6ed2a33177e8da5faaae81fc49a266da944ec0786c1cf8fda5589b34b4abd"),
                 "0adfff8e271aa4708f7ede6597c39b2c25c12d470227c58dc26a0b949a6e4a64":
                 (None, "8cc207745fadc7023b3f35f784b574337ed8b06d88c9b522fafa1fa2ad38f060"),
                 "1a771ee8f5fcf3e19986f5db10e53591c4120595a69ea69e20d28cb0c179db52":
                 (None, "40a34bf896fa93047218ca0e85c22e355d24b2cc05aae3a9aefaa1bf9ef29703"),
                 "9053bac05b48fd3f24cbc330e06cc60df6eba617143ba1c8e3969228e3878dc5":
                 (None, "1ba27c5d0d597016df5ea43a8e9a69be55f48ea8dc89887904a7f2852fbf334e"),
                 "a88d6859d68d64518e93030c58a466e47a9affa969c80e1f4cc28c07badc047a":
                 (None, "4d2d69425c884d63f6113a4e4c4129fb074d3b12daedc9da0d241dad7186d8c2"),
                 "98dd3b1dad954504268724402983108b074b18ae60dd561ee82b9abc81375a5c":
                 (None, "e764b9a4d50a9571c55a0b342e5c3d1b636a707b44a0afb4220419bf6bb52136")},
    (3, False): {"58631f672fdda62d918fae14b1baedecde5e6e7d22d1f221d50733838589bab6":
                 (None, "62a686343702c393ba2f81e133d732956f1022865c4b66eb9cf4165e2733464c"),
                 "e3e218694473a4d45702e56021ba294523689a943dcc59d913863a311ed2b248":
                 (None, "ae961ee449a1de0ba53546d4ddd20bea9931e646ae008dce8d398592f657fbd7"),
                 "a51dc08e7089c265e3a28943eb59d3bb2b1c217ea1bf3c88adb797046eb99b2e":
                 (None, "46dc8d4c3427c09143212c2d391ff3b5fc2b791bf323ad5d00306aa776846c93"),
                 "b4ab9d1ee7ac20217ab58b758faac5a11b629bd9c00f35fa36dbafc47b55b35d":
                 (None, "21e1c761aab16372b901710b4725f729b81e70b028355aec40c0c76810f7e2b4"),
                 "1795287de6f0992ad5eba27d33e447d578138d1cf09835abd29e52889401849e":
                 (None, "68df5be2b18cffc21ac4b0e51de5e8920f12ca2b07e760d36054cd82a6a0376d"),
                 "72674d56c1d1321f79e7fd0c454988e1120a953f6dc75f0f7f1d0cdaaa1cc603":
                 (None, "bdb62f4379ee97de369b823c4081e446c7c8e1407feb03a2f9b9cd1ab49574e0"),
                 "1649fb33e17dc5d73c8d86e6b2ab472e4cfb38122c8b566e8256d8cc25afe263":
                 (None, "56091075d4bde86d110161b926e8e97dcb075ce2de7cc68cce56265cbc3fe9fc"),
                 "38f1570ffb46e55592f870e8a6e4f388f9b8afdf9be6b8fb308b4d5c9f3361e5":
                 (None, "8184480e834697c04ee10e0c2785adf9d15890d164559bf08a2b99d80dc76959"),
                 "4e21b6a6900479a887b6099be20cd3c65762bdefe30c485f483c72ab68f16c27":
                 (None, "be8e4d65b34e4606e11ad18634f34232eecff7bd568f0f521977587a08608eea"),
                 "d499d30410cad279b140b7359066f2de6d7d673b3f92fe19ab5e7abdffd7b51d":
                 (None, "d2a101d564c1b8cd962eccced23e0b25f82771c31f77954f51325804ff7c8f49")},
    (2, True): {"1a856fb33a7b7c2e9d38dbdf7e919e37d100c046980105052c80d2fea8195480":
                ("bc1d75775e1d6edde853bb9003c282557d935d4769c79d9e3402f365f779917f",
                 "67d4dc45be9170a7dc27b101f96b62fa0331bfe00fecfbae2d03cf6988063c67"),
                "fe9cf3db2890c09fa0de68116eb1000c014380e2c05183b1823d2eb84f282ee0":
                ("3829e81470913b2cbbb6b55d66f2f50b1be392f20593c4afd001ecde65b3d9d2",
                 "0a7fc738123d26d3be072362df8c0d93adb2268f21326f68e8beaad88cded1ba"),
                "d322664aa90df591d7c313a6a46b42d1c190ee17537969895e03a508c3f74ca6":
                ("c38a3c9f59685a5e3a12f967c9a2e43e70a3e9ad0e72746220f5e0334b4c24bf",
                 "e76c17f20fb17a675d22837b3991a2284a84fc1d7eed9e7201b417ed22c797dd"),
                "f51c5322f65d1a744e0e970c58f346ef47f7d7e372fced2570e347e924ccc321":
                ("0b0835990a2bff647e217969cf0540807bbd3eb0d41035944ffe9f34bfda1234",
                 "f904b4e58326bf378265869be2b668a4f81500ee1b9f7f299dca72118cb6d777"),
                "50f2a244b569a0efc53f5c0ae7b108f179ec478c7d5fa051f294f93ff22f35fd":
                ("0d7d904de622c0368b493db1f78e20ed7eabaa6e754b9999cd6fd0e76588a2dc",
                 "a240e7592b62eadb4f443ce264eaf2a0b076766e3a4a5b671dcfba15e0651545"),
                "655da551f0c802239146f75d1055b4f4e253c688ba5c0eb93ae5f0e945af47ed":
                ("c357e27c4518d2a8155a299f8722bc68b2ebd8ad6d1dd4538b6b0704cb946d20",
                 "3e5156b9fcbc9e3ded3076f49c084e0e6155769f10467384319f3a7295f37fd1"),
                "4f3c5f251e387c0083146b0dbab0fef0e474b620ad09da99891cf52617ef61fd":
                ("883c7b56c004b18ce1fde90b719ca86b4aeea609280c4f79a03c5992f300526a", "dc3434ae92e4dace4324a127b54f5b913a50083a44d3f5e7ebd4a6a37945d615"),
                "5d52198c2d5acb24436633dc21c13e9c81d929c17e3211431a9c7aa3eaf4b23e":
                ("6612f32626d7ee7869403fe19d3e9bdddb4850bba57a0da916393c643242a387", "185c040a6e3ccc466d998b4b035aeac6029e7aa55936d9be51da88c501ae8c3d"),
                "833f2a3bba1de836e890b2011c49c07b84d283c85832e0a9f7cb67bcb3bbbfd7":
                ("c9ea619d3f16df6636222ed66a10f84f66ab790d087404947d4d98124d77ef40", "0b7b0f7a7667f00bb8a9a4db898f6078f11808fd4896c8153f693f1eee207330"),
                "a4bcb31d530ffd8ae325f94260b97631334f3214294808734e30606e700d6f5a":
                ("761358e3e492511027685e08d9dca045a69dae6f79395e75decd0af9dfce1b6c", "2ee1162e2edcda74d865484c0d061a2bd1cbc51f77b1feb65811b72c40da2e88")},
    (3, True): {"42053612767e851a16b116d2b345e2118374238a95343cd5cb68702123b7d415":
                ("4e26968ccf0eb6c0d8fc572ae385ab06a2e666a37fdcceb7627254d7ee67cdeb",
                 "197fc73474c9ce19eff388766f71261a2f60d5b279566f81974ba31a6bc1b9b9"),
                "486d73f4ac41587f8b0dca3b78d1eff6265b58a97cd150321780058e724d2398":
                ("aee58dbea7e75554720a37df3731f75dbc3f04fd047891b47bf8eb148110ec1c",
                 "23bac03c9364f2db9419a8f8ab29e952b0ece4804243f7a59a0d78c3441b8a39"),
                "47c086987775f5d5ea927dc0ff3395712ef0e32789bba449a3dec0689995c953":
                ("bdabeb3c46b1b1fef783ac750e090710288896907d6af9fd60d9baa4f3d4acd4",
                 "23c9c2a450ded707871222273c5ccae7aa2f7173bab74214d1c535e809bb0760"),
                "6a0fefefc513c2f8473d5448b924f4e4f752b0d3d495ae6ffb4bfcaf7478f36d":
                ("7f61b356ba85daab97339215fe51669dcd0759ba57193e190237f2bf8e8acbc1",
                 "f12ee8f3746efab66cf83fcecb10f7857dbcb77ed16f62b3684d5c479160f2c8"),
                "5419d39977e10af4adce48bce5e3ce73db0c5079ca5e19eee8e3b8bba35af51b":
                ("109d2a34e9150567048b618b8f9de269990ce997c8103cb1c5ee84ea8f92ac8f",
                 "4e5b4db9de5008e3d69d201dbb11d239570cbf2d4b91d43e803da82e287e2f23"),
                "dc5a88faf7f24d17bec3c16b73b1f6c1dc43687dd2df48092773ada704840b87":
                ("c106336eca25a072bede73eb1ff94fda3df0ef5c11cdf41679fc3e446a33fbb1",
                 "93b381207c6896ad6449094af3ba1c49cd57f30b4a43fe32ce551f4972eb3f9f"),
                "c1e5d54fed22910ee96b68b5d27a947c35d64de576f0f52045016d6d17396010":
                ("bc52065a54a72ff69e49f7892c20e3063d36932a5099495550d3e94908f6d55b",
                 "93bb01212eee7283aa0fd7b716dfe69c1f2e1d590393998ec0c8118752385043"),
                "63bd519211d4d5cfa336eb4754ce30915400e8716519be3a3c43413837a3b983":
                ("148e13440cdd1365e4d3048c7dbef0f78c187e6e1daa5637a7de7c73a37dc9a5", "3ce60764fa984c93afdcca5d51983f64eef04f276a44e67bc3daa2761c9b94a8"),
                "f3e027eeb5220740889241e7df157c78ca82b4a3c412b70faddad604174f293d":
                ("1be285ac69679344f25317a4ba97c7845af8ecf160f3933119ae647e63ced41a", "aaa6bb6a649a3de84fea33113f8a633c573b8521d80cbd40cb4c8107161eaaec"),
                "4b770e9c34eb77ba50a854d884f33dc9fbe9378519ed2809a6b68927cf92751c":
                ("463a321c3ac13532849b06e39a821561eb3be980c8d244dc290cb4d9f24fab2b", "8060a8dc34d33f34a642f6da8f2459c74220898e2718216993638acb26f3afea"),
                "f1fe7b38cbe6c8d008992e27dbf0231e25529bfd9653081fa761879ea677f5ba":
                ("0df3c1a42b42a4994a0f37840861f339cdf4d99400c08fec9d2d8425402ef23b", "6635f33fe217847699c1a218b136a38c060e3a07651b713861817f8307617d90")},
}
_FEATURE_IDS = (26, 34, 35, 44, 51)
_AXIS_ROLES = ((1, 3, 2, 4), (2, 0, 1, 3))


def _dimensions(block, name_offsets, values):
    for i, (name, expected, owner) in enumerate(zip(("D1", "D3", "D2", "D4"), values, (45, 46, 47, 48))):
        at = name_offsets[name] + 32
        if i in (0, 2):
            value, ident = unpack_from("<I3xI", block, at)
            replicas = (373, 397)
        else:
            value, ident = unpack_from("<d3xI", block, at)
            replicas = (55 if i == 1 else 63, 389, 413, 559, 583)
        if value != expected or ident != owner or any(unpack_from("<d", block, at+k)[0] != expected for k in replicas):
            return False
    return True


def _pmi_matches(data, label, values):
    if len(data) != 3*PAGE_SIZE:
        return False
    captions = {(name + "@" + label).encode("utf-8"): (value, subtype)
                for name, value, subtype in zip(("D1", "D3", "D2", "D4"), values, (b"", b"Linear", b"", b"Linear"))}
    seen = set()
    try:
        for _, record in read_hash_rows(data):
            for caption, (value, subtype) in captions.items():
                if b"\xa7cadText" + caption_string(caption) in record:
                    pos = caption_offset(record, caption, b"<DIM>", subtype,
                                         dimension_type=1, reference_owner=b"<objID=0>")
                    if caption in seen or unpack_from(">d", record, pos)[0] != value:
                        return False
                    seen.add(caption)
    except (ValueError, IndexError, StructError):
        return False
    return seen == captions.keys()


def _pattern_digest(block, offsets):
    normalized = bytearray(block)
    count, = unpack_from("<I", block, offsets["D1"]+32)
    original_x = {2: .017375, 3: .012125}.get(count)
    if original_x is None:
        return None
    # Restoring X to its original control preserves the existing D4-only witnesses.
    for pos in (0, 55, 389, 413, 559, 583):
        pack_into("<d", normalized, offsets["D3"]+32+pos, original_x)
    for pos in (0, 63, 389, 413, 559, 583):
        at = offsets["D4"]+32+pos
        normalized[at:at+8] = bytes(8)
    return sha256(normalized).hexdigest()


def _references(block, offsets, mirrored, digest):
    if (_pattern_digest(block, offsets) != digest or SKIP_ITEM in block[:offsets["D1"]]
            or block[offsets["D4"]+1951] != 0
            or unpack_from("<I", block, 508)[0] != 44
            or unpack_from("<3H", block, 676) != ((0x8055, 1, 375) if mirrored else (0x8054, 1, 371))):
        return False
    positions = (298, 7639, 8056)
    if block.count(SELECTION, 0, offsets["D5"]) != 3 or any(not block.startswith(SELECTION, at) for at in positions):
        return False
    for marker, fields, roles in zip(positions[1:], ((26, 50, 70, 90), (26, 46, 70, 90)), _AXIS_ROLES):
        for at, role in zip(fields, roles):
            if unpack_from("<I4sI", block, marker+at) != (34, bytes.fromhex("12d7106b"), role):
                return False
    return True


def _mirror_ids(data, witness):
    if len(data) not in (1213, 1215, 1288, 1290) or sha256(data).hexdigest() != witness:
        return ()
    # Two repeatedly rebuilt native Mirrors inline the same Default configuration reference.
    shift = 75 if len(data) in (1288, 1290) else 0
    if shift and (data[348:361] != bytes.fromhex("10811301140102000010d7106b")
                  or not data.startswith(b"\xff\xfe\xff\x07" + "Default".encode("utf-16-le"), 391)):
        return ()
    count = (len(data)-1211-shift)//2
    if (unpack_from("<HH", data, 676+shift) != (0x8055, count)
            or unpack_from(f"<{count}H", data, 680+shift) != (437, 375)[:count]
            or any(unpack_from("<I", data, k)[0] != 2 for k in (219, 912+2*count+shift, 995+2*count+shift))
            or unpack_from("<6d", data, len(data)-110) != (0., 0., 0., 0., 0., 1.)):
        return ()
    return [51, 44][:count]


def annotate(tree, history, names, scalars, partition, pmi, cmgr=b""):
    features = [f for f in tree["features"] if f.get("kind") != "plane"]
    types = [f["type"] for f in features]
    if types not in (_TYPES, [*_TYPES, "MirrorPattern"]):
        return
    mirrored = len(features) == 6
    pattern = features[4]
    count = pattern.get("D1TotalInstances")
    entry = _LAYOUTS.get((count, mirrored))
    if not entry or pattern.get("D2TotalInstances") != 2:
        return
    ids = (*_FEATURE_IDS, 52) if mirrored else _FEATURE_IDS
    owned = [n for n in names if n.object_id in (2, *ids)]
    rows = {n.object_id: n for n in owned}
    if len(owned) != len(ids)+1 or set(rows) != {2, *ids} or [rows[k].value for k in ids] != [f["name"] for f in features]:
        return
    if pattern.get("parents") != [rows[44].value, rows[34].value]:
        return
    at = rows[51].offset
    if history[at-12:at] != b"moLPattern_c":
        return
    start = at + 2 + len(_wide(rows[51].value))
    stop = rows[52].offset if mirrored else len(history)
    block = history[start:stop]
    dim_names = ("D1", "D3", "D2", "D4", "D5", "D6")
    dims = [n for n in names if start <= n.offset < stop and n.value in dim_names]
    if tuple(n.value for n in dims) != dim_names:
        return
    offsets = {n.value: n.offset-start for n in dims}
    if tuple(offsets.values()) != (1678, 3178, 4914, 6410, 9065, 10647) or len(block) < offsets["D6"]+32:
        return
    original_x_mm, original_y_mm = (17.375, 15.25) if count == 2 else (12.125, 14.5)
    x_m, = unpack_from("<d", block, offsets["D3"]+32)
    y_m, = unpack_from("<d", block, offsets["D4"]+32)
    x_mm, y_mm = x_m * 1000, y_m * 1000
    if (not all(map(isfinite, (x_mm, y_mm))) or pattern.get("D1Spacing") != x_mm
            or pattern.get("D2Spacing") != y_mm):
        return
    values = (count, x_m, 2, y_m)
    observed = _pattern_digest(block, offsets)
    record = entry[2:] if observed == entry[1] else _RETURNED_RECORDS[count, mirrored].get(observed)
    if record is None and not cmgr:
        return
    if not (_references(block, offsets, mirrored, observed) and _dimensions(block, offsets, values)
            and _pmi_matches(pmi, pattern["name"], values)):
        return
    chosen = ()
    if mirrored:
        tip = rows[52]
        if history[tip.offset-17:tip.offset] != b"moMirrorPattern_c":
            return
        mirror = history[tip.offset+2+len(_wide(tip.value)):]
        mirror_key = sha256(mirror).hexdigest()
        chosen = _mirror_ids(mirror, mirror_key)
        if record and record[0] != mirror_key:
            record = None
        if not chosen:
            return
    from ..native_corner_two_direction_labels import geometry_labels
    try:
        partition = geometry_labels(partition, {i: row.value for i, row in rows.items()}, count, mirrored)
    except (ValueError, IndexError, KeyError, StructError, ZlibError):
        return
    signature = None
    known = False
    if record:
        try:
            if sha256(partition).hexdigest() == entry[0]:
                known = (x_mm, y_mm) == (original_x_mm, original_y_mm) and observed == entry[1]
            elif x_mm == original_x_mm:
                from ..native_corner_two_direction_pitch_geometry import observed_partition_signature
                known = observed_partition_signature(partition, y_mm, count=count, mirrored=mirrored) == record[1]
            else:
                from ..native_corner_two_direction_x_pitch_geometry import observed_partition_signature
                known = observed_partition_signature(partition, x_mm, y_mm, count=count, mirrored=mirrored) == record[1]
        except (ImportError, ValueError, IndexError, KeyError, StructError, ZlibError, OverflowError):
            return
    if not known:
        if not cmgr:
            return
        try:
            from ..native_grid_semantic_records import record_witness
            from ..native_grid_semantic_geometry import source_signature
            body_id, times, idle_mirror = record_witness(history, rows, block, offsets, cmgr, count, mirrored)
            signature = source_signature(partition, x_m, y_m, count, mirrored, body_id, times, idle_mirror, cmgr)
        except (ImportError, ValueError, IndexError, KeyError, StructError, ZlibError, OverflowError):
            return
    _mark_features(features, history, names, scalars, partition, rows, chosen)
    if signature and pattern.get("source_id") == 51:
        pattern["grid_geometry_witness"] = (signature, x_m, y_m)


def _mark_features(features, history, names, scalars, partition, rows, chosen, *, seed_only=False, skipped_cells=()):
    mirrored = len(features) == 6
    pattern = features[4]
    ancestors = deepcopy(features[:4])
    annotate_rectangles({"features": ancestors}, history, names, scalars, partition, class_shift=8 if mirrored else 4)
    plane = rows[2].value
    for sketch, size in ((ancestors[0], .040), (ancestors[2], .010)):
        profile = sketch.get("sketch", {})
        dims = profile.get("dimensions", ())
        if (sketch.get("parents") != [plane] or profile.get("rectangle_anchor", {}).get("kind") != "origin"
                or len(dims) != 2 or any(d["system_value"] != size or not d["driving"] for d in dims)):
            return
        profile["native_plane_support"] = plane
    features[0].update(ancestors[0])
    features[2].update(ancestors[2])
    pattern.update(kind="native_corner_two_direction_pattern", source_id=51, originals=[rows[44].value], source_ids=[44],
                   axis_ends=[([0., 40., 15.], [40., 40., 15.]), ([40., 0., -15.], [40., 40., -15.])],
                   reverse_second=False, native_axis_reverse=[True, False], axis_owner_ids=[34, 34],
                   native_axis_roles=[list(r) for r in _AXIS_ROLES], seed_only=seed_only, skipped_cells=list(skipped_cells))
    if mirrored:
        original_names = [rows[k].value for k in chosen]
        features[5].update(kind="native_corner_pattern_mirror", source_id=52, geometry_pattern=False,
                           originals=original_names, source_ids=chosen, plane=plane, parents=[*original_names, plane],
                           native_parent_ids=[51, 2] if len(chosen) == 1 else [2, 51, 44])
        features[5].pop("seed_candidates", None)
