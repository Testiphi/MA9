"""Bounded checks for the saved-frame-only star reader."""

import hashlib
import sys
import unittest
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from duel_garage_stars_offline import aggregate_observations, read_star_bar


DEBUG = (Path(__file__).resolve().parents[2] / 'build' /
         'user-test-garage-bcd-4ef2923/MA9-preview/debug')
ARCHIVE = Path(__file__).resolve().parents[2] / 'MA9-evidence/20260927-05X-live/run/frames'
RUN_X = 'ce3b515fe3624bb5b32b1951eb0fbf4f'
RUN_W = 'b8ebb7e58f0a4793b0b7d48613682568'
PINS = {
    (RUN_X, 5): 'e7e11c92d0a74a779c85decb8f92374ada7dfa7261033cb64882de0e69ae1302',
    (RUN_X, 32): '3e3fcf4e251a7b02e33bd0f79f67a98415c305f99967e45a34f17fd199952171',
    (RUN_X, 34): '5de9c51d7c1fdfa1f9fa5523e642ad5ff7e17c168488e1c4b4180b39a770e309',
    (RUN_W, 13): 'b0f812b91fe31b1b55f93cd9870c605db64df7336f3e00c114c621a9396af10f',
    (RUN_W, 126): '8632de92540e5f5b9b61a18d10c5f71dacc39bb3adaca9deb3457401aa6824ba',
    (RUN_W, 152): '61d7bc648f805ed1e4835361d4b1b182775f217656a4865b749e89b1a86342c3',
}


def original(run, number):
    return DEBUG / f'duel-garage-{run}' / 'frames' / f'{number:06}.png'


def saved_frame(run, number):
    path = original(run, number)
    if not path.is_file() and run == RUN_X:
        path = ARCHIVE / path.name
    if not path.is_file():
        raise unittest.SkipTest(f'saved evidence unavailable: {path}')
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != PINS[run, number]:
        raise AssertionError(f'changed star evidence: {path}')
    return cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)


def gold_background(number):
    # The two real 05X cards at x=429 and x=865 are both six-star gold.
    # Only bar geometry and occlusion are tested here, never vehicle identity.
    if original(RUN_W, number).is_file():
        return saved_frame(RUN_W, number)
    return saved_frame(RUN_X, 5)


class SavedFrameReaderTests(unittest.TestCase):
    def test_two_formula_e_frames_preserve_sixth_dark_slot(self):
        # Distinct captures of the same Formula E card. Use each capture's own x.
        second = (RUN_W, 152, 633) if original(RUN_W, 152).is_file() else (RUN_X, 32, 638)
        cases = [(RUN_X, 34, 644), second]
        for run, capture, left in cases:
            with self.subTest(run=run, capture=capture):
                row = read_star_bar(saved_frame(run, capture), [left, 395, 420, 212])
                self.assertTrue(row['complete'], row)
                self.assertEqual((row['stars_lit'], row['star_slots']), (5, 6))

    def test_gold_and_blue_bars_and_wrong_left_edge(self):
        frame = gold_background(126)
        gold = read_star_bar(frame, [429, 168, 420, 212])
        self.assertEqual((gold['stars_lit'], gold['star_slots']), (6, 6))
        for shift in (-18, 18):
            with self.subTest(shift=shift):
                wrong = read_star_bar(frame, [429 + shift, 168, 420, 212])
                self.assertFalse(wrong['complete'])
        blue = read_star_bar(saved_frame(RUN_X, 34),
                             [1077, 168, 420, 212])
        self.assertEqual((blue['stars_lit'], blue['star_slots']), (3, 5))

    def test_last_star_occlusion_is_not_a_shorter_bar(self):
        frame = gold_background(126).copy()
        frame[174:192, 520:538] = (20, 20, 20)
        row = read_star_bar(frame, [429, 168, 420, 212])
        self.assertFalse(row['complete'])
        self.assertIsNone(row['star_slots'])

    def test_yellow_rectangles_are_not_stars(self):
        frame = gold_background(13).copy()
        left, top = 865, 168
        bg = np.median(frame[top+26:top+30, left+4:left+127], axis=0).astype(np.uint8)
        frame[top+5:top+24, left+4:left+127] = bg
        for index in range(4):
            x = left + 15 + 18 * index
            frame[top+10:top+22, x-5:x+5] = (40, 230, 255)
        row = read_star_bar(frame, [left, top, 420, 212])
        self.assertFalse(row['complete'])
        self.assertIsNone(row['star_slots'])

    def test_yellow_circles_are_not_stars(self):
        frame = gold_background(13).copy()
        left, top = 865, 168
        bg = np.median(frame[top+26:top+30, left+4:left+127], axis=0).astype(np.uint8)
        frame[top+5:top+24, left+4:left+127] = bg
        for index in range(4):
            cv2.circle(frame, (left+15+18*index, top+16), 7, (40, 230, 255), -1)
        row = read_star_bar(frame, [left, top, 420, 212])
        self.assertFalse(row['complete'])
        self.assertIsNone(row['star_slots'])

    def test_bad_card_is_unknown(self):
        row = read_star_bar(None, None)
        self.assertEqual(row['reason'], 'invalid_input')


def observation(capture, digest, *, lit=5, slots=6, account='account', scope='garage',
                vehicle='car_1', run='run_1'):
    return {'complete': True, 'stars_lit': lit, 'star_slots': slots,
            'vehicle_id': vehicle, 'account_key': account, 'evidence_scope': scope,
            'source_run': run, 'source_capture': capture, 'image_sha256': digest}


class AggregationTests(unittest.TestCase):
    def test_independent_agreement_and_raw_conflict(self):
        a = observation(1, 'a' * 64)
        b = observation(2, 'b' * 64)
        self.assertEqual(aggregate_observations([a, b])['status'], 'offline_consistent')
        self.assertEqual(aggregate_observations([a, {**b, 'star_slots': 5}])['status'], 'conflict')

    def test_binding_and_provenance_must_be_independent(self):
        a = observation(1, 'a' * 64)
        self.assertEqual(aggregate_observations([a, {**a}])['status'], 'unknown')
        self.assertEqual(aggregate_observations([a, observation(2, 'a' * 64)])['status'], 'unknown')
        self.assertEqual(aggregate_observations([a, observation(2, 'b' * 64, account='other')])['status'], 'conflict')
        self.assertEqual(aggregate_observations([a, observation(2, 'b' * 64, scope='other')])['status'], 'conflict')
        self.assertEqual(aggregate_observations([a, observation(2, 'b' * 64, vehicle='car_2')])['status'], 'conflict')
        self.assertEqual(aggregate_observations([a, observation(1, 'b' * 64)])['status'], 'conflict')
        self.assertEqual(aggregate_observations([a, observation(2, 'z' * 64)])['status'], 'unknown')
        self.assertEqual(aggregate_observations([a, observation(2, 'b' * 64, account=None)])['status'], 'conflict')
        self.assertEqual(aggregate_observations([a, observation(2, 'b' * 64),
                                                 observation(3, None)])['status'], 'unknown')
        self.assertEqual(aggregate_observations([a, observation(2, 'b' * 64),
                                                 observation(3, 'c' * 64, lit=True)])['status'], 'unknown')
        self.assertEqual(aggregate_observations([observation(1, 'a' * 64, run=' '),
                                                 observation(2, 'b' * 64, run=' ')])['status'], 'unknown')


if __name__ == '__main__':
    unittest.main()
