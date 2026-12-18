from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import numpy as np
from scipy.spatial.transform import Rotation
import yaml

from ur5_camera_calibration.calibration import View, inverse, review_error, solve, transform
from ur5_camera_calibration.capture import CameraProfile, CaptureGate
from ur5_camera_calibration.export import save_candidate


def synthetic_session(scale):
    rng = np.random.default_rng(42)
    tool_from_optical = transform(
        Rotation.from_rotvec([0.3, -0.5, 0.7]).as_matrix(), [0.09, 0.14, 0.085],
    )
    pen = np.array([0.002, -0.004, 0.308])
    centers = rng.uniform([-0.5, -0.3, 0.15], [0.2, 0.3, 0.35], size=(9, 3))
    touches = {
        index: transform(np.eye(3), center - pen)
        for index, center in enumerate(centers)
    }
    views = []
    for _ in range(20):
        base_from_tool = transform(
            Rotation.from_rotvec(rng.normal(0, 0.55, 3)).as_matrix(),
            rng.uniform(-0.2, 0.2, 3),
        )
        tool_from_base = inverse(base_from_tool)
        camera_points = {
            index: (
                tool_from_optical[:3, :3].T
                @ (tool_from_base[:3, :3] @ center + tool_from_base[:3, 3] - tool_from_optical[:3, 3])
            ) / scale
            for index, center in enumerate(centers)
        }
        views.append(View(base_from_tool, camera_points))
    return views, touches, tool_from_optical, pen


class CalibrationTest(unittest.TestCase):
    def test_solvers_recover_camera_and_pen(self):
        for method, scale in (('similarity', 0.98), ('rigid_svd', 1.0)):
            with self.subTest(method=method):
                views, touches, expected, pen = synthetic_session(scale)
                result = solve(views[:-1], touches, [0, 0, 0.31], method)
                np.testing.assert_allclose(result.tool_from_optical, expected, atol=1e-6)
                np.testing.assert_allclose(result.pen_in_tool, pen, atol=1e-6)
                self.assertAlmostEqual(result.scale, scale, places=6)
                if method == 'rigid_svd':
                    np.testing.assert_allclose(review_error(views[-1], 0, touches[0], result), 0, atol=1e-6)
                    shifted_touch = touches[0].copy()
                    shifted_touch[:3, 3] += [0.001, -0.002, 0.003]
                    np.testing.assert_allclose(
                        review_error(views[-1], 0, shifted_touch, result),
                        [-0.001, 0.002, -0.003], atol=1e-6,
                    )

    def test_rejects_missing_touches_and_one_wrist_orientation(self):
        views, touches, _, _ = synthetic_session(1)
        with self.assertRaisesRegex(ValueError, 'marker 0'):
            solve(views, {key: value for key, value in touches.items() if key != 0}, [0, 0, .31], 'similarity')
        for view in views:
            view.base_from_tool[:3, :3] = np.eye(3)
        with self.assertRaisesRegex(ValueError, 'wrist orientations'):
            solve(views, touches, [0, 0, .31], 'similarity')

    def test_candidate_uses_the_body_offset_and_keeps_existing_files(self):
        views, touches, _, _ = synthetic_session(1)
        solution = solve(views, touches, [0, 0, 0.31], 'rigid_svd')
        body_from_optical = transform(np.eye(3), [0.02, -0.01, 0])
        settings = {
            'tool_frame': 'tool0', 'optical_frame': 'optical', 'camera_link_frame': 'camera_link',
            'base_frame': 'base_link', 'solver': 'rigid_svd', 'marker_size_mm': 150.,
            'pen_offset_mm': [0., 0., 310.],
        }
        with TemporaryDirectory() as directory:
            candidate = Path(directory) / 'candidate.yaml'
            save_candidate(candidate, solution, settings, body_from_optical, {1: np.zeros(3)}, 20)
            data = yaml.safe_load(candidate.read_text())['camera_extrinsics']
            expected = solution.tool_from_optical @ inverse(body_from_optical)
            np.testing.assert_allclose(data['derived_tool0_to_camera_link']['xyz'], expected[:3, 3])
            self.assertEqual(set(data['review']), {'frame', 'markers'})
            with self.assertRaises(FileExistsError):
                save_candidate(candidate, solution, settings, None, {}, 20)
            self.assertEqual(yaml.safe_load(candidate.read_text())['camera_extrinsics'], data)


class CaptureTest(unittest.TestCase):
    def test_reconnect_resets_hold_and_preserves_duplicate_view_check(self):
        gate = CaptureGate(2.5, 0.025, 10.0)
        pose = np.eye(4)
        corners = {1: np.zeros((4, 2))}
        self.assertEqual(gate.observe(1.0, pose, corners, [])[0], 0)
        self.assertGreater(gate.observe(2.0, pose, corners, [])[0], 0)
        gate.reset()
        self.assertEqual(gate.observe(5.0, pose, corners, [])[0], 0)
        self.assertEqual(gate.observe(7.5, pose, corners, [])[0], 1)
        gate.reset()
        self.assertEqual(gate.observe(10.0, pose, corners, [pose]), (0, 'Move to a new viewpoint'))

    def test_movement_or_unstable_corners_restarts_hold(self):
        gate = CaptureGate(2.5, 0.025, 10.0)
        pose = np.eye(4)
        corners = {1: np.zeros((4, 2))}
        gate.observe(0.0, pose, corners, [])
        self.assertEqual(
            gate.observe(1.0, pose, {1: np.full((4, 2), 3.0)}, []),
            (0, 'Marker detection unstable'),
        )
        pose_moved = pose.copy()
        pose_moved[0, 3] = 0.003
        self.assertEqual(gate.observe(3.0, pose_moved, corners, []), (0, 'Arm moving'))

    def test_profile_changes_are_reported(self):
        original = CameraProfile('optical', (640, 480), 'plumb_bob', (1,), (0,))
        restored = CameraProfile('optical', (640, 480), 'plumb_bob', (1,), (0,))
        changed = CameraProfile('optical', (1280, 960), 'plumb_bob', (2,), (0,))
        self.assertEqual(restored.changes_from(original), '')
        self.assertEqual(changed.changes_from(original), 'resolution, intrinsics')
