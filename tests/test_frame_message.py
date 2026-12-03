"""
build_frame_message 单元测试（验收 10.4）。

跑法：python -m unittest tests.test_frame_message -v
不依赖 torch/ffmpeg，只测映射逻辑。
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vp.streaming.frame_message import build_frame_message, build_reset_message  # noqa: E402


def legacy_item(track_id=17, cls_index=3, r_location=('12.4', '-8.7'), with_geo=True):
    item = {
        'id': str(track_id),
        'class': str(cls_index + 1),
        'class_name': 'car',
        'conf': '0.87',
        'p_location_xy': ['412.0', '744.0'],
        'p_size': '16128.0',
        'p_w': '168.0',
        'p_h': '96.0',
        'p_box': [412.0, 336.0, 168.0, 96.0],
        'r_location_xy': list(r_location),
        'loc': '1',
        'velocity': 12.345,
        'Pose': 'Stand',
        'plate': '鄂A12345',
    }
    if with_geo:
        item['geo'] = {'lat': 30.512345, 'lon': 114.312345, 'alt_m': 50.2,
                       'h_acc_m': 1.8, 'v_acc_m': 0.5}
    return item


class BuildFrameMessageTest(unittest.TestCase):
    def _build(self, items, seen=None, frame_id=7):
        return build_frame_message(
            job_id='job-1',
            generation='session-1',
            frame_id=frame_id,
            captured_at='2026-12-03T14:03:12.503121+08:00',
            fps=30,
            measured_fps=24.8,
            speed=3.0,
            avg_speed=12.4,
            items_info=items,
            seen_tracks=set() if seen is None else seen,
            img_height=1080,
        )

    def test_three_items_types(self):
        msg = self._build([legacy_item(1, 3), legacy_item(2, 5), legacy_item(3, 0)])
        self.assertEqual(len(msg['items']), 3)
        first = msg['items'][0]
        self.assertIsInstance(first['conf'], float)
        self.assertEqual(first['class_id'], 3)          # 旧 class=4 → class_id=3
        self.assertEqual(msg['items'][1]['class_id'], 5)
        self.assertEqual(msg['items'][2]['class_id'], 0)
        self.assertEqual(first['track_id'], 1)
        self.assertEqual(first['box'], [412.0, 336.0, 168.0, 96.0])
        self.assertEqual(msg['output_pts_us'], int(7 * 1000000 / 30))
        self.assertEqual(msg['schema'], 'v1')
        self.assertEqual(msg['type'], 'frame')

    def test_ground_xy_null(self):
        item = legacy_item(r_location=(None, None))
        msg = self._build([item])
        self.assertIsNone(msg['items'][0]['ground_xy'])

    def test_geo_missing_null(self):
        msg = self._build([legacy_item(with_geo=False)])
        self.assertIsNone(msg['items'][0]['geo'])

    def test_geo_kept(self):
        msg = self._build([legacy_item()])
        geo = msg['items'][0]['geo']
        self.assertAlmostEqual(geo['lat'], 30.512345)
        self.assertAlmostEqual(geo['h_acc_m'], 1.8)

    def test_empty_items(self):
        msg = self._build([])
        self.assertEqual(msg['items'], [])

    def test_new_then_tracked(self):
        seen = set()
        first = self._build([legacy_item(17)], seen=seen)
        second = self._build([legacy_item(17)], seen=seen)
        self.assertEqual(first['items'][0]['state'], 'new')
        self.assertEqual(second['items'][0]['state'], 'tracked')

    def test_box_fallback_without_p_box(self):
        item = legacy_item()
        item.pop('p_box')
        msg = self._build([item])
        # p_location_xy 的 y 是翻转过的：1080 - 744 = 336
        self.assertEqual(msg['items'][0]['box'], [412.0, 336.0, 168.0, 96.0])

    def test_velocity_rounded(self):
        msg = self._build([legacy_item()])
        self.assertAlmostEqual(msg['items'][0]['velocity'], 12.35, places=2)

    def test_reset_message(self):
        msg = build_reset_message(job_id='job-1', generation='session-2',
                                  reason='resolution_change')
        self.assertEqual(msg, {'type': 'reset', 'job_id': 'job-1',
                               'generation': 'session-2',
                               'reason': 'resolution_change', 'frame_id': 0})


if __name__ == '__main__':
    unittest.main(verbosity=2)
