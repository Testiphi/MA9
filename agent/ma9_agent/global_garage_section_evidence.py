"""05BX pure C-section visual observation, restricted experimental 1280x720 layout.

No IO, clock, catalog lookup, device access or input authorization. BGR input
comes from the existing validated capture. Thresholds reproduce 05BW frozen
7aa50efb, not a general character recognizer or cross-layout calibration.
"""
from collections import deque
import numpy as np

SCHEMA_VERSION = 4
METHOD_VERSION = "05CP-c-section-v4"
PARAMETER_VERSION = "05BW-7aa50efb-local-v1"
PARAMS = dict(white_min=170, white_spread=60, glyph_dark=100, line_gray=150,
              ocr_confidence=.80, card_tolerance_px=6, marker_tolerance_px=2,
              relative_tolerance_px=2, production_calibrated=False,
              marker_height_ratios=[.16,.35], marker_area_ratio=.5,
              marker_square_delta=6, seam_search_height_ratio=.3,
              marker_seam_delta_ratio=.08, marker_column_offset_ratio=.5,
              ocr_overlap_ratio=.65, glyph_border=3, glyph_component_min=8,
              glyph_min_width=10, glyph_min_height=20, glyph_left_mid_min=10,
              glyph_aperture_ratio=.15, divider_badge_margin=6,
              divider_gap_margin=2, divider_transitions=8,
              divider_max_columns=8, divider_coaxial_delta=3)

PIXEL_TEXT_METHOD = "05CP-group-c-sized-contour-v3"
PIXEL_TEMPLATE_SHA256 = "ccf86a73068c3e77636205ee7b7b2083c43af6f3d43e86511d0727252ba9602e"
PIXEL_TEMPLATE_INPUT_SHA256 = "ec3768887f8a9f93522de4ddf4adf4155c8170d7b6308f205c4ce452f824c9be"
# Human visually labelled C from 05CB segment-6/frame-010, full inner ROI.
# Frozen row-major uint8 0/1 bytes; no runtime read or template adaptation.
PIXEL_TEMPLATE = bytes.fromhex(
    "000000000000000000000000000000000000000000000000000000000000000000000000000000000000"
    "000000000000000000000000000000000000000000000000000000000000000000000000000000000000"
    "000000000000000000000000000000000000000000000000000000000000000000000000000000000000"
    "000000000000000000000000000000000000000000000000000000000000000000000000000000000000"
    "000000000000000000000000000000000000000000000000000000000000000000000000000000000000"
    "000000000000000000000000000001010101010101010101010101010100000000000000000000000000"
    "000000000000000000000000010101010101010101010101010101010101010000000000000000000000"
    "000000000000000000000001010101010101010101010101010101010101010100000000000000000000"
    "000000000000000000000101010101010101010101010101010101010101010101000000000000000000"
    "000000000000000000010101010101010101010101010101010101010101010101000000000000000000"
    "000000000000000000010101010101010100000000000000000001010101010101010000000000000000"
    "000000000000000000010101010101010000000000000000000000010101010101010000000000000000"
    "000000000000000000010101010101010000000000000000000000010101010101010000000000000000"
    "000000000000000000010101010101000000000000000000000000010101010101010000000000000000"
    "000000000000000000010101010101000000000000000000000000010101010101010000000000000000"
    "000000000000000000010101010101000000000000000000000000010101010101010000000000000000"
    "000000000000000000010101010101000000000000000000000000000101010101000000000000000000"
    "000000000000000000010101010101000000000000000000000000000000000000000000000000000000"
    "000000000000000000010101010101000000000000000000000000000000000000000000000000000000"
    "000000000000000000010101010101000000000000000000000000000000000000000000000000000000"
    "000000000000000000010101010101000000000000000000000000000000000000000000000000000000"
    "000000000000000000010101010101000000000000000000000000000000000000000000000000000000"
    "000000000000000000010101010101000000000000000000000000000000000000000000000000000000"
    "000000000000000000010101010101000000000000000000000000000000000000000000000000000000"
    "000000000000000000010101010101000000000000000000000000000000000000000000000000000000"
    "000000000000000000010101010101000000000000000000000000000000000000000000000000000000"
    "000000000000000000010101010101000000000000000000000000010101010101000000000000000000"
    "000000000000000000010101010101000000000000000000000000010101010101010000000000000000"
    "000000000000000000010101010101000000000000000000000000010101010101010000000000000000"
    "000000000000000000010101010101010000000000000000000000010101010101010000000000000000"
    "000000000000000000010101010101010000000000000000000000010101010101010000000000000000"
    "000000000000000000010101010101010000000000000000000001010101010101010000000000000000"
    "000000000000000000010101010101010101000000000000000101010101010101010000000000000000"
    "000000000000000000010101010101010101010101010101010101010101010101000000000000000000"
    "000000000000000000000101010101010101010101010101010101010101010101000000000000000000"
    "000000000000000000000001010101010101010101010101010101010101010000000000000000000000"
    "000000000000000000000000000101010101010101010101010101010101000000000000000000000000"
    "000000000000000000000000000000010101010101010101010101000000000000000000000000000000"
    "000000000000000000000000000000000000000000000000000000000000000000000000000000000000"
    "000000000000000000000000000000000000000000000000000000000000000000000000000000000000"
    "000000000000000000000000000000000000000000000000000000000000000000000000000000000000"
    "000000000000000000000000000000000000000000000000000000000000000000000000000000000000"
    "000000000000000000000000000000000000000000000000000000000000000000000000000000000000"
)

# The fixed template alone defines the one-pixel contour envelope. No input
# alignment, scale search or additional screenshot templates are used.
_TEMPLATE_MASK = np.frombuffer(PIXEL_TEMPLATE, dtype=np.uint8).reshape(43,42).astype(bool)
_TEMPLATE_PAD = np.pad(_TEMPLATE_MASK, 1)
_TEMPLATE_NEIGHBORS = [_TEMPLATE_PAD[dy:dy+43,dx:dx+42] for dy in range(3) for dx in range(3)]
_TEMPLATE_CORE = np.logical_and.reduce(_TEMPLATE_NEIGHBORS)
_TEMPLATE_ENVELOPE = np.logical_or.reduce(_TEMPLATE_NEIGHBORS)
# Longest central right-opening run in the frozen template, inclusive 17..25.
_TEMPLATE_OPEN_ROWS = slice(17,26)


def observe_exact_c_text(image_bgr, marker_box):
    """Independent exact/contour full-ROI observation; legacy callable name."""
    value = dict(method_version=PIXEL_TEXT_METHOD, text=None, confidence=None,
                 template_sha256=PIXEL_TEMPLATE_SHA256,
                 template_input_sha256=PIXEL_TEMPLATE_INPUT_SHA256,
                 template_label_source="human_visual_C_05CB_segment6_frame010",
                 marker_box=list(marker_box), roi_box=None, roi_size=None,
                 matched=False, match_mode=None, reason="unsupported_complete_marker_size")
    x,y,w,h = marker_box
    if (w,h) not in ((48,49),(49,49)) or x<0 or y<0 or x+w>image_bgr.shape[1] or y+h>image_bgr.shape[0]:
        return value
    roi = image_bgr[y+3:y+h-3,x+3:x+w-3]
    roi_width = w-6
    value.update(roi_box=[x+3,y+3,roi_width,43],roi_size=[roi_width,43],
                 template_padding_right_px=roi_width-42)
    if roi.shape!=(43,roi_width,3):
        return value
    # R-first floating point evaluation matches the frozen research bytes.
    gray = np.round(.299*roi[:,:,2]+.587*roi[:,:,1]+.114*roi[:,:,0])
    bits = (gray<100).astype(np.uint8)
    # Keep the template's top-left anchor. A 49px plaque contributes one
    # additional right background column; it is measured, never cropped away.
    padding = ((0,0),(0,roi_width-42))
    template = np.pad(_TEMPLATE_MASK,padding)
    core = np.pad(_TEMPLATE_CORE,padding)
    envelope = np.pad(_TEMPLATE_ENVELOPE,padding)
    exact = bool(np.array_equal(bits,template))
    ink = bits.astype(bool)
    missing_core = int(np.count_nonzero(core & ~ink))
    outside_envelope = int(np.count_nonzero(ink & ~envelope))
    parts = components(ink)
    holes = [p for p in components(~ink)
             if p[0]>0 and p[1]>0 and p[0]+p[2]<roi_width and p[1]+p[3]<43]
    profile = ink[_TEMPLATE_OPEN_ROWS]
    constant_profile = bool(np.all(profile == profile[0]))
    contour = bool(not missing_core and not outside_envelope and len(parts)==1
                   and not holes and constant_profile)
    matched = exact or contour
    mode = "exact" if exact else "contour" if contour else None
    value.update(text="C" if matched else None, matched=matched, match_mode=mode,
                 reason="exact_full_inner_roi" if exact else "fixed_template_contour_band"
                        if contour else "outside_supported_C_contour",
                 foreground_pixels=int(bits.sum()), contour_band_px=1,
                 required_core_pixels=int(_TEMPLATE_CORE.sum()), envelope_pixels=int(_TEMPLATE_ENVELOPE.sum()),
                 missing_core_pixels=missing_core, outside_envelope_pixels=outside_envelope,
                 component_count=len(parts), enclosed_hole_count=len(holes),
                 fixed_open_rows=[17,26], constant_open_profile=constant_profile)
    return value


def complete(page):
    # Independent transcription of preserved 05BV complete_cards semantics.
    found = {}
    for card in page.get("cards", []):
        cand = card.get("candidate")
        if (card.get("identity_status") == "unique" and cand
                and not card.get("out_of_bounds") and not card.get("geometry_uncertain")
                and not any(card.get("clipped", {}).values())):
            key = cand["id"]
            found[key] = None if key in found else card
    return {key: value for key, value in found.items() if value is not None}


def delta(a, b):
    return max(abs(x-y) for x, y in zip(a, b))


def components(mask):
    mask = mask.copy()
    result = []
    h, w = mask.shape
    for yy, xx in zip(*np.nonzero(mask)):
        if not mask[yy, xx]:
            continue
        mask[yy, xx] = False
        queue, points = deque([(int(yy), int(xx))]), []
        while queue:
            y, x = queue.popleft()
            points.append((y, x))
            for dy in (-1, 0, 1):
                for dx in (-1, 0, 1):
                    ny, nx = y+dy, x+dx
                    if 0 <= ny < h and 0 <= nx < w and mask[ny, nx]:
                        mask[ny, nx] = False
                        queue.append((ny, nx))
        ys, xs = zip(*points)
        result.append((min(xs), min(ys), max(xs)-min(xs)+1, max(ys)-min(ys)+1, len(points)))
    return result


def compare_c_sections(evidences, pages):
    """Compare four in-memory observations; caller alone checks their provenance."""
    reasons = []
    if len(evidences) != 4 or len(pages) != 4:
        return {"accepted": False, "reasons": ["requires_four_section_samples"]}
    if any(e.get("schema_version") != SCHEMA_VERSION or e.get("method_version") != METHOD_VERSION
           or e.get("parameter_version") != PARAMETER_VERSION for e in evidences):
        return {"accepted": False, "reasons": ["section_schema_method_mismatch"]}
    if any(e.get("status") != "observed" for e in evidences):
        return {"accepted": False, "reasons": ["section_not_observed_in_all_four_frames"],
                "frame_reasons": [e.get("reasons", []) for e in evidences]}
    cards = [{k: v["card"] for k, v in complete(p).items()} for p in pages]
    if any(len(c) != 2 or c.keys() != cards[0].keys() for c in cards):
        reasons.append("section_complete_identity_set_mismatch")
    elif any(e["cards"] != c for e, c in zip(evidences, cards)):
        reasons.append("section_card_association_mismatch")
    else:
        # Preserve both pair stability and fresh-vs-previous-LAST, not only first.
        for a, b in ((0,1),(2,3),(1,2),(1,3),(0,2),(0,3)):
            if any(delta(cards[a][k], cards[b][k]) > PARAMS["card_tolerance_px"] for k in cards[0]):
                reasons.append("section_absolute_card_movement")
        reference = evidences[0]
        for value in evidences[1:]:
            if (delta(reference["marker"]["box"], value["marker"]["box"]) > PARAMS["marker_tolerance_px"]
                    or abs(reference["line_center"] - value["line_center"]) > PARAMS["marker_tolerance_px"]):
                reasons.append("section_absolute_marker_line_movement")
            if delta(reference["relative_offsets"], value["relative_offsets"]) > PARAMS["relative_tolerance_px"]:
                reasons.append("section_relative_geometry_changed")
    return {"accepted": not reasons, "reasons": sorted(set(reasons)),
            "method_version": METHOD_VERSION, "parameter_version": PARAMETER_VERSION}


def runs(values):
    groups = []
    for x in values:
        if not groups or x > groups[-1][-1]+1:
            groups.append([int(x)])
        else:
            groups[-1].append(int(x))
    return groups


def observe_c_section(image_bgr, full_frame_words, page, *, enable_exact_group_c=False):
    """No catalog, filenames, expected class or reference frame is consulted."""
    if not isinstance(image_bgr, np.ndarray) or image_bgr.dtype != np.uint8:
        raise TypeError("section_image_requires_uint8_Bgr")
    image, ocr = image_bgr[:, :, ::-1], full_frame_words  # Exactly one BGR -> RGB view.
    result = dict(schema_version=SCHEMA_VERSION, method_version=METHOD_VERSION, parameter_version=PARAMETER_VERSION, status="rejected", ok=False, reasons=[], parameters=dict(PARAMS), processed_size=[1280,720], coordinate_system="processed_1280x720_xywh", marker_candidates=[], original_ocr=[], pixel_text=None, primary_text_source=None, conflict=False, exact_group_c_enabled=enable_exact_group_c)
    def reject(reason):
        result["reasons"].append(reason)
        return result
    if page.get("page") != "garage_list" or image.shape != (720, 1280, 3) or page.get("size") != [1280, 720]:
        return reject("not_supported_garage_list")
    cards = complete(page)
    if len(cards) != 2:
        result["status"]="not_applicable"
        return reject("requires_exactly_two_complete_unique_cards")
    items = sorted(cards.items(), key=lambda p:p[1]["card"][1])
    top, bottom = (v["card"] for _, v in items)
    if items[0][1].get("row") != 0 or items[1][1].get("row") != 1 or abs(top[0]-bottom[0]) > 6 or bottom[1] <= top[1]+top[3]:
        result["status"]="not_applicable"
        return reject("not_two_rows_of_one_column")
    # Search entire width in the inter-row seam; scale from observed card height.
    height = min(top[3], bottom[3])
    seam = (top[1]+top[3]+bottom[1])/2
    y0, y1 = max(150, int(seam-height*PARAMS["seam_search_height_ratio"])), min(680, int(seam+height*PARAMS["seam_search_height_ratio"]))
    roi = image[y0:y1].astype(int)
    mask = (roi.min(2)>PARAMS["white_min"]) & ((roi.max(2)-roi.min(2))<PARAMS["white_spread"])
    candidates=[]
    for x,y,w,h,area in components(mask):
        y += y0
        if (PARAMS["marker_height_ratios"][0]*height <= w <= PARAMS["marker_height_ratios"][1]*height and PARAMS["marker_height_ratios"][0]*height <= h <= PARAMS["marker_height_ratios"][1]*height
                and abs(w-h)<=PARAMS["marker_square_delta"] and area>=PARAMS["marker_area_ratio"]*w*h and abs(y+h/2-seam)<=PARAMS["marker_seam_delta_ratio"]*height
                and x>0 and x+w<image.shape[1]):
            candidates.append(dict(box=[x,y,w,h], white_area=area))
    result["marker_candidates"] = candidates
    if len(candidates) != 1:
        return reject("missing_or_multiple_complete_white_markers")
    marker = candidates[0]; x,y,w,h=marker["box"]; cx=x+w//2
    # Marker must occupy a genuine gap to the LEFT of both full cards.
    gap_left = max([c["card"][0]+c["card"][2] for c in page["cards"] if c["card"][0]+c["card"][2]<=x] or [0])
    gap_right = min(top[0],bottom[0])
    if not gap_left <= x < x+w <= gap_right or not 0 < gap_right-cx < PARAMS["marker_column_offset_ratio"]*min(top[2],bottom[2]):
        return reject("marker_not_in_adjacent_column_gap")
    texts=[]
    for token in ocr:
        tx,ty,tw,th=token["box"]
        ix=max(0,min(tx+tw,x+w)-max(tx,x)); iy=max(0,min(ty+th,y+h)-max(ty,y))
        if ix*iy >= PARAMS["ocr_overlap_ratio"]*w*h and x <= tx+tw/2 <= x+w and y <= ty+th/2 <= y+h:
            texts.append(token)
    result["overlapping_ocr"] = texts
    result["original_ocr"] = [dict(t) for t in texts]
    if len(texts)!=1 or texts[0]["text"].strip()!="C":
        result["conflict"] = bool(texts)
        return reject("independent_C_text_missing_ambiguous_or_low_confidence")
    if texts[0]["confidence"]>=PARAMS["ocr_confidence"]:
        result["primary_text_source"] = "original_ocr"
    elif enable_exact_group_c:
        result["pixel_text"] = observe_exact_c_text(image_bgr, marker["box"])
        if not result["pixel_text"]["matched"]:
            return reject("independent_C_text_missing_ambiguous_or_low_confidence")
        result["primary_text_source"] = PIXEL_TEXT_METHOD
    else:
        return reject("independent_C_text_missing_ambiguous_or_low_confidence")
    gray=np.round(image[:,:,0]*.299+image[:,:,1]*.587+image[:,:,2]*.114)
    ink=gray[y+3:y+h-3,x+3:x+w-3]<PARAMS["glyph_dark"]
    parts=[p for p in components(ink) if p[4]>=8]
    if len(parts)!=1:
        return reject("glyph_not_single_component")
    gx,gy,gw,gh,ga=parts[0]
    glyph=ink[gy:gy+gh,gx:gx+gw]
    mid=glyph[gh//3:2*gh//3]
    # C's upper/lower lips can enter the middle third. Require a contiguous
    # right-facing aperture with ink on its left, not an empty whole third.
    aperture=runs(np.flatnonzero((glyph[:,2*gw//3:].sum(1)==0) & (glyph[:,:max(1,gw//3)].sum(1)>0)))
    aperture_height=max((len(v) for v in aperture),default=0)
    result["glyph"] = dict(box=[x+3+gx,y+3+gy,gw,gh],area=ga,left_mid_ink=int(mid[:,:max(1,gw//3)].sum()),right_mid_ink=int(mid[:,2*gw//3:].sum()),right_aperture_height=aperture_height)
    if gw<10 or gh<20 or result["glyph"]["left_mid_ink"]<10 or aperture_height<PARAMS["glyph_aperture_ratio"]*gh:
        return reject("C_open_right_shape_not_supported")
    # Count separate bright runs above AND below, search the full card gap.
    upper=(top[1], y-6); lower=(y+h+6,bottom[1]+bottom[3])
    line_candidates=[]
    for lx in range(gap_left+2,gap_right-2):
        counts=[]
        for a,b in (upper,lower):
            v=gray[a:b,lx]>PARAMS["line_gray"]
            counts.append(int(np.count_nonzero(np.diff(v.astype(np.int8)))))
        if min(counts)>=8:
            line_candidates.append(lx)
    groups=runs(line_candidates)
    result["line"] = dict(search_x=[gap_left+2,gap_right-2],upper_y=list(upper),lower_y=list(lower),active_groups=groups)
    if len(groups)!=1 or len(groups[0])>8 or min(abs(lx-cx) for lx in groups[0])>3:
        return reject("missing_multiple_or_noncoaxial_upper_lower_dotted_line")
    result.update(ok=True,status="observed",marker=marker,marker_center=[cx,y+h//2],line_center=float(sum(groups[0])/len(groups[0])),
                  relative_offsets=[top[0]-cx,bottom[0]-cx],cards={k:v["card"] for k,v in items},text=texts[0])
    return result


