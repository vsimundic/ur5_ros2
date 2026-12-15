"""ArUco detection and metric marker centers for the color optical frame."""

import cv2
import numpy as np


class MarkerDetector:
    def __init__(self, marker_ids, side_m):
        self.marker_ids = set(marker_ids)
        half = side_m / 2.0
        # IPPE_SQUARE expects upper left, upper right, lower right, lower left.
        self.object_points = np.array([
            [-half, half, 0], [half, half, 0], [half, -half, 0], [-half, -half, 0],
        ], dtype=np.float64)
        dictionary = cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_4X4_1000)
        if hasattr(cv2.aruco, 'ArucoDetector'):
            self.detect_markers = cv2.aruco.ArucoDetector(dictionary).detectMarkers
        else:
            self.detect_markers = lambda gray: cv2.aruco.detectMarkers(gray, dictionary)

    def detect(self, image, intrinsics, distortion):
        gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
        corners, ids, _ = self.detect_markers(gray)
        accepted_corners, centers = {}, {}
        if ids is None:
            return accepted_corners, centers

        ids = ids.ravel().tolist()
        for marker_id, points in zip(ids, corners):
            if marker_id not in self.marker_ids or ids.count(marker_id) > 1:
                continue
            points = points.reshape(4, 2)
            ok, _, center = cv2.solvePnP(
                self.object_points, points, intrinsics, distortion,
                flags=cv2.SOLVEPNP_IPPE_SQUARE,
            )
            if ok and np.isfinite(center).all() and center[2, 0] > 0:
                accepted_corners[marker_id] = points
                centers[marker_id] = center.ravel()
        return accepted_corners, centers

    @staticmethod
    def draw(image, corners):
        if corners:
            cv2.aruco.drawDetectedMarkers(
                image,
                [points.reshape(1, 4, 2) for points in corners.values()],
                np.asarray(list(corners), dtype=np.int32).reshape(-1, 1),
            )
        return image
