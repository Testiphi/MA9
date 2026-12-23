"""Garage label pictures and the rows that use them.

Written by ``tools/garage_labels.py``; change it with that tool, not by hand.
``PICTURES`` holds PNG bytes with the digest of their BGR pixels, merged from
``garage_label_data_p*.py`` shards so every module stays under the file-size
guard. Every row of ``WHOLE_LABELS`` is one car recognised by its complete
printed name:

``cue``/``cue_slips``       how the last model line has to begin, and how many letters may differ
``brand_slips``             letters of the brand OCR may have wrong
``brand_confidence``        lowest OCR confidence for the brand line
``small_text``              words the raw reading must (not) contain before tiny print may be compared blurred
``views``                   the same label as seen in reviewed frames; ``parts`` must match one by one
"""

from .garage_label_data_p1 import PICTURES as _PICTURES_P1
from .garage_label_data_p2 import PICTURES as _PICTURES_P2

PICTURES = {
    **_PICTURES_P1,
    **_PICTURES_P2,
}

WHOLE_LABELS = [{'id': 'car_a578bd2790839920',
  'title': 'Dodge Charger SRT Hellcat Redeye Widebody',
  'grade': 'C',
  'brand': 'DODGE',
  'model': 'CHARGER SRT HELLCAT REDEYE WIDEBODY',
  'name_rows': 3,
  'cue': 'hellcat',
  'cue_slips': 0,
  'brand_slips': 1,
  'brand_confidence': 0.7,
  'small_text': None,
  'views': [{'source': {'scan_id': 'b295628bf4a14e9da868fe63f50054f8',
                        'frame_ordinal': 128,
                        'image': 'MA9-evidence\\20261011-05GU-name-recovery-package\\package\\MA9-preview\\debug\\global_garage_raw_evidence\\07e3b115383a4c768c7581533fa5379b\\segment-16\\cdcea846be9a412dad7a66aace3358ac\\frame-008.png',
                        'png_sha256': 'adcd6e99f6cb85dd35097db42e6b61f52b6396dc6ab2a8e0ea5af66b10cd40c7',
                        'card_index': 2,
                        'native_job_id': 100002795,
                        'session_id': 'cdcea846be9a412dad7a66aace3358ac',
                        'card': [692, 225, 399, 198],
                        'page_cache': 'cache/frame-0128.page.json'},
             'reference_roi': [974, 350, 1065, 368],
             'outer_roi': [972, 348, 1067, 370],
             'brand_roi': [972, 338, 1005, 350],
             'row_offsets': [[0, 0, 46, 9], [0, 6, 91, 12]],
             'parts': {},
             'raw_reference_words': ['DOOGE', 'CHARGERSRT', 'HELLCAT REOEYEWIDEBOOY'],
             'scope': 'complete label pixels from independently passed old consumer; not current grade owned or '
                      'native job',
             'pictures': {'core': 'charger_redeye_1_core',
                          'outer': 'charger_redeye_1_outer',
                          'brand': 'charger_redeye_1_brand'}}]},
 {'id': 'car_00bbb8ac1279e6f9',
  'title': 'Formula E Gen 3 EVO Championship Edition',
  'grade': 'A',
  'brand': 'FORMULA E',
  'model': 'GEN 3 EVO CHAMPIONSHIP EDITION',
  'name_rows': 2,
  'cue': 'gen',
  'cue_slips': 1,
  'brand_slips': 0,
  'brand_confidence': 0.9,
  'small_text': {'without': ['2'], 'with': [['evo', 'evg'], ['champ']]},
  'views': [{'source': {'scan_id': 'b295628bf4a14e9da868fe63f50054f8',
                        'frame_ordinal': 355,
                        'image': 'MA9-evidence\\20261011-05GU-name-recovery-package\\package\\MA9-preview\\debug\\global_garage_raw_evidence\\07e3b115383a4c768c7581533fa5379b\\segment-45\\0a5b5257916345909cde55dfa94ed88e\\frame-003.png',
                        'png_sha256': '3d2be407aa0ccd2ab91aff0f6036b5c55209950ccb81fcccd932403214972964',
                        'card_index': 1,
                        'native_job_id': 100006508,
                        'session_id': '0a5b5257916345909cde55dfa94ed88e',
                        'card': [454, 225, 399, 198],
                        'page_cache': 'cache/frame-0355.page.json'},
             'reference_roi': [735, 358, 829, 367],
             'outer_roi': [733, 356, 831, 369],
             'row_offsets': [[0, 0, 94, 9]],
             'parts': {'GEN_3_EVO': [0, 27], 'CHAMPIONSHIP': [27, 70], 'EDITION': [70, 94]},
             'raw_reference_words': ['FORMULA E', 'GEN 3 EVO CHAMFIONSHP EOITION'],
             'scope': 'complete label pixels from independently passed old consumer; not current grade owned or '
                      'native job',
             'pictures': {'core': 'formula_e_gen3_evo_1_core', 'outer': 'formula_e_gen3_evo_1_outer'}},
            {'source': {'scan_id': 'b295628bf4a14e9da868fe63f50054f8',
                        'frame_ordinal': 357,
                        'image': 'MA9-evidence\\20261011-05GU-name-recovery-package\\package\\MA9-preview\\debug\\global_garage_raw_evidence\\07e3b115383a4c768c7581533fa5379b\\segment-45\\0a5b5257916345909cde55dfa94ed88e\\frame-005.png',
                        'png_sha256': '17085f41085160cf020c53800d31415c442a618d72581215a899e2f9e2392017',
                        'card_index': 1,
                        'native_job_id': 100006546,
                        'session_id': '0a5b5257916345909cde55dfa94ed88e',
                        'card': [125, 225, 399, 198],
                        'page_cache': 'cache/frame-0357.page.json'},
             'reference_roi': [406, 358, 500, 368],
             'outer_roi': [404, 356, 502, 370],
             'row_offsets': [[0, 0, 94, 10]],
             'parts': {'GEN_3_EVO': [0, 27], 'CHAMPIONSHIP': [27, 70], 'EDITION': [70, 94]},
             'raw_reference_words': ['FORMULA E', 'GEN 3EW CHAMPIONSHIP EOITON'],
             'scope': 'complete label pixels from independently passed old consumer; not current grade owned or '
                      'native job',
             'pictures': {'core': 'formula_e_gen3_evo_2_core', 'outer': 'formula_e_gen3_evo_2_outer'}}]}]
