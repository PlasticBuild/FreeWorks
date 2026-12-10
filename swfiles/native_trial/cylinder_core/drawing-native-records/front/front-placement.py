"""Translate the measured Front view and its center mark within an A4 sheet."""

from math import isclose
from struct import pack_into, unpack_from


BASE = (.1605, .1055)

# Known sheet, reference-transform, outline, and projected-line coordinates.
# Each row is (offsets, propagation slope, bound or mark offset).
DEFINITION_X = (
    ((2004, 12559, 15378, 15543), 1, 0),
    ((12608, 13336), -.5, 0),
    ((10476, 11578, 11610), 1, -.01432778491136897),
    ((2052, 15479), 1, -.0242),
    ((2028, 15495), 1, .0242),
    ((15511, 16061), 1, -.020),
    ((15527, 16077), 1, .020),
)
DEFINITION_Y = (
    ((2012, 12567, 15386, 15551), 1, 0),
    ((12616, 13344), -.5, 0),
    ((10484, 11586, 11618), 1, -.01395401660933323),
    ((2060, 15487), 1, -.0242),
    ((2036, 15503), 1, .0242),
    ((15519, 16069), 1, -.020),
    ((15535, 16085), 1, .020),
)
DISPLAY_X = (
    ((4047, 4071, 4104, 4161, 4185, 4218, 4317, 4341, 4431, 4455, 4572, 4956), 1, 0),
    ((4128,), 1, -.005), ((4242,), 1, .005),
    ((4374,), 1, -.010), ((4488,), 1, .010),
    ((4398,), 1, -.025), ((4512,), 1, .025),
    ((4609,), 1, -.0242), ((4625,), 1, .0242),
    ((4641,), 1, -.020), ((4657,), 1, .020),
)
DISPLAY_Y = (
    ((4055, 4112, 4136, 4169, 4226, 4250, 4382, 4406, 4496, 4520, 4580, 4964), 1, 0),
    ((4193,), 1, -.005), ((4079,), 1, .005),
    ((4439,), 1, -.010), ((4325,), 1, .010),
    ((4463,), 1, -.025), ((4349,), 1, .025),
    ((4617,), 1, -.0242), ((4633,), 1, .0242),
    ((4649,), 1, -.020), ((4665,), 1, .020),
)


def assert_on_page(xy_mm):
    x, y = (value / 1000 for value in xy_mm)
    if not (.025 <= x <= .272 and .025 <= y <= .185):
        raise ValueError("The 2:1 Front view must fit within the measured landscape A4 sheet")
    return x, y


def translate(data, xy_mm, records_x, records_y):
    target = assert_on_page(xy_mm)
    result = bytearray(data)
    for old, new, records in zip(BASE, target, (records_x, records_y)):
        for offsets, slope, intercept in records:
            for offset in offsets:
                value = unpack_from("<d", data, offset)[0]
                if not isclose(value, slope * old + intercept, rel_tol=0, abs_tol=1e-12):
                    raise ValueError(f"Unexpected Front-view coordinate at {offset}")
                if old != new:
                    pack_into("<d", result, offset, value + slope * (new - old))
    return bytes(result)
