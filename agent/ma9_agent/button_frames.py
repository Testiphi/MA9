"""Shared observation policy for pulsing controls. Fragments never authorize input."""
from .screen_evidence import compact


def label_state(value, labels):
    text = compact(value).upper()
    allowed = tuple(compact(label).upper() for label in labels)
    if not text:
        return "missing"
    if text in allowed:
        return "complete"
    if text.isalpha() and any(text in label for label in allowed):
        return "fragment"
    return "conflict"


def retry_delay(index):
    # Vary the interval to avoid repeatedly sampling the same phase of a highlight.
    return (.18, .31, .23, .39)[index % 4]


def bright_sweep(frame, point):
    """A white sweep can only postpone a decision. Disabled grey remains terminal."""
    if not point:
        return False
    x, y = map(int, point)
    patch = frame[y-15:y+15, x-54:x+54]
    return patch.shape == (30,108,3) and (patch.min(axis=2) >= 225).mean() > .16
