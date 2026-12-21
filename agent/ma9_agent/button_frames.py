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


def play_pulse(frame, point):
    """The Start highlight also has a pale yellow phase. Only request a new pair."""
    if bright_sweep(frame, point):
        return True
    if not point:
        return False
    x, y = map(int, point)
    patch = frame[y-15:y+15, x-54:x+54]
    if patch.shape != (30, 108, 3):
        return False
    b, g, r = patch.transpose(2, 0, 1)
    return ((b >= 150) & (b < 225) & (g >= 224) & (r >= 220)
            & (g > b.astype("int16") + 16)).mean() >= .65
