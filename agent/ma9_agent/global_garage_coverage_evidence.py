"""Derived observation links and terminal measurements; never inventory truth."""
import statistics

import cv2
import numpy as np


def source_key(page, frame, card, index):
    return {key: value for key, value in dict(
        chain_id=page.get('chain_id'), segment_number=page.get('segment_number'),
        session_id=frame.get('session_id'), request_id=frame.get('request_id'),
        native_job_id=frame.get('native_job_id'), frame_id=frame.get('frame_id'),
        global_page_number=page.get('global_page_number'), local_page_number=page.get('page_number'),
        row=card.get('row'), card_index=index).items()}


def complete(card):
    return (card.get('identity_status') == 'unique' and bool(card.get('candidate'))
            and not card.get('out_of_bounds') and not card.get('geometry_uncertain')
            and not any(card.get('clipped', {}).values()) and not card.get('conflicts'))


def visible_span(card, observation):
    """Return only a uniquely matching measured coverage span, never full width."""
    if card.get('out_of_bounds') or card.get('conflicts') or len(card.get('card', [])) != 4:
        return None
    clipped = card.get('clipped', {})
    if clipped.get('left') and clipped.get('right'):
        return None
    if card.get('geometry_uncertain') and not any(clipped.values()):
        return None
    x, y, width, height = card['card']
    rows = [r for r in (observation.get('coverage') or {}).get('rows', []) if r['row'] == card.get('row')]
    spans = [s for r in rows for s in r['cards'] if s['start'] == x and s['end'] == x+width]
    if len(rows) != 1 or len(spans) != 1:
        return None
    if any(region['start'] < x+width and region['end'] > x for region in rows[0]['unresolved']):
        return None
    return (x, x+width, y, height)


def _pair(page):
    frames, observations = page.get('confirmation_frames', []), page.get('confirmation_observations', [])
    if len(frames) != 2 or len(observations) != 2 or frames[0]['native_job_id'] == frames[1]['native_job_id']:
        return None
    values = []
    for frame, observation in zip(frames, observations):
        values.append([dict(key=source_key(page, frame, card, i), card=card,
                            span=visible_span(card, observation))
                       for i, card in enumerate(observation['cards'])])
    return values


def _near(first, second):
    return first is not None and second is not None and max(abs(a-b) for a,b in zip(first, second)) <= 6


def _source_pairs(values):
    sources = [[v for v in side if not complete(v['card'])] for side in values]
    groups = []
    for first in sources[0]:
        matches = [second for second in sources[1]
                   if first['card'].get('row') == second['card'].get('row')
                   and first['card'].get('clipped') == second['card'].get('clipped')
                   and _near(first['span'], second['span'])]
        if len(matches) != 1:
            continue
        second = matches[0]
        reverse = [value for value in sources[0] if value['card'].get('row') == second['card'].get('row')
                   and value['card'].get('clipped') == second['card'].get('clipped')
                   and _near(value['span'], second['span'])]
        if len(reverse) == 1:
            groups.append((first, second))
    return groups


def _destination_pairs(values):
    ids = {v['card']['candidate']['id'] for v in values[0] if complete(v['card'])}
    pairs = {}
    for identity in ids:
        matches = [[v for v in side if complete(v['card']) and v['card']['candidate']['id'] == identity]
                   for side in values]
        if any(len(side) != 1 for side in matches):
            continue
        first, second = matches[0][0], matches[1][0]
        if first['card'].get('row') == second['card'].get('row') and _near(first['span'], second['span']):
            pairs[identity] = (first, second)
    return pairs


def _maps(source, target, displacement):
    if source['card'].get('row') != target['card'].get('row') or source['span'] is None or target['span'] is None:
        return False
    a, b = source['span'], target['span']
    if abs(a[2]-b[2]) > 6 or abs(a[3]-b[3]) > 6:
        return False
    src_badge = (source['card'].get('class_observation') or {}).get('value')
    dst_badge = (target['card'].get('class_observation') or {}).get('value')
    if src_badge is not None and dst_badge is not None and src_badge != dst_badge:
        return False
    clip = source['card'].get('clipped', {})
    edges = [1] if clip.get('left') else [0] if clip.get('right') else [0, 1]
    return all(abs(a[edge]-displacement-b[edge]) <= 6 for edge in edges)


def derive_unresolved_links(parts):
    raw, regions, links, bridge_frames, bridge_pages = [], [], [], 0, 0
    for part, _ in parts:
        for page in part['pages']:
            values = _pair(page)
            if values is None:
                continue
            if page.get('bridge_observation'):
                bridge_pages += 1
                bridge_frames += 2
            for side in values:
                raw.extend(dict(source=value['key'], raw_card=value['card'], bridge_revisit=bool(page.get('bridge_observation')))
                           for value in side if not complete(value['card']))
            for frame, observation in zip(page['confirmation_frames'], page['confirmation_observations']):
                for row in (observation.get('coverage') or {}).get('rows', []):
                    for index, region in enumerate(row['unresolved']):
                        regions.append(dict(source=source_key(page, frame, {'row': row['row']}, None),
                            region_index=index, raw_region=region, kind='unresolved_geometry_not_a_vehicle'))
        pages = {page['page_number']: page for page in part['pages']}
        for transition in part.get('transitions', []):
            if not transition.get('accepted') or transition.get('reason') != 'adjacent_overlap_proven':
                continue
            anchors = transition.get('shared_anchors', [])
            moves = [a['leftward_pixels'] for a in anchors]
            if (not moves or min(moves) <= 6 or max(moves)-min(moves) > 6
                    or any(a['row_delta_pixels'] > 6 for a in anchors)):
                continue
            previous, current = pages.get(transition['previous_page']), pages.get(transition['current_page'])
            if previous is None or current is None:
                continue
            source, target = _pair(previous), _pair(current)
            if source is None or target is None:
                continue
            displacement = statistics.median(moves)
            destinations = _destination_pairs(target)
            proposals = []
            for group in _source_pairs(source):
                choices = [identity for identity, pair in destinations.items()
                           if all(_maps(src, dst, displacement) for src in group for dst in pair)]
                proposals.append((group, choices))
            for group, choices in proposals:
                if len(choices) != 1 or sum(choices[0] in other for _, other in proposals) != 1:
                    continue
                identity = choices[0]
                links.append(dict(vehicle_id=identity, source_observations=[v['key'] for v in group],
                    later_complete_observations=[v['key'] for v in destinations[identity]],
                    transition=dict(segment_number=part.get('segment_number'), previous_page=transition['previous_page'],
                                    current_page=transition['current_page'], measured_leftward_pixels=displacement),
                    kind='geometric_observation_link_only', original_identity_upgraded=False, inventory_truth=False))
    def token(key):
        return tuple(key.values())
    resolved = {token(key) for link in links for key in link['source_observations']}
    pending = [value for value in raw if token(value['source']) not in resolved]
    return dict(raw_unresolved_observations=raw, resolved_links=links, pending_observations=pending,
                unresolved_geometry_regions=regions,
                counts=dict(raw_unresolved_observations=len(raw), resolved_observations=len(resolved),
                            pending_observations=len(pending), bridge_revisit_pages=bridge_pages,
                            bridge_revisit_frames=bridge_frames, unresolved_geometry_regions=len(regions),
                            linked_vehicle_ids=len({l['vehicle_id'] for l in links})),
                counts_are_observations_not_inventory_entities=True)


def measure_right_boundary(image, page):
    measurements = []
    for row in (page.get('coverage') or {}).get('rows', []):
        top, bottom = row['band']
        right = max((span['end'] for span in row['cards']), default=0)
        region = image[top:bottom, right:1280]
        gray = cv2.cvtColor(region, cv2.COLOR_BGR2GRAY) if region.size else None
        measurements.append(dict(row=row['row'], band=[top, bottom], measured_card_right_edge=right,
            right_region_width=1280-right, mean_gray=float(gray.mean()) if gray is not None else None,
            std_gray=float(gray.std()) if gray is not None else None,
            mean_horizontal_gradient=float(np.abs(np.diff(gray.astype(float), axis=1)).mean())
                if gray is not None and gray.shape[1] > 1 else None,
            measured_spans=row['cards'], unresolved_regions=row['unresolved'],
            blank_confirmed=False, endpoint_certified=False))
    return dict(rows=measurements, measurement_only=True, endpoint_certified=False)


def endpoint_measurements(report, parts):
    rows = []
    for part, _ in parts:
        for frame in part['frame_artifacts']:
            if 'right_boundary_measurement' in frame:
                rows.append(dict(source_frame={k: frame.get(k) for k in
                    ('segment_number', 'session_id', 'request_id', 'native_job_id', 'frame_id', 'png', 'observation')},
                    measurement=frame['right_boundary_measurement']))
    last = report['transitions'][-1] if report['transitions'] else None
    motion_candidate = bool(last and last.get('reason') == 'no_visible_progress')
    candidate = None
    if motion_candidate:
        candidate = dict(reason='no_visible_progress_after_receipt_not_terminal_proof',
            swipe_receipt=last['swipe_receipt'], shared_anchors=last['shared_anchors'],
            before_frames=last['previous_confirmation_frames'], after_frames=last['current_confirmation_frames'],
            end_proof=False)
    return dict(status='endpoint_candidate' if motion_candidate else 'measurement_only',
        no_motion_candidate=candidate, right_boundary_measurements=rows,
        blank_threshold_calibrated=False, natural_endpoint_positive_example_available=False,
        endpoint_certified=False, end_status='not_proven', whole_inventory_complete=False)
