# SPDX-License-Identifier: LGPL-2.1-or-later
"""SOLIDWORKS 2024 structural witnesses for full two-row corner Pocket grids."""


RECORDS = {
    (2, False): ("b39e1b8afa6f41a172778bc38195fe554b6537aba4bed61619c003e7122ddd3b",
                  ()),
    (2, True): ("a05213a6d8a86cd0751857ade6752e8f008e636c2d81314fa010c190bde3e448",
                  ('58e5a373ac45ffae8143e552effb205d70ee06356c38db702e79d28ca0bb514a', '6eeda48cc3a3eaf59d7b33f0c8a0a2b3422b7420728ff75e37acbb3e53ed6ba3')),
    (3, False): ("3ffd02ddfcc4fe62df27683a5c3222d81c4451b2b1abbbeb3662a485d2922968",
                  ()),
    (3, True): ("256914c9bdb7a076df10be325071d0666c0226ea014345e8d310a574cfbefff0",
                  ('5297d1f211f568937f9f17cfd2c52114e3cd1ae6e4effa72aed7f747d672cb10', 'c8f38ac32f65d3bcff65adcaa2862c0ac82817040d224d619106f90e949499e7')),
}

GEOMETRY = {
    (2, False): {
        "73372f55d6fdd742ce2975faa8cd22e9e40fee12f0ee9b5acba11d3fb77cb121",
        "855ed1b9ebb752ee96dcdca35d94d63e230b9add429fc8af4644991b4ff413fe",
        "ad2c0eb7ac53199aa11ac8c720631facae33e909b221576a45075234b79038b8",
        "fadb4cf2565179c2d5a941bb2fcd98c0f50a2dda2f54a4283f9122dd9282aca5",
    },
    (2, True): {
        "16860ae43d07ac4555d0a6e5ff75d343b60d9f073b0a855f142c1b57871a52df",
        "28ee8d1d6f0dea74ae12856c8d6e1912dbeeba3a05be0d49b85f9e15ce32e070",
        "540e8c4f728263cc3b66cea8fc8bec9206b4d6db050150fd0db73713e3b440b8",
        "bcbaa84c4f11662b233594b4728cddd5419229f79c9c782be8ff9570a10688ee",
    },
    (3, False): {
        "42821d61a152b7730a1e9202d2f1e5b74b16a14d4e25d3c013a11f168c085f37",
        "997d757fe5ea845ab7fba097ee7fe9267cc3dd743e00e353381e76b1c9853d9e",
        "c87f7f407e1969aaf925fa8f4f80acae915ba3434ba5d4957f4276ffbc94fd47",
        "cee1cc7874396c7e0da7dcd916b5531d79e3b8a8abd27f1dc97b2eeca8ad526f",
    },
    (3, True): {
        "69586e66c649930a1c859c97afc7b52c6411c9f8a014726cf080453d58791217",
        "af2a800cf0f3a01532e900dce417cec828eda156c06473d62ef656127abce2ed",
        "cc384c2619d11270e17f547e144aa2b3d5e0bc649d140c8cb27ad3c19b6533ef",
        "e409f5d473fcb1cc97db3c7033b6e8987a1b003a9a32a16981c4ce075657de33",
    },
}

IDLE_MIRROR = "7f55cfc41baf454860c774dc72a711d94a859a770700026eab7106fe1ddfca83"
IDLE_GEOMETRY = {
    (2, False): (857, "ced601d0dded8ad8373e171ce289ff9adfc89f94fc17f432dc6c61dd0ac6d6ae"),
    (3, True): (2285, "02dc31821fe890b1a9fe3910181a368528801e97f0df4d1881a0e3e336c619d0"),
}
