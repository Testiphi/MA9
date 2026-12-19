"""Stateless screenshot-to-five-map parser; no game-action or OCR dependency.

Input is the current image size, actual OCR rows and an explicit server catalog.
No button, vehicle, previous frame, filename or expected lineup participates.
The three supported UI families have calibrated proportional text geometry;
unknown framing/layouts abstain. Every result has exactly five explicit slots.
"""
from difflib import SequenceMatcher
from math import atan2, cos, degrees, isfinite, sin
import re
from statistics import median
import unicodedata

SCHEMA_VERSION = 1
TITLE_MIN = .90
TEXT_MIN = .70
NAME_MIN = .72
CLOCK_MIN = .75
TIME_MIN_SECONDS = 5.0
TIME_MAX_SECONDS = 180.0
ASPECT_MIN = 1.30
ASPECT_MAX = 2.35
FALLBACK_ANCHOR_MIN = .85
FALLBACK_AREA_MIN = .42
FALLBACK_MAX_TILT_DEG = 4.5
FALLBACK_TILT_DIFF_MAX_DEG = 3.0
FALLBACK_RESIDUAL_MAX = .035
FALLBACK_SLOT_CONF_MIN = .78
FALLBACK_PARTIAL_SLOT_CONF_MIN = .73
PASS2_SLOT_CONF_MIN = .72
PORTRAIT_AREA_MIN = .25
PORTRAIT_GW_MIN = 480
PAIR_SUM_MIN = 1.65
AMBIGUITY_MARGIN = .30
CLOCK_RE = re.compile(r'^(\d{1,2})[:;]([0-5]\d)[.,·•・](\d{3})$')
RATING_TOKEN_RE = re.compile(r'^[1-6][.,]?\d{3}[dcbasr]?$')
OPPONENT_RATING_RE = re.compile(r'^([1-6][.,]?\d{3})([DCBASR])?$')
TITLES = {'资格赛': 'qualifier', '挑战': 'challenge',
          '资格赛结果': 'result_cards', '资格赛失利': 'result_cards', '防御': 'defense_cards'}
DIALOGS = {'重新开始', '挑战胜利', '挑战结果', '比赛结果', '对手信息'}
UI_LABELS = {'为该赛道', '选择车辆', '更换车辆', '为该赛道选择车辆'}
ROW_RESULT_TITLES = {'防御结果': 'defense_rows', '挑战获胜': 'attack_rows',
                     '挑战失利': 'attack_rows', '挑战胜利': 'attack_rows', '挑战失败': 'attack_rows'}


def _norm(text):
    return ''.join(unicodedata.normalize('NFKC', text).split()).casefold().replace('櫻', '樱')


def _score(a, b):
    return SequenceMatcher(None, _norm(a), _norm(b), autojunk=False).ratio()


def _number(n):
    return not isinstance(n, bool) and isinstance(n, (int, float)) and isfinite(n)


def _empty(slot):
    return {'slot': slot, 'state': 'unresolved', 'big': None, 'small': None,
            'observed': [], 'boxes': [], 'name_similarity': None, 'reason': 'missing_map'}


def _result(server, version, *, layout=None, reason='unrecognized_layout'):
    return {'schema_version': SCHEMA_VERSION, 'server': server, 'catalog_version': version,
            'layout': layout, 'status': 'rejected', 'reason': reason,
            'slots': [_empty(i) for i in range(1, 6)],
            'needs_user_confirmation': True, 'diagnostics': {}}


def _catalog(catalog):
    tracks = catalog.get('tracks') if isinstance(catalog, dict) else catalog
    if not isinstance(tracks, (list, tuple)) or not 1 <= len(tracks) <= 2048:
        raise ValueError('invalid_catalog')
    pairs = []
    for item in tracks:
        if not isinstance(item, dict):
            raise ValueError('invalid_catalog')
        big, small = item.get('big', item.get('大地图')), item.get('small', item.get('小地图'))
        if not all(isinstance(s, str) and s.strip() for s in (big, small)):
            raise ValueError('invalid_catalog')
        pairs.append((big, small))
    if len({(_norm(b), _norm(s)) for b, s in pairs}) != len(pairs):
        raise ValueError('duplicate_catalog_pair')
    return pairs


def _rows(ocr, width, height):
    if not isinstance(ocr, (list, tuple)) or len(ocr) > 2000:
        raise ValueError('invalid_ocr')
    result, seen = [], set()
    for item in ocr:
        if not isinstance(item, dict):
            raise ValueError('invalid_ocr')
        text, confidence, box = item.get('text'), item.get('confidence'), item.get('box')
        if not isinstance(text, str) or len(text)>256 or not _number(confidence) or not 0 <= confidence <= 1:
            raise ValueError('invalid_ocr')
        if not isinstance(box, (list, tuple)) or len(box) != 4 or not all(_number(x) for x in box):
            raise ValueError('invalid_ocr')
        x, y, w, h = box
        if w <= 0 or h <= 0 or not 0 <= x+w/2 <= width or not 0 <= y+h/2 <= height:
            raise ValueError('invalid_ocr')
        key = (_norm(text), tuple(box))
        if not text.strip() or key in seen:
            continue
        seen.add(key)
        result.append({'id': len(result), 'text': text, 'confidence': confidence,
                       'box': list(box), 'cx': x+w/2, 'cy': y+h/2, 'h': h})
    return result


def _rank(big, small, pairs):
    candidates = []
    for b, s in pairs:
        x, y = _score(big, b), _score(small, s)
        if min(x, y) >= NAME_MIN and x+y >= PAIR_SUM_MIN:
            candidates.append({'big': b, 'small': s, 'similarity': min(x, y), 'rank': min(x,y)*2+x+y})
    candidates.sort(key=lambda r: (-r['rank'], r['big'], r['small']))
    if not candidates:
        return None, []
    if len(candidates) > 1 and candidates[0]['similarity']-candidates[1]['similarity'] < AMBIGUITY_MARGIN:
        return None, candidates
    return candidates[0], candidates


def _roles(row, pairs):
    return (any(_score(row['text'], b) >= NAME_MIN for b, _ in pairs),
            any(_score(row['text'], s) >= NAME_MIN for _, s in pairs))


def _cells(width, expanded=None):
    left, right, pitch = .045*width, .975*width, .089*width
    if expanded is None:
        return [(left+(right-left)*i/5, left+(right-left)*(i+1)/5) for i in range(5)]
    wide = right-left-4*pitch
    edges = [left]
    for i in range(1, 6):
        edges.append(edges[-1]+(wide if i == expanded else pitch))
    return list(zip(edges[:-1], edges[1:]))


def _slot_for(cx, cells, width):
    # Do not decide a boundary hit by list order.
    hits = [i+1 for i,(l,r) in enumerate(cells) if l+.005*width < cx < r-.005*width]
    return hits[0] if len(hits) == 1 else None


def _expanded_index(cx, width, centered_header=False):
    offset = (.975-.045-4*.089)/2 if centered_header else .156
    expected = [(.045+offset+(i-1)*.089)*width for i in range(1,6)]
    hits = [i+1 for i,x in enumerate(expected) if abs(cx-x) <= .033*width]
    return hits[0] if len(hits) == 1 else None


def _matched(slot, match, rows, cell):
    return {'slot': slot, 'state': 'matched', 'big': match['big'], 'small': match['small'],
            'observed': [r['text'] for r in rows], 'boxes': [r['box'] for r in rows],
            'ocr_confidence': [r['confidence'] for r in rows],
            'name_similarity': round(match['similarity'], 4), 'reason': 'matched',
            'cell': [round(x,2) for x in cell]}


def _inline(text, pairs):
    # Both names must be read from this row. Never complete a missing name.
    text = _norm(text)
    options = {}
    for split in range(1,len(text)):
        winner, candidates = _rank(text[:split],text[split:],pairs)
        for c in candidates:
            key=(c['big'],c['small'])
            if key not in options or c['rank'] > options[key]['rank']:
                options[key]=c
    ranked=sorted(options.values(),key=lambda c:(-c['rank'],c['big'],c['small']))
    if not ranked:
        return None
    if len(ranked)>1 and ranked[0]['similarity']-ranked[1]['similarity']<AMBIGUITY_MARGIN:
        return None
    return ranked[0]


def _horizontal_map_header(rows, pairs, width, height):
    band=[r for r in rows if TEXT_MIN <= r['confidence'] and .22*height <= r['cy'] <= .31*height]
    candidates=[]
    for row in band:
        match=_inline(row['text'],pairs)
        if match:
            candidates.append((row['cx'],match,[row]))
    # Some OCR detectors split the horizontal big/small header into two boxes.
    for a in band:
        for b in band:
            if a['cx'] >= b['cx'] or abs(a['cy']-b['cy']) > .018*height:
                continue
            gap=b['box'][0]-(a['box'][0]+a['box'][2])
            if not -.005*width <= gap <= .035*width:
                continue
            match,_=_rank(a['text'],b['text'],pairs)
            if match:
                left=min(a['box'][0],b['box'][0]);right=max(a['box'][0]+a['box'][2],b['box'][0]+b['box'][2])
                candidates.append(((left+right)/2,match,[a,b]))
    located=[]
    for cx,match,parts in candidates:
        index=_expanded_index(cx,width,centered_header=True)
        if index:
            located.append((index,match,parts))
    if len(located)!=1:
        return None
    return located[0]


def _is_dnf_placeholder(norm):
    return norm == 'dnf' or '未完成' in norm or '--:--' in norm


def _pick_clock(candidates):
    values = set()
    for row in candidates:
        norm = _norm(row['text'])
        if _is_dnf_placeholder(norm):
            return None
        match = CLOCK_RE.fullmatch(norm)
        if not match:
            continue
        if row['confidence'] < CLOCK_MIN:
            return None
        minute, second, ms = map(int, match.groups())
        seconds = round(minute * 60 + second + ms / 1000.0, 3)
        if not TIME_MIN_SECONDS <= seconds <= TIME_MAX_SECONDS:
            return None
        values.add(seconds)
    return next(iter(values)) if len(values) == 1 else None


def _outcome_label(text):
    norm = _norm(text)
    if not norm or len(norm) > 6:
        return None
    has_win = '获胜' in norm
    has_loss = '失败' in norm
    if has_win and not has_loss:
        return 'win'
    if has_loss and not has_win:
        return 'loss'
    return None


def _attach_challenge_extras(out, rows, cells, expanded, width, height, header_ids=()):
    for i in range(1, 6):
        l, r = cells[i - 1]
        slot = out['slots'][i - 1]
        if i == expanded:
            clock_rows = [
                row for row in rows
                if l + .005 * width < row['cx'] < l + .56 * (r - l)
                and .32 * height <= row['cy'] <= .49 * height
            ]
            outcomes = {
                label for row in rows
                if row['confidence'] >= TEXT_MIN
                and row['id'] not in header_ids
                and l + .005 * width < row['cx'] < l + .085 * width
                and .21 * height <= row['cy'] <= .30 * height
                for label in (_outcome_label(row['text']),) if label
            }
            if len(outcomes) == 1:
                slot['match_outcome'] = next(iter(outcomes))
        else:
            clock_rows = [
                row for row in rows
                if _slot_for(row['cx'], cells, width) == i
                and .44 * height <= row['cy'] <= .60 * height
            ]
            outcomes = {
                label for row in rows
                if row['confidence'] >= TEXT_MIN
                and _slot_for(row['cx'], cells, width) == i
                and .21 * height <= row['cy'] <= .30 * height
                for label in (_outcome_label(row['text']),) if label
            }
            if len(outcomes) == 1:
                slot['match_outcome'] = next(iter(outcomes))
        opponent_time = _pick_clock(clock_rows)
        if opponent_time is not None:
            slot['opponent_time'] = opponent_time


def _attach_row_opponent_times(out, rows, cells, width, height):
    for i in range(1, 6):
        clock_rows = [
            row for row in rows
            if .26 * width < row['cx'] < .42 * width
            and _slot_for(row['cy'], cells, height) == i
        ]
        opponent_time = _pick_clock(clock_rows)
        if opponent_time is not None:
            out['slots'][i - 1]['opponent_time'] = opponent_time


def _finish(out, boundary=()):
    matches=[(s['big'],s['small']) for s in out['slots'] if s['state']=='matched']
    duplicates={p for p in matches if matches.count(p)>1}
    for slot in out['slots']:
        if (slot['big'],slot['small']) in duplicates:
            slot.update(state='ambiguous',big=None,small=None,reason='duplicate_map_in_lineup')
    if boundary:out['diagnostics']['boundary_rows']=list(boundary)
    complete=all(s['state']=='matched' for s in out['slots']) and not boundary
    out.update(status='complete' if complete else 'partial',reason='five_maps_observed' if complete else 'incomplete_or_ambiguous')
    return out


def _pair_slot(index,parts,pairs,width,height,cell):
    parts=sorted(parts,key=lambda r:(r['cy'],r['cx']))
    slot=_empty(index);slot.update(observed=[r['text'] for r in parts],boxes=[r['box'] for r in parts])
    if len(parts)>2:
        slot.update(state='ambiguous',reason='cell_text_conflict');return slot
    if len(parts)!=2:return slot
    a,b=parts
    if not .003*height <= b['cy']-a['cy'] <= .07*height or abs(a['cx']-b['cx'])>.035*width:
        slot['reason']='map_line_geometry_conflict';return slot
    match,alternatives=_rank(a['text'],b['text'],pairs)
    if match is None:
        slot.update(state='ambiguous' if alternatives else 'unresolved',
                    reason='catalog_match_ambiguous' if alternatives else 'unknown_map_pair')
        return slot
    return _matched(index,match,parts,cell)


def _special_layout(rows,width,height):
    candidates=[]
    for row in rows:
        if row['confidence']<TITLE_MIN:continue
        title=_norm(row['text'])
        if title=='对手信息' and .30*width<row['cx']<.70*width and .065*height<row['cy']<.31*height:
            candidates.append(('opponent_preview',row))
        elif title=='挑战详情' and .30*width<row['cx']<.70*width and .025*height<row['cy']<.26*height:
            candidates.append(('challenge_detail_rows',row))
        elif title in ROW_RESULT_TITLES and .15*height<row['cy']<.34*height:
            if (title=='防御结果' and row['cx']<.30*width) or (title!='防御结果' and .35*width<row['cx']<.65*width):
                candidates.append((ROW_RESULT_TITLES[title],row))
    return candidates


def _car_key(text):
    s = unicodedata.normalize('NFKD', str(text or ''))
    s = ''.join(ch for ch in s if not unicodedata.combining(ch))
    return re.sub(r'[^a-z0-9]+', '', s.casefold())


def _ocr_fold(text):
    return text.replace('0', 'o')


def _match_opponent_car(lines, catalog, *, grade=None, rank=None):
    if not lines or not catalog:
        return None
    full_obs = _car_key(' '.join(lines))
    if len(full_obs) < 3:
        return None
    entries = []
    for c in catalog:
        if not isinstance(c, dict):
            continue
        title = c.get('title')
        if isinstance(title, str) and title.strip():
            entries.append((_car_key(title), c))
    if not entries:
        return None

    def compatible_grade(c):
        return not grade or not c.get('class') or str(c['class']).upper() == grade

    def compatible_rank(c):
        sc = c.get('score')
        if rank is None or not _number(sc) or sc <= 0:
            return True
        return rank <= sc + 5

    def pick(cands, sim=1.0):
        uniq = list({c['title']: c for c in cands}.values())
        g_ok = [c for c in uniq if compatible_grade(c)]
        if g_ok:
            uniq = g_ok
        r_ok = [c for c in uniq if compatible_rank(c)]
        if r_ok:
            uniq = r_ok
        if len(uniq) == 1:
            c = uniq[0]
            nick = c.get('nickname')
            return {
                'title': c['title'],
                'value': nick or c['title'],
                'in_pool': bool(nick and c.get('zones')),
                'max_score': c.get('score') if _number(c.get('score')) else None,
                'car_class': str(c['class']).upper() if c.get('class') else None,
                'similarity': round(sim, 3),
                'state': 'matched',
            }
        return None

    exact = [c for tk, c in entries if _ocr_fold(tk) == _ocr_fold(full_obs)]
    if exact:
        res = pick(exact, 1.0)
        if res:
            return res

    pref = [c for tk, c in entries if _ocr_fold(tk).startswith(_ocr_fold(full_obs))]
    if pref:
        res = pick(pref, 0.98)
        if res:
            return res

    brand = _car_key(lines[0]) if len(lines) >= 2 else ''
    model = _car_key(' '.join(lines[1:])) if len(lines) >= 2 else full_obs

    def brand_prefix_len(tk, br):
        if not br or len(br) < 3:
            return 0
        if tk.startswith(br):
            return len(br)
        for drop in (1, 2):
            sub = br[:len(br) - drop]
            if len(sub) >= 10 and tk.startswith(sub):
                return len(sub)
        return 0

    if brand and model:
        brand_entries = []
        for tk, c in entries:
            blen = brand_prefix_len(tk, brand)
            if blen:
                brand_entries.append((tk, blen, c))
        if brand_entries:
            hits = []
            m_fold = _ocr_fold(model)
            for tk, blen, c in brand_entries:
                tail = _ocr_fold(tk[blen:])
                if tail == m_fold or tail.endswith(m_fold) or tail.startswith(m_fold):
                    hits.append((1.0 if tail == m_fold else 0.96, c))
            if hits:
                best_s = max(s for s, _ in hits)
                res = pick([c for s, c in hits if s == best_s], best_s)
                if res:
                    return res

            frag_hits = []
            for tk, blen, c in brand_entries:
                tail = _ocr_fold(tk[blen:])
                if not tail:
                    continue
                matched_frag = False
                for dl in (0, 1):
                    for dr in (0, 1):
                        sub = m_fold[dl: len(m_fold) - dr if dr else len(m_fold)]
                        if len(sub) < 7:
                            continue
                        if sub in tail:
                            matched_frag = True
                            break
                        if len(sub) >= 10 and len(sub) <= len(tail):
                            for pos in range(len(tail) - len(sub) + 1):
                                if sum(a != b for a, b in zip(sub, tail[pos:pos + len(sub)])) <= 1:
                                    matched_frag = True
                                    break
                        if matched_frag:
                            break
                    if matched_frag:
                        break
                if matched_frag:
                    frag_hits.append(c)
            if frag_hits:
                res = pick(frag_hits, 0.93)
                if res:
                    return res

    ranked = sorted(
        ((SequenceMatcher(None, _ocr_fold(full_obs), _ocr_fold(tk), autojunk=False).ratio(), c)
         for tk, c in entries if compatible_grade(c)),
        key=lambda x: -x[0],
    )
    if ranked and ranked[0][0] >= 0.86:
        top = ranked[0][0]
        near = [c for sim, c in ranked if top - sim < 0.05]
        return pick(near, top)
    return None


def _attach_opponent_preview_cars(out, rows, cells, width, height, cars=None):
    pad = .015 * width
    for index, (cl, cr) in enumerate(cells):
        band = [r for r in rows if cl - pad <= r['cx'] <= cr + pad and .49 * height <= r['cy'] <= .76 * height]
        rank_val, rank_cy, grade = None, None, None
        ratings = []
        for r in band:
            # Align with the five score plaques in card_profile. A model
            # suffix such as Ford's 1400 belongs to the title line above.
            if r['confidence'] < .78 or abs(r['cy'] * 720 / height - 464) > 15:
                continue
            token = re.sub(r'\s+', '', unicodedata.normalize('NFKC', r['text'])).upper()
            match = OPPONENT_RATING_RE.fullmatch(token)
            if match:
                value = int(re.sub(r'[.,]', '', match.group(1)))
                if 1000 <= value <= 6500:
                    ratings.append((value, r['cy'], match.group(2)))
        if len(ratings) == 1:
            rank_val, rank_cy, grade = ratings[0]
        if rank_cy is not None and grade is None:
            for r in band:
                token = re.sub(r'\s+', '', unicodedata.normalize('NFKC', r['text'])).upper().strip('[]【】')
                if token in ('D', 'C', 'B', 'A', 'S', 'R') and r['confidence'] >= .50 and abs(r['cy'] - rank_cy) <= .025 * height:
                    grade = token
        upper_limit = (rank_cy - .018 * height) if rank_cy is not None else .66 * height
        name_rows = [r for r in band if r['confidence'] >= .65 and r['cy'] < upper_limit and _car_key(r['text'])]
        name_rows.sort(key=lambda r: (r['box'][1], r['box'][0]))
        lines = []
        for r in name_rows:
            if not lines or abs(r['cy'] - lines[-1][0]) > .015 * height:
                lines.append([r['cy'], [r]])
            else:
                lines[-1][1].append(r)
        text_lines = [' '.join(x['text'] for x in sorted(grp, key=lambda x: x['box'][0])) for _, grp in lines]
        slot = out['slots'][index]
        if rank_val is not None:
            slot['opponent_rank'] = rank_val
        if text_lines:
            slot['opponent_car_raw'] = ' '.join(text_lines)
        matched = _match_opponent_car(text_lines, cars, grade=grade, rank=rank_val) if cars and text_lines else None
        if matched:
            slot['opponent_car'] = matched['value']
            slot['opponent_car_title'] = matched['title']
            slot['opponent_car_in_pool'] = matched['in_pool']
            if matched['max_score'] is not None:
                slot['opponent_car_max_score'] = matched['max_score']
            if grade is None and matched['car_class']:
                grade = matched['car_class']
        if grade is not None:
            slot['opponent_class'] = grade


def _fixed_layout(out,layout,title,rows,pairs,width,height,cars=None):
    out['layout']=layout;out['diagnostics']['page_title']=_norm(title['text'])
    assigned={i:[] for i in range(1,6)};boundary=[]
    if layout=='opponent_preview':
        left,right=.073*width,.928*width
        cells=[(left+(right-left)*i/5,left+(right-left)*(i+1)/5) for i in range(5)]
        out['diagnostics'].update(orientation='horizontal',cells=[[round(x,2) for x in c] for c in cells])
        selected=[r for r in rows if r['confidence']>=TEXT_MIN and .375*height<r['cy']<.49*height and left<r['cx']<right]
    else:
        column=(.42*width,.60*width)
        aspect=width/height
        if layout=='challenge_detail_rows':
            pitch=.0418*aspect;base=.499-.0803*aspect
        else:
            pitch=.0482*aspect;base=.4465-.0662*aspect
        cells=[((base+pitch*i)*height,(base+pitch*(i+1))*height) for i in range(5)]
        out['diagnostics'].update(orientation='vertical',rows=[[round(x,2) for x in c] for c in cells],name_column=list(column))
        selected=[r for r in rows if r['confidence']>=TEXT_MIN and column[0]<r['cx']<column[1] and cells[0][0]<r['cy']<cells[-1][1]]
        extra_limit=min(.95*height,cells[-1][1]+1.3*pitch*height)
        extra=[r['box'] for r in rows if r['confidence']>=TEXT_MIN and column[0]<r['cx']<column[1]
               and cells[-1][1]<=r['cy']<extra_limit and any(_roles(r,pairs))]
        boundary.extend(extra)
    for row in selected:
        if _norm(row['text']) in UI_LABELS or not any(c.isalpha() for c in row['text']):continue
        index=_slot_for(row['cx'] if layout=='opponent_preview' else row['cy'],cells,width if layout=='opponent_preview' else height)
        if index is None:boundary.append(row['box'])
        else:assigned[index].append(row)
    for index in range(1,6):
        cell=cells[index-1] if layout=='opponent_preview' else column
        out['slots'][index-1]=_pair_slot(index,assigned[index],pairs,width,height,cell)
        if layout!='opponent_preview':out['slots'][index-1]['row']=[round(x,2) for x in cells[index-1]]
    if layout=='opponent_preview':
        _attach_opponent_preview_cars(out,rows,cells,width,height,cars=cars)
    elif layout in ('attack_rows','challenge_detail_rows'):
        _attach_row_opponent_times(out,rows,cells,width,height)
    return _finish(out,boundary)


def _parse_core(rows, pairs, width, height, server, catalog_version, cars=None):
    out=_result(server,catalog_version)
    special=_special_layout(rows,width,height)
    if len(special)>1:
        out['reason']='page_title_conflict';return out
    selected_layout=special[0][0] if special else None
    selected_title=special[0][1]['id'] if special else None
    for row in rows:
        norm=_norm(row['text'])
        if (selected_layout in ('challenge_detail_rows','attack_rows') and norm=='对手信息'
                and row['cx']<.45*width and row['cy']>.65*height):
            continue
        if (norm in DIALOGS and row['confidence']>=TITLE_MIN
                and row['id']!=selected_title and .15*width<row['cx']<.85*width and .18*height<row['cy']<.85*height):
            out['reason']='modal_overlay';return out
    if special:return _fixed_layout(out,special[0][0],special[0][1],rows,pairs,width,height,cars=cars)
    titles=[r for r in rows if r['confidence']>=TITLE_MIN and _norm(r['text']) in TITLES
            and r['cx']<.23*width and .065*height <= r['cy'] <= .24*height]
    names={_norm(r['text']) for r in titles}
    if len(names)!=1:
        out['reason']='page_title_conflict' if names else 'page_title_missing';return out
    title=next(iter(names));layout=TITLES[title];out['layout']=layout
    out['diagnostics']['page_title']=title
    named=[r for r in rows if r['confidence']>=TEXT_MIN and .26*height <= r['cy'] <= .39*height]
    expanded=None;header=None
    if layout=='qualifier':
        bigs=[r for r in named if _roles(r,pairs)[0]]
        if len(bigs)<3:
            out['reason']='expanded_anchor_missing';return out
        anchor=max(bigs,key=lambda r:r['h']);others=[r['h'] for r in bigs if r['id']!=anchor['id']]
        comparable=[r for r in bigs if r['h']>=anchor['h']*.78]
        if anchor['h']<.026*height or anchor['h']<median(others)*1.35 or len(comparable)!=1:
            out['reason']='expanded_anchor_ambiguous';return out
        expanded=_expanded_index(anchor['cx'],width)
        if expanded is None:
            out['reason']='expanded_anchor_off_grid';return out
        out['diagnostics']['anchor']={'kind':'large_map_heading','box':anchor['box'],'slot':expanded}
    elif layout in ('challenge','defense_cards'):
        header=_horizontal_map_header(rows,pairs,width,height)
        if header:
            expanded=header[0]
            header_ids={r['id'] for r in header[2]}
            named=[r for r in rows if r['confidence']>=TEXT_MIN and .28*height <= r['cy'] <= .40*height
                   and r['id'] not in header_ids]
            out['diagnostics']['anchor']={'kind':'horizontal_map_header','boxes':[r['box'] for r in header[2]],'slot':expanded}
        elif layout=='challenge':
            out['reason']='challenge_header_missing_or_ambiguous';return out
    if expanded is None:
        named=[r for r in rows if r['confidence']>=TEXT_MIN and .23*height <= r['cy'] <= .39*height]
    cells=_cells(width,expanded)
    out['diagnostics']['cells']=[[round(l,2),round(r,2)] for l,r in cells]
    out['diagnostics']['expanded_slot']=expanded
    relevant=[]
    for row in named:
        if layout=='challenge' and row['cy']<.30*height and _outcome_label(row['text']):
            continue
        if any(_roles(row,pairs)):
            relevant.append(row);continue
        if _norm(row['text']) in UI_LABELS or not any(c.isalpha() for c in row['text']):
            continue
        slot=_slot_for(row['cx'],cells,width)
        # Unknown text in a name column is evidence too: do not silently
        # discard a new/garbled third name just because it is outside catalog.
        # The qualifier expanded map name occupies the left title lane; car
        # branding and selection prompts elsewhere in that wide cell do not.
        if slot and (header is None or slot!=expanded):
            if layout=='qualifier' and slot==expanded and abs(row['cx']-anchor['cx'])>.06*width:
                continue
            relevant.append(row)
    assigned={i:[] for i in range(1,6)};boundary=[]
    for row in relevant:
        slot=_slot_for(row['cx'],cells,width)
        if slot is None:boundary.append(row['box'])
        else:assigned[slot].append(row)
    for i in range(1,6):
        parts=sorted(assigned[i],key=lambda r:(r['cy'],r['cx']))
        slot=out['slots'][i-1]
        if header and i==expanded:
            if parts:
                slot.update(state='ambiguous',reason='expanded_cell_text_conflict',observed=[r['text'] for r in parts])
            else:out['slots'][i-1]=_matched(i,header[1],header[2],cells[i-1])
            continue
        slot.update(observed=[r['text'] for r in parts],boxes=[r['box'] for r in parts])
        if len(parts)>2:
            slot.update(state='ambiguous',reason='cell_text_conflict');continue
        if len(parts)!=2:
            continue
        a,b=parts
        if b['cy']-a['cy']<.003*height or b['cy']-a['cy']>.07*height or abs(a['cx']-b['cx'])>.035*width:
            slot['reason']='map_line_geometry_conflict';continue
        match,alternatives=_rank(a['text'],b['text'],pairs)
        if match is None:
            slot.update(state='ambiguous' if alternatives else 'unresolved',
                        reason='catalog_match_ambiguous' if alternatives else 'unknown_map_pair')
            continue
        out['slots'][i-1]=_matched(i,match,parts,cells[i-1])
    if layout=='challenge' and expanded is not None:
        _attach_challenge_extras(out,rows,cells,expanded,width,height,
                                 header_ids={r['id'] for r in header[2]} if header else ())
    return _finish(out,boundary)


def _unique_anchor(rows, texts):
    hits=[r for r in rows if r['confidence']>=FALLBACK_ANCHOR_MIN and _norm(r['text']) in texts]
    return hits[0] if len(hits)==1 else None


def _rotate_pt(x, y, cx0, cy0, angle):
    c,s=cos(angle),sin(angle)
    dx,dy=x-cx0,y-cy0
    return cx0+dx*c-dy*s,cy0+dx*s+dy*c


def _fit_viewport(found, u_map, v_fn, theta, width, height):
    if abs(degrees(theta))>FALLBACK_MAX_TILT_DEG:
        return None
    cx0,cy0=width/2,height/2
    pts={k:_rotate_pt(r['cx'],r['cy'],cx0,cy0,-theta) for k,r in found.items()}
    us=[u_map[k] for k in pts];xs=[pts[k][0] for k in pts]
    u_mean=sum(us)/len(us);x_mean=sum(xs)/len(xs)
    den_u=sum((u-u_mean)**2 for u in us)
    if den_u<1e-6:
        return None
    gw=sum((u-u_mean)*(x-x_mean) for u,x in zip(us,xs))/den_u
    x0=x_mean-u_mean*gw
    ys=[pts[k][1] for k in pts]
    span_y=max(ys)-min(ys)
    if gw<600 or span_y<=0:
        return None
    gh=span_y/.72;y0=0.0
    for _ in range(6):
        if gh<=0:return None
        v_map=v_fn(gw/gh)
        vs=[v_map[k] for k in pts]
        v_mean=sum(vs)/len(vs);y_mean=sum(ys)/len(ys)
        den_v=sum((v-v_mean)**2 for v in vs)
        if den_v<1e-6:return None
        gh=sum((v-v_mean)*(y-y_mean) for v,y in zip(vs,ys))/den_v
        y0=y_mean-v_mean*gh
    if gh<300 or gw*gh>16_000_000:
        return None
    aspect=gw/gh
    if not ASPECT_MIN <= aspect <= ASPECT_MAX:
        return None
    area_ratio=(gw*gh)/(width*height)
    if area_ratio<FALLBACK_AREA_MIN:
        return None
    if x0<-.08*width or y0<-.08*height or x0+gw>1.08*width or y0+gh>1.08*height:
        return None
    v_map=v_fn(aspect)
    for k,(rx,ry) in pts.items():
        if abs((rx-x0)/gw-u_map[k])>FALLBACK_RESIDUAL_MAX or abs((ry-y0)/gh-v_map[k])>FALLBACK_RESIDUAL_MAX:
            return None
    return x0,y0,gw,gh,theta,area_ratio


def _challenge_viewport(rows, width, height):
    tl=_unique_anchor(rows,{'挑战'})
    tr=_unique_anchor(rows,{'完成'})
    tr_key='TR'
    if tr is None:
        tr=_unique_anchor(rows,{'商店'})
        tr_key='TR_SHOP'
    bl=_unique_anchor(rows,{'自动选车'})
    br=_unique_anchor(rows,{'开始'})
    found={}
    if tl is not None:found['TL']=tl
    if tr is not None:found[tr_key]=tr
    if bl is not None:found['BL']=bl
    if br is not None:found['BR']=br
    left_keys=[k for k in ('TL','BL') if k in found]
    right_keys=[k for k in ('TR','TR_SHOP','BR') if k in found]
    top_keys=[k for k in ('TL','TR','TR_SHOP') if k in found]
    bot_keys=[k for k in ('BL','BR') if k in found]
    if len(found)<3 or not (left_keys and right_keys and top_keys and bot_keys):
        return None
    if max(found[k]['cx'] for k in left_keys)>=min(found[k]['cx'] for k in right_keys):
        return None
    if max(found[k]['cy'] for k in top_keys)>=min(found[k]['cy'] for k in bot_keys):
        return None
    theta_b=atan2(br['cy']-bl['cy'],br['cx']-bl['cx']) if bl and br else None
    theta_t=atan2(tr['cy']-tl['cy'],tr['cx']-tl['cx'])+0.00538 if tl and tr and tr_key=='TR' else None
    if theta_b is not None and theta_t is not None:
        if abs(degrees(theta_b-theta_t))>FALLBACK_TILT_DIFF_MAX_DEG:
            return None
        theta=theta_b
    elif theta_b is not None:
        theta=theta_b
    elif theta_t is not None:
        theta=theta_t
    else:
        return None
    u_map={'TL':.075,'TR':.8935,'TR_SHOP':.865,'BL':.1496,'BR':.8710}
    v_fn=lambda r:{'TL':.0854*r,'TR':.0810*r,'TR_SHOP':.032*r,'BL':.934-.0115*r,'BR':.934-.0115*r}
    return _fit_viewport(found,u_map,v_fn,theta,width,height)


def _attack_rows_viewport(rows, width, height):
    title=_unique_anchor(rows,{'挑战获胜','挑战失利','挑战胜利','挑战失败'})
    bl=_unique_anchor(rows,{'对手信息'})
    br=_unique_anchor(rows,{'继续'})
    if not (title and bl and br):
        return None
    if not (bl['cx']<title['cx']<br['cx'] and title['cy']<min(bl['cy'],br['cy'])):
        return None
    theta=atan2(br['cy']-bl['cy'],br['cx']-bl['cx'])
    found={'TITLE':title,'BL':bl,'BR':br}
    u_map={'TITLE':.507,'BL':.1897,'BR':.8274}
    v_fn=lambda r:{'TITLE':.4470-.1138*r,'BL':1.0004-.0360*r,'BR':1.0004-.0360*r}
    return _fit_viewport(found,u_map,v_fn,theta,width,height)


def _challenge_detail_viewport(rows, width, height, *, allow_portrait=False):
    title=_unique_anchor(rows,{'挑战详情'})
    bl=_unique_anchor(rows,{'对手信息'})
    tot_hits=[r for r in rows if r['confidence']>=FALLBACK_ANCHOR_MIN and _norm(r['text']).startswith('总评分')]
    tot=tot_hits[0] if len(tot_hits)==1 else None
    if not (title and bl and tot):
        return None
    if not (bl['cx']<title['cx'] and bl['cx']<tot['cx'] and title['cy']<min(bl['cy'],tot['cy'])):
        return None
    theta=atan2(tot['cy']-bl['cy'],tot['cx']-bl['cx'])
    if abs(degrees(theta))>FALLBACK_MAX_TILT_DEG:
        return None
    cx0,cy0=width/2,height/2
    tx,ty=_rotate_pt(title['cx'],title['cy'],cx0,cy0,-theta)
    bx,by=_rotate_pt(bl['cx'],bl['cy'],cx0,cy0,-theta)
    mx,my=_rotate_pt(tot['cx'],tot['cy'],cx0,cy0,-theta)
    dy=((by+my)/2)-ty
    dx=tx-bx
    if dy<=0 or dx<=0:
        return None
    gw=dy/.3753
    gw_h=dx/.308
    if not .82<=gw_h/gw<=1.22:
        return None
    x0=tx-.500*gw
    if abs((mx-x0)/gw-.485)>.065:
        return None
    yc=((ty+.203*gw)+(((by+my)/2)-.1723*gw))/2
    max_gh=2.0*min(yc+.06*height,1.06*height-yc)
    if max_gh<=0:
        return None
    gh=min(gw/1.452,max_gh)
    gh=max(gw/ASPECT_MAX,min(gw/ASPECT_MIN,gh))
    y0=yc-.5*gh
    min_gw=PORTRAIT_GW_MIN if (allow_portrait and width<height) else 600
    min_area=PORTRAIT_AREA_MIN if (allow_portrait and width<height) else FALLBACK_AREA_MIN
    if gw<min_gw or gh<300 or gw*gh>16_000_000:
        return None
    aspect=gw/gh
    if not ASPECT_MIN<=aspect<=ASPECT_MAX:
        return None
    area_ratio=(gw*gh)/(width*height)
    if area_ratio<min_area:
        return None
    if x0<-.08*width or y0<-.08*height or x0+gw>1.08*width or y0+gh>1.08*height:
        return None
    return x0,y0,gw,gh,theta,area_ratio


def _opponent_preview_viewport(rows, width, height):
    title=_unique_anchor(rows,{'对手信息'})
    uid=_unique_anchor(rows,{'用户id'})
    if not (title and uid):
        return None
    if not (uid['cx']<title['cx'] and uid['cy']>title['cy']):
        return None
    raw_ratings=[
        r for r in rows
        if r['confidence']>=.80
        and r['cy']>uid['cy']+.05*height
        and RATING_TOKEN_RE.fullmatch(_norm(r['text']))
    ]
    if len(raw_ratings)<3:
        return None
    med_y=median(r['cy'] for r in raw_ratings)
    ratings=sorted([r for r in raw_ratings if abs(r['cy']-med_y)<=.06*height],key=lambda r:r['cx'])
    if len(ratings)<3 or ratings[-1]['cx']-ratings[0]['cx']<.28*width:
        return None
    xs=[r['cx'] for r in ratings];ys=[r['cy'] for r in ratings]
    xm=sum(xs)/len(xs);ym=sum(ys)/len(ys)
    den=sum((x-xm)**2 for x in xs)
    if den<1e-6:
        return None
    slope=sum((x-xm)*(y-ym) for x,y in zip(xs,ys))/den
    theta=atan2(slope,1.0)
    if abs(degrees(theta))>FALLBACK_MAX_TILT_DEG:
        return None
    if max(abs(y-(ym+slope*(x-xm))) for x,y in zip(xs,ys))>.02*height:
        return None
    cx0,cy0=width/2,height/2
    tx,ty=_rotate_pt(title['cx'],title['cy'],cx0,cy0,-theta)
    ux,uy=_rotate_pt(uid['cx'],uid['cy'],cx0,cy0,-theta)
    rat_pts=[_rotate_pt(r['cx'],r['cy'],cx0,cy0,-theta) for r in ratings]
    y_rat=median(ry for _,ry in rat_pts)
    dy=y_rat-ty
    if dy<=0:
        return None
    gw=dy/.242
    if not .075<=(tx-ux)/gw<=.165:
        return None
    x0=tx-.502*gw
    rat_us=[(rx-x0)/gw for rx,_ in rat_pts]
    if min(rat_us)<.04 or max(rat_us)>.96 or max(rat_us)-min(rat_us)>.80:
        return None
    yc=ty+.173*gw
    max_gh=2.0*min(yc+.07*height,1.07*height-yc)
    if max_gh<=0:
        return None
    gh=min(gw/1.452,max_gh)
    gh=max(gw/ASPECT_MAX,min(gw/ASPECT_MIN,gh))
    y0=yc-.5*gh
    if gw<600 or gh<300 or gw*gh>16_000_000:
        return None
    aspect=gw/gh
    if not ASPECT_MIN<=aspect<=ASPECT_MAX:
        return None
    area_ratio=(gw*gh)/(width*height)
    if area_ratio<FALLBACK_AREA_MIN:
        return None
    if x0<-.08*width or y0<-.08*height or x0+gw>1.08*width or y0+gh>1.08*height:
        return None
    return x0,y0,gw,gh,theta,area_ratio


MAP_VIEWPORT_FINDERS = (
    ('challenge', _challenge_viewport),
    ('attack_rows', _attack_rows_viewport),
    ('challenge_detail_rows', _challenge_detail_viewport),
    ('opponent_preview', _opponent_preview_viewport),
)


def detect_map_viewport(image_size, ocr):
    """Pure anchor-based screen-photo viewport detector for supported 5-map layouts."""
    if not isinstance(image_size,(list,tuple)) or len(image_size)!=2 or not all(_number(x) and x>0 for x in image_size):
        return None
    width,height=image_size
    if width*height>16_000_000:
        return None
    try:
        rows=_rows(ocr,width,height)
    except ValueError:
        return None
    for layout,finder in MAP_VIEWPORT_FINDERS:
        fitted=finder(rows,width,height)
        if fitted:
            x0,y0,gw,gh,theta,area_ratio=fitted
            return {
                'layout':layout,
                'viewport':[x0,y0,gw,gh],
                'theta':theta,
                'tilt_deg':round(degrees(theta),2),
                'area_ratio':round(area_ratio,4),
            }
    return None


def _remap_rows(rows, x0, y0, gw, gh, theta, width, height):
    cx0,cy0=width/2,height/2
    mapped=[]
    for row in rows:
        rx,ry=_rotate_pt(row['cx'],row['cy'],cx0,cy0,-theta)
        vx,vy=rx-x0,ry-y0
        if not (0<=vx<=gw and 0<=vy<=gh):
            continue
        bw,bh=row['box'][2],row['box'][3]
        mapped.append({'id':len(mapped),'text':row['text'],'confidence':row['confidence'],
                       'box':[vx-bw/2,vy-bh/2,bw,bh],'cx':vx,'cy':vy,'h':bh})
    return mapped


def _apply_photo_slot_gate(candidate, conf_min):
    """Demote low-confidence photo slots to unresolved and recompute status."""
    for slot in candidate['slots']:
        if slot['state']!='matched':
            continue
        confs=slot.get('ocr_confidence',())
        if not confs or min(confs)<conf_min:
            keep={k:slot[k] for k in ('opponent_time','match_outcome','opponent_car','opponent_car_title','opponent_car_raw','opponent_car_in_pool','opponent_car_max_score','opponent_rank','opponent_class') if k in slot}
            slot.update(state='unresolved',big=None,small=None,
                        name_similarity=None,reason='low_confidence_photo_slot')
            slot.update(keep)
    boundary=candidate.get('diagnostics',{}).get('boundary_rows',())
    complete=all(s['state']=='matched' for s in candidate['slots']) and not boundary
    candidate.update(
        status='complete' if complete else 'partial',
        reason='five_maps_observed' if complete else 'incomplete_or_ambiguous',
    )
    return candidate


def _viewport_fallback(rows, pairs, width, height, server, catalog_version, cars=None):
    for expected_layout,finder in MAP_VIEWPORT_FINDERS:
        fitted=finder(rows,width,height)
        if not fitted:
            continue
        x0,y0,gw,gh,theta,area_ratio=fitted
        mapped=_remap_rows(rows,x0,y0,gw,gh,theta,width,height)
        candidate=_parse_core(mapped,pairs,gw,gh,server,catalog_version,cars=cars)
        if candidate['layout']!=expected_layout or candidate['status'] not in ('complete','partial'):
            continue
        if candidate['status']=='complete':
            confs=[c for s in candidate['slots'] for c in s.get('ocr_confidence',())]
            if not confs or min(confs)<FALLBACK_SLOT_CONF_MIN:
                continue
        else:
            _apply_photo_slot_gate(candidate,FALLBACK_PARTIAL_SLOT_CONF_MIN)
            matched=sum(1 for s in candidate['slots'] if s['state']=='matched')
            timed=sum(1 for s in candidate['slots'] if s.get('opponent_time') is not None)
            if not (matched>=3 or (expected_layout=='challenge' and matched>=2 and timed>=4)):
                continue
        candidate['diagnostics']['viewport_fallback']={
            'mode':'anchor_framed',
            'tilt_deg':round(degrees(theta),2),
            'area_ratio':round(area_ratio,4),
            'viewport':[round(x0,2),round(y0,2),round(gw,2),round(gh,2)],
        }
        return candidate
    return None


def parse_map_layout(image_size, ocr, catalog, *, server='cn', catalog_version=None, cars=None):
    """Return an observation requiring confirmation, never execution permission.

    ``image_size`` is (width,height); boxes are actual image coordinates, xywh.
    ``catalog`` contains only caller-approved (big,small) pairs, no scores needed.
    Unknown/ambiguous slots remain at their true ordinal, without compression.
    """
    out=_result(server,catalog_version)
    if server not in ('cn','global'):
        out['reason']='invalid_server';return out
    if not isinstance(image_size,(list,tuple)) or len(image_size)!=2 or not all(_number(x) for x in image_size):
        out['reason']='invalid_image_size';return out
    width,height=image_size
    if width<600 or height<300 or width*height>16_000_000 or not ASPECT_MIN <= width/height <= ASPECT_MAX:
        out['reason']='unsupported_image_geometry';return out
    try:
        pairs=_catalog(catalog);rows=_rows(ocr,width,height)
    except ValueError as exc:
        out['reason']=str(exc);return out
    primary=_parse_core(rows,pairs,width,height,server,catalog_version,cars=cars)
    if primary['status']=='complete':
        return primary
    fallback=_viewport_fallback(rows,pairs,width,height,server,catalog_version,cars=cars)
    return fallback if fallback is not None else primary
# ---------------------------------------------------------------------------
# MA9 Runtime Adapters (pure stateless conversions; no device/OCR I/O)
# ---------------------------------------------------------------------------

def normalize_ma9_ocr_rows(raw_rows):
    """Normalize MaaFramework / MA9 OCR row dicts into ``parse_map_layout`` rows.

    Accepts rows carrying either ``confidence`` or ``score`` and a 4-element
    ``box`` ``[x, y, w, h]``; drops empty/non-positive boxes safely.
    """
    rows = []
    for item in raw_rows or ():
        if not isinstance(item, dict):
            continue
        text = item.get('text')
        box = item.get('box')
        conf = item.get('confidence', item.get('score', 1.0))
        if not isinstance(text, str) or not text.strip():
            continue
        if not isinstance(box, (list, tuple)) or len(box) != 4:
            continue
        if box[2] <= 0 or box[3] <= 0:
            continue
        rows.append({
            'text': text,
            'confidence': max(0.0, min(1.0, float(conf))),
            'box': [float(box[0]), float(box[1]), float(box[2]), float(box[3])],
        })
    return rows


def catalog_from_strategy(strategy_data):
    """Extract ``(tracks_catalog, cars_list, catalog_version)`` from MA9 strategy JSON.

    Supports both ``duel_mea_strategy.json`` (schema v2) and legacy
    ``duel_auto_candidates.json`` (schema v1).
    """
    tracks = [
        {'big': t.get('big', t.get('大地图')), 'small': t.get('small', t.get('小地图'))}
        for t in (strategy_data or {}).get('tracks', [])
    ]
    cars = None
    if isinstance(strategy_data, dict) and isinstance(strategy_data.get('cars'), list):
        cars = [
            {
                'title': c.get('title'),
                'nickname': c.get('nickname'),
                'class': c.get('class'),
                'score': c.get('score'),
                'zones': c.get('zones'),
            }
            for c in strategy_data['cars']
            if c.get('title')
        ]
    sha_field = (strategy_data or {}).get('source_sha256')
    if isinstance(sha_field, dict):
        version = sha_field.get('gauntlet_data.json')
    else:
        version = sha_field
    return tracks, cars, version


def parse_ma9_gauntlet_screen(image_size, ocr_rows, strategy_data, *, server='cn'):
    """Parse any supported Gauntlet screenshot (qualifier, challenge, results, defense).

    Returns the exact ``parse_map_layout`` structured dict, including per-slot
    ``big``/``small`` tracks, ``opponent_time``, ``match_outcome`` (``win``/``loss``/``pending``),
    and opponent car/rating info when visible.
    """
    tracks, cars, version = catalog_from_strategy(strategy_data)
    rows = normalize_ma9_ocr_rows(ocr_rows)
    return parse_map_layout(
        image_size,
        rows,
        tracks,
        server=server,
        catalog_version=version,
        cars=cars,
    )


def extract_attack_snapshot(parsed_layout):
    """Bridge ``parse_ma9_gauntlet_screen`` output to MEA BO5 solver & ``duel_attack_session``.

    Returns a dict containing:
    - ``layout`` / ``status`` / ``complete``
    - ``tracks``: list of 5 ``(big, small)`` tuples (``None`` for unresolved slots)
    - ``opponent_times``: list of 5 floats/strings or ``None``
    - ``slot_outcomes``: list of 5 ``'win' | 'loss' | 'pending'`` strings (for MEA BO5)
    - ``attack_session_slots``: list of 5 ``{'slot': 1..5, 'status': 'win'|'loss'|'unplayed'|'unknown'}``
      dicts directly consumable by ``ma9_agent.duel_attack_session.decide_attack_action``
    """
    slots = list((parsed_layout or {}).get('slots') or ())
    if len(slots) != 5:
        raise ValueError('parsed_layout must contain exactly five slots')
    tracks = []
    opponent_times = []
    slot_outcomes = []
    attack_session_slots = []
    for idx, slot in enumerate(slots, 1):
        if slot.get('state') == 'matched' and slot.get('big') and slot.get('small'):
            tracks.append((slot['big'], slot['small']))
        else:
            tracks.append(None)
        opponent_times.append(slot.get('opponent_time'))
        raw_out = slot.get('match_outcome')
        if raw_out in ('win', 'loss'):
            slot_outcomes.append(raw_out)
            attack_session_slots.append({'slot': idx, 'status': raw_out})
        elif raw_out == 'pending' or (raw_out is None and slot.get('state') == 'matched'):
            slot_outcomes.append('pending')
            attack_session_slots.append({'slot': idx, 'status': 'unplayed'})
        else:
            slot_outcomes.append('pending')
            attack_session_slots.append({'slot': idx, 'status': 'unknown'})
    return {
        'layout': parsed_layout.get('layout'),
        'status': parsed_layout.get('status'),
        'complete': parsed_layout.get('status') == 'complete',
        'tracks': tracks,
        'opponent_times': opponent_times,
        'slot_outcomes': slot_outcomes,
        'attack_session_slots': attack_session_slots,
    }
