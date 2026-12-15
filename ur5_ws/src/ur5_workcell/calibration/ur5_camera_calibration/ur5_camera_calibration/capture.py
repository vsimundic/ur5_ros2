"""Automatic capture requires a new, stationary view with steady detections."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from scipy.spatial.transform import Rotation


@dataclass(frozen=True)
class CameraProfile:
    frame: str
    size: tuple[int, int]
    distortion_model: str
    intrinsics: tuple[float, ...]
    distortion: tuple[float, ...]

    def changes_from(self, previous):
        return ', '.join(
            label for label, changed in (
                ('optical frame', self.frame != previous.frame),
                ('resolution', self.size != previous.size),
                ('distortion model', self.distortion_model != previous.distortion_model),
                ('intrinsics', self.intrinsics != previous.intrinsics),
                ('distortion coefficients', self.distortion != previous.distortion),
            ) if changed
        )


def pose_change(first, second):
    distance = np.linalg.norm(first[:3, 3] - second[:3, 3])
    relative_rotation = first[:3, :3].T @ second[:3, :3]
    angle = Rotation.from_matrix(relative_rotation).magnitude()
    return distance, np.rad2deg(angle)


class CaptureGate:
    def __init__(self, hold_seconds, new_view_distance, new_view_angle):
        self.hold_seconds = hold_seconds
        self.new_view_distance = new_view_distance
        self.new_view_angle = new_view_angle
        self.reset()

    def reset(self):
        self.anchor = None

    def observe(self, now, pose, corners, previous_poses):
        if not corners:
            self.reset()
            return 0.0, 'Waiting for calibration markers'

        for previous in previous_poses:
            distance, angle = pose_change(previous, pose)
            if distance < self.new_view_distance and angle < self.new_view_angle:
                self.reset()
                return 0.0, 'Move to a new viewpoint'

        if self.anchor is None:
            self.anchor = (now, pose, corners)
            return 0.0, 'Hold still'

        start, start_pose, start_corners = self.anchor
        distance, angle = pose_change(start_pose, pose)
        if distance > 0.002 or angle > 0.5:
            self.anchor = (now, pose, corners)
            return 0.0, 'Arm moving'
        if corners.keys() != start_corners.keys() or any(
            np.linalg.norm(corners[key] - start_corners[key], axis=1).max() > 2.0
            for key in corners
        ):
            self.anchor = (now, pose, corners)
            return 0.0, 'Marker detection unstable'

        progress = min(1.0, (now - start) / self.hold_seconds)
        if progress == 1.0:
            self.reset()
        return progress, 'Hold still'
