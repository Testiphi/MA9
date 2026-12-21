"""Synthetic popup controls with real, symmetric strokes and retained centre coordinates."""
import numpy as np


def paint_close(frame, x, y, *, size=36, glyph=True):
    half = size // 2
    patch = frame[y-half:y+half, x-half:x+half]
    patch[:] = (90, 40, 230)
    if glyph:
        iy, ix = np.indices((size, size))
        margin = size // 4
        inside = (ix >= margin) & (iy >= margin) & (ix < size-margin) & (iy < size-margin)
        patch[inside & (np.minimum(abs(ix-iy), abs(ix+iy-size+1)) <= max(1, size//18))] = 245
