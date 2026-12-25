"""Shared observation policy for pulsing controls. Fragments never authorize input."""
from .screen_evidence import Evidence, compact, only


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


def observed_label(frame, words, value, labels, roi):
    """Only for deciding whether to wait. A sweep can obscure a glyph, never prove it."""
    state = label_state(value, labels)
    text = compact(value).upper()
    if state != "conflict" or not text.isalpha() or frame is None:
        return state
    from .currency_guard import is_forbidden_purchase_visual
    from .screen_risk import CRITICAL, PRICE_OR_CONFIRMATION, risk_words, spend_text
    x, y, width, height = roi
    point = x+width//2, y+height//2
    if not bright_sweep(frame, point):
        return state
    word = only(Evidence.for_frame(words, frame).region((x, y, x+width, y+height), 0))
    if (not word or word.text.upper() != text or not .55 <= word.score < .85
            or abs(word.x-point[0]) > 18 or abs(word.y-point[1]) > 12
            or not 14 <= word.height <= 50 or not 9 <= word.width/len(text) <= 42
            or risk_words(words) or is_forbidden_purchase_visual(frame)):
        return state
    raw = spend_text(words, frame=frame)
    if PRICE_OR_CONFIRMATION.search(raw) or CRITICAL.search(raw):
        return state
    # Use the original OCR box, including the unknown glyph. Only the white
    # band may account for a mismatch, and the unaffected portion must match.
    left, top = round(word.x-word.width/2), round(word.y-word.height/2)
    white = frame[top:top+round(word.height), left:left+round(word.width)].min(axis=2) >= 225
    pitch = word.width/len(text)
    hidden = [i for i in range(len(text)) if white[:,round(i*pitch):round((i+1)*pitch)].mean() >= .25]
    if len(hidden) == 1 and len(text) > 1:
        i = hidden[0]
        if any(len(t) == len(text) and t[:i]+t[i+1:] == text[:i]+text[i+1:] for t in labels):
            return "fragment"
    return state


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
