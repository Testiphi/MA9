"""Evidence for the observed Duel S-section divider, never a selected-tab hint.

Only the native 1280x720, two-row divider layout demonstrated by IM/LJ is used.
Missing/contradictory evidence returns no class and leaves the old identity gate.
"""
import cv2
import numpy as np


def section_evidence(frame, words, card_boxes):
    if getattr(frame, 'shape', None) != (720, 1280, 3):
        return None
    # A central square with a dotted vertical divider is distinct from top tabs.
    labels = [w for w in words if str(w['text']).strip().upper() in 'RSABCD'
              and len(str(w['text']).strip()) == 1 and 330 <= w['box'][1] <= 395
              and 35 <= w['box'][2] <= 85 and 35 <= w['box'][3] <= 85]
    if len(labels) != 1:
        return None
    word = labels[0]
    if word['text'].strip().upper() != 'S' or word['confidence'] < .9:
        return None
    white = ((frame.min(axis=2) >= 200) &
             (frame.max(axis=2).astype(int)-frame.min(axis=2) < 30)).astype('uint8')*255
    contours, _ = cv2.findContours(white[330:430], cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    x,y,w,h = word['box']; cx,cy=x+w/2,y+h/2
    boxes = [(xx,yy+330,ww,hh) for c in contours for xx,yy,ww,hh in [cv2.boundingRect(c)]
             if 45 <= ww <= 65 and 45 <= hh <= 65
             and abs(xx+ww/2-cx) <= 8 and abs(yy+330+hh/2-cy) <= 12]
    if len(boxes) != 1:
        return None
    bx,by,bw,bh = boxes[0]; divider=round(bx+bw/2)
    if divider < 20 or divider > 1150:
        return None
    runs=[]
    for top,bottom in [(170,335),(430,600)]:
        band=(frame[top:bottom,divider-3:divider+4].min(axis=2)>100).any(axis=1)
        starts=np.flatnonzero(band & ~np.r_[False,band[:-1]])
        ends=np.flatnonzero(band & ~np.r_[band[1:],False])
        lengths=ends-starts+1
        if not 5 <= len(starts) <= 16 or np.any(lengths>6):
            return None
        runs.append([[int(a+top),int(b+top)] for a,b in zip(starts,ends)])
    # First full column must be immediately to the right, not a previous class tail.
    first=[b for b in card_boxes if 40 <= b[0]-divider <= 90]
    if not all(any(b[1]==top for b in first) for top in (168,395)):
        return None
    first_x=min(b[0] for b in first)
    bound=[]
    for box in card_boxes:
        left,top,width,height=box
        offset=left-first_x
        if top in (168,395) and (abs(offset)<=8 or 420<=offset<=450) and left>=bx+bw and left+width<=1295:
            bound.append(list(box))
    return dict(value='S', source='same_frame_section_divider', marker_box=list(boxes[0]),
                ocr_word=word, divider_x=divider, stripe_runs=runs, card_boxes=bound)


def resolve_section_prefix(vehicle, group, catalog, section, box):
    if section is None or list(box) not in section['card_boxes']:
        return None
    from .vehicle_screen import _key
    from .global_garage_screen import resolve_identity
    # Only an exact complete short title gets this new independent class evidence.
    from .duel_vehicle_screen import _name_lines, _line_words
    lines=_name_lines(group)
    if len(lines)!=2 or any(w['confidence']<.85 for w in group):
        return None
    text=' '.join(' '.join(w['text'] for w in line['items']) for line in lines)
    if _key(text)!=_key(vehicle['title']):
        return None
    resolved=resolve_identity(text,section['value'],catalog)
    if resolved.get('status')!='unique' or resolved['candidate']['id']!=vehicle['id']:
        return None
    return dict(value=section['value'],marker_box=section['marker_box'],divider_x=section['divider_x'],
                source=section['source'],family_ids=resolved['candidates'],basis='exact_name_and_independent_section')
