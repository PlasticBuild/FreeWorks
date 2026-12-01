"""Generates this folder's images: a seamless water ripple (normal.jpg, OpenGL convention) and its faint
caustic light (color.jpg). Neither ambientCG nor Poly Haven has a water ripple set; these are the add-on's own,
CC0 like the rest. Run with FreeCAD's python (numpy, PySide): python make.py"""
import math
import os

import numpy as np
from PySide6 import QtGui

N = 512
HERE = os.path.dirname(os.path.abspath(__file__))
# (wave vector in repeats per image, amplitude, phase): integer vectors keep the image seamless
WAVES = ((3, 1, 1.0, 0.0), (-2, 4, 0.8, 1.3), (5, -2, 0.6, 2.1), (1, 6, 0.45, 0.4), (-7, -3, 0.35, 2.8),
         (9, 4, 0.22, 1.7), (-4, 10, 0.18, 0.9), (13, -6, 0.1, 2.4))


def ripple():
    y, x = np.mgrid[0:N, 0:N] / float(N)
    h = np.zeros((N, N))
    dx = np.zeros((N, N))
    dy = np.zeros((N, N))
    for kx, ky, a, ph in WAVES:
        t = 2 * math.pi * (kx * x + ky * y) + ph
        h += a * np.sin(t)
        dx += a * 2 * math.pi * kx * np.cos(t)
        dy += a * 2 * math.pi * ky * np.cos(t)
    return h, dx / N, dy / N


def save(rgb, name):
    rgb = np.ascontiguousarray(np.clip(rgb, 0, 255).astype(np.uint8))
    img = QtGui.QImage(rgb.data, N, N, 3 * N, QtGui.QImage.Format_RGB888)
    img.save(os.path.join(HERE, name), "JPG", 90)


def main():
    h, dx, dy = ripple()
    k = 6.0                                  # how steep the ripples read
    nx, ny, nz = -dx * k, dy * k, np.ones_like(h)
    length = np.sqrt(nx * nx + ny * ny + nz * nz)
    normal = np.stack([nx / length, ny / length, nz / length], axis=-1) * 127.5 + 127.5
    save(normal, "normal.jpg")
    crest = (h - h.min()) / (h.max() - h.min())
    light = 205 + 50 * crest ** 3            # faint bright caustic lines on near white (the look gives the blue)
    save(np.stack([light, light, light], axis=-1), "color.jpg")


if __name__ == "__main__":
    main()
