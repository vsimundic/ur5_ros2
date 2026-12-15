"""Numerical camera and pen calibration, independent of ROS and Qt."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from scipy.spatial.transform import Rotation


@dataclass
class View:
    base_from_tool: np.ndarray
    marker_centers: dict[int, np.ndarray]


@dataclass
class Solution:
    tool_from_optical: np.ndarray
    pen_in_tool: np.ndarray
    scale: float
    raw_similarity: np.ndarray | None


def transform(rotation, translation):
    matrix = np.eye(4)
    matrix[:3, :3] = rotation
    matrix[:3, 3] = translation
    return matrix


def inverse(matrix):
    rotation = matrix[:3, :3].T
    return transform(rotation, -rotation @ matrix[:3, 3])


def _horn_rotation(covariance):
    # Horn's symmetric quaternion system, expressed with its scalar first.
    skew = np.array([
        covariance[1, 2] - covariance[2, 1],
        covariance[2, 0] - covariance[0, 2],
        covariance[0, 1] - covariance[1, 0],
    ])
    trace = np.trace(covariance)
    system = np.empty((4, 4))
    system[0, 0] = trace
    system[0, 1:] = system[1:, 0] = skew
    system[1:, 1:] = covariance + covariance.T - trace * np.eye(3)
    _, vectors = np.linalg.eigh(system)
    quaternion = vectors[:, -1]
    return Rotation.from_quat(np.roll(quaternion, -1)).as_matrix().T


def _fit(camera_points, tool_points, method):
    camera_mean = camera_points.mean(axis=0)
    tool_mean = tool_points.mean(axis=0)
    camera_centered = camera_points - camera_mean
    tool_centered = tool_points - tool_mean
    if np.linalg.matrix_rank(tool_centered) < 2:
        raise ValueError('Marker positions in the tool frame are collinear.')
    covariance = tool_centered.T @ camera_centered
    if method == 'similarity':
        rotation = _horn_rotation(covariance)
        scale = np.linalg.norm(tool_centered) / np.linalg.norm(camera_centered)
    else:
        u, _, vt = np.linalg.svd(covariance)
        rotation = u @ np.diag([1, 1, np.linalg.det(u @ vt)]) @ vt
        scale = 1.0
    return scale, rotation, tool_mean - scale * rotation @ camera_mean


def solve(views, touches, initial_pen, method):
    """Fit the camera pose and refine the measured pen offset."""
    if method not in ('similarity', 'rigid_svd'):
        raise ValueError(f'Unknown solver: {method}')
    if len(views) < 3:
        raise ValueError('Capture at least three different views.')

    camera_points = []
    touch_in_view = []
    for view in views:
        tool_from_base = inverse(view.base_from_tool)
        for marker_id, center in view.marker_centers.items():
            if marker_id not in touches:
                raise ValueError(f'Record a pen touch for marker {marker_id}.')
            camera_points.append(center)
            touch_in_view.append(tool_from_base @ touches[marker_id])
    camera_points = np.asarray(camera_points, dtype=float).reshape(-1, 3)
    if not np.isfinite(camera_points).all() or len(camera_points) < 3:
        raise ValueError('Capture at least three valid marker observations.')
    if np.linalg.matrix_rank(camera_points - camera_points.mean(axis=0)) < 2:
        raise ValueError('Marker positions in the camera frame are collinear.')

    touch_in_view = np.asarray(touch_in_view)
    touch_rotation = touch_in_view[:, :3, :3]
    touch_translation = touch_in_view[:, :3, 3]
    if np.linalg.matrix_rank(
        (touch_rotation - touch_rotation.mean(axis=0)).reshape(-1, 3)
    ) < 3:
        raise ValueError('Capture views with more varied wrist orientations.')

    pen = np.asarray(initial_pen, dtype=float)
    # The similarity solver alternates a similarity fit and a pen update 200 times.
    for _ in range(200 if method == 'similarity' else 2000):
        tool_points = touch_rotation @ pen + touch_translation
        scale, rotation, translation = _fit(camera_points, tool_points, method)
        predicted = scale * camera_points @ rotation.T + translation
        next_pen = (
            touch_rotation.transpose(0, 2, 1)
            @ (predicted - touch_translation)[..., None]
        )[..., 0].mean(axis=0)
        if method == 'rigid_svd' and np.linalg.norm(next_pen - pen) < 1e-8:
            pen = next_pen
            _, rotation, translation = _fit(
                camera_points, touch_rotation @ pen + touch_translation, method,
            )
            break
        pen = next_pen
    else:
        if method == 'rigid_svd':
            raise ValueError('Rigid SVD did not converge. Capture more varied wrist poses.')

    rigid = transform(rotation, translation)
    raw = transform(scale * rotation, translation) if method == 'similarity' else None
    return Solution(rigid, pen, float(scale), raw)


def review_error(view, marker_id, base_from_touch, solution):
    """Camera prediction minus the touched pen tip, in the base frame."""
    base_from_optical = view.base_from_tool @ solution.tool_from_optical
    predicted = base_from_optical[:3, :3] @ view.marker_centers[marker_id]
    predicted += base_from_optical[:3, 3]
    touched = base_from_touch[:3, :3] @ solution.pen_in_tool + base_from_touch[:3, 3]
    return predicted - touched
