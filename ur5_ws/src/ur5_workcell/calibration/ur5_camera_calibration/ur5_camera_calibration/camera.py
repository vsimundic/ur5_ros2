"""Receive paired color images and camera information and read robot TF."""

from __future__ import annotations

from dataclasses import dataclass
from time import monotonic

import cv2
from cv_bridge import CvBridge, CvBridgeError
import numpy as np
from rclpy.node import Node
from rclpy.qos import DurabilityPolicy, QoSProfile, qos_profile_sensor_data
from rclpy.time import Time
from scipy.spatial.transform import Rotation
from sensor_msgs.msg import CameraInfo, Image, JointState
from std_msgs.msg import String
from tf2_ros import Buffer, TransformException, TransformListener

from .calibration import View, transform
from .capture import CameraProfile
from .kinematics import ToolKinematics
from .vision import MarkerDetector


FRAME_TIMEOUT = 1.0
MAX_PAIR_AGE = 0.3


@dataclass
class Frame:
    stamp: Time
    received: float
    image: np.ndarray
    corners: dict
    centers: dict
    profile: CameraProfile
    view: View | None = None
    stationary: bool = False


class CameraNode(Node):
    def __init__(self, settings):
        super().__init__('ur5_camera_calibration')
        self.settings = settings
        self.bridge = CvBridge()
        self.detector = MarkerDetector(settings['marker_ids'], settings['marker_size_mm'] / 1000)
        self.buffer = Buffer(node=self)
        self.listener = TransformListener(self.buffer, self)
        self.images, self.infos = {}, {}
        self.last_image_at = None
        self.last_pair_stamp = 0
        self.frame = None
        self.profile = None
        self.generation = 0
        self.stationary_capture = False
        self.status = 'Waiting for camera'
        self.create_subscription(Image, settings['image_topic'], self._image, qos_profile_sensor_data)
        self.create_subscription(
            CameraInfo, settings['camera_info_topic'], self._info, qos_profile_sensor_data,
        )

        self.kinematics = None
        self.joint_pose = None
        self.kinematics_status = 'Waiting for the calibrated robot description'
        self.create_subscription(
            String, '/robot_description', self._description,
            QoSProfile(depth=1, durability=DurabilityPolicy.TRANSIENT_LOCAL),
        )
        self.create_subscription(JointState, '/joint_states', self._joints, qos_profile_sensor_data)

    def _description(self, message):
        self.joint_pose = None
        try:
            self.kinematics = ToolKinematics(
                message.data, self.settings['base_frame'], self.settings['tool_frame'],
            )
        except ValueError as error:
            self.kinematics = None
            self.kinematics_status = str(error)

    def _joints(self, message):
        if self.kinematics is None:
            return
        positions = dict(zip(message.name, message.position))
        if self.kinematics.names <= positions.keys():
            self.joint_pose = (Time.from_msg(message.header.stamp), positions)

    def stationary_pose(self):
        if self.kinematics is None:
            raise ValueError(self.kinematics_status)
        if self.joint_pose is not None:
            stamp, positions = self.joint_pose
            age = self.get_clock().now().nanoseconds - stamp.nanoseconds
            if 0 <= age <= 500_000_000:
                return self.kinematics.pose(positions)
        raise ValueError('Waiting for fresh UR arm joint states')

    @staticmethod
    def _remember(messages, stamp, item):
        messages[stamp] = item
        if len(messages) > 12:
            del messages[next(iter(messages))]

    def _image(self, image):
        now = monotonic()
        if self.last_image_at is not None and now - self.last_image_at > FRAME_TIMEOUT:
            self._reset_stream()
        stamp = Time.from_msg(image.header.stamp)
        age = self.get_clock().now().nanoseconds - stamp.nanoseconds
        if stamp.nanoseconds == 0 or (
            not self.stationary_capture and not -100_000_000 <= age <= 1_000_000_000
        ):
            return
        if self.stationary_capture and stamp.nanoseconds < self.last_pair_stamp - 300_000_000:
            self._reset_stream()
        self.last_image_at = now
        self._remember(self.images, stamp.nanoseconds, (image, now))

    def _info(self, info):
        stamp = Time.from_msg(info.header.stamp)
        self._remember(self.infos, stamp.nanoseconds, info)

    def set_stationary_capture(self, enabled):
        self.stationary_capture = enabled
        self._reset_stream()

    def _reset_stream(self):
        self.images.clear()
        self.infos.clear()
        self.frame = None
        self.last_pair_stamp = 0
        self.last_image_at = None
        self.generation += 1

    def _new_frame(self, now):
        common_stamps = self.images.keys() & self.infos.keys()
        if not common_stamps:
            return
        stamp_ns = max(common_stamps)
        image, received = self.images[stamp_ns]
        info = self.infos[stamp_ns]
        self.images = {key: value for key, value in self.images.items() if key > stamp_ns}
        self.infos = {key: value for key, value in self.infos.items() if key > stamp_ns}
        if stamp_ns <= self.last_pair_stamp or now - received > MAX_PAIR_AGE:
            return
        self.last_pair_stamp = stamp_ns

        profile = CameraProfile(
            info.header.frame_id, (info.width, info.height), info.distortion_model,
            tuple(info.k), tuple(info.d),
        )
        self.frame = None
        if info.header.frame_id != image.header.frame_id or profile.size != (image.width, image.height):
            self.status = 'Image and CameraInfo frame or dimensions differ'
            return
        if self.profile:
            changed = profile.changes_from(self.profile)
            if changed:
                self.status = f'Camera settings changed ({changed}). Restore the original settings.'
                return
        if profile.frame != self.settings['optical_frame']:
            self.status = f'Expected {self.settings["optical_frame"]}, received {profile.frame}'
            return
        if (
            info.distortion_model not in ('', 'plumb_bob', 'rational_polynomial')
            or (not info.distortion_model and any(info.d))
        ):
            self.status = f'Unsupported distortion model: {info.distortion_model or "unspecified"}'
            return
        if not np.isfinite([*info.k, *info.d]).all() or min(info.k[0], info.k[4]) <= 0:
            self.status = 'CameraInfo has no usable intrinsics'
            return

        try:
            pixels = self.bridge.imgmsg_to_cv2(image, desired_encoding='bgr8')
            corners, centers = self.detector.detect(
                pixels, np.asarray(info.k).reshape(3, 3), np.asarray(info.d),
            )
            overlay = self.detector.draw(pixels.copy(), corners)
        except (CvBridgeError, cv2.error, ValueError) as error:
            self.status = f'Cannot read camera frame: {error}'
            return

        stamp = Time.from_msg(image.header.stamp)
        self.frame = Frame(stamp, received, overlay, corners, centers, profile)

    def poll(self):
        """Return the newest frame and its stamped TF when available."""
        now = monotonic()
        if self.last_image_at is None:
            return None
        if now - self.last_image_at > FRAME_TIMEOUT:
            self._reset_stream()
            self.status = 'Camera disconnected'
            return None

        # Keep the pending frame while TF catches up. Replacing it on every
        # poll can leave every attempted timestamp ahead of the TF buffer.
        if (
            not self.stationary_capture and self.frame and self.frame.view is None
            and now - self.frame.received <= MAX_PAIR_AGE
        ):
            self._attach_pose()
            return self.frame
        self._new_frame(now)
        if self.frame is None:
            if self.last_pair_stamp == 0 and self.status in (
                'Waiting for camera', 'Camera disconnected',
            ):
                self.status = 'Waiting for matching Image and CameraInfo'
            return None
        if now - self.frame.received > MAX_PAIR_AGE:
            self.frame = None
            self.status = 'Waiting for fresh camera data and matching TF'
            return None

        if self.stationary_capture:
            self.status = 'Stationary capture uses UR arm joint states'
        else:
            self._attach_pose()
        return self.frame

    def _attach_pose(self):
        if self.frame.view is not None:
            return True
        try:
            pose = self.robot_pose(self.frame.stamp)
        except (TransformException, ValueError) as error:
            self.status = f'Waiting for {self.settings["tool_frame"]} TF at the image timestamp: {error}'
            return False
        self.frame.view = View(pose, self.frame.centers)
        self.status = 'Camera ready'
        return True

    def robot_pose(self, stamp=None):
        target, source = self.settings['base_frame'], self.settings['tool_frame']
        result = self.buffer.lookup_transform(target, source, stamp or Time())
        if stamp is None:
            age = self.get_clock().now().nanoseconds - Time.from_msg(result.header.stamp).nanoseconds
            if not -100_000_000 <= age <= 500_000_000:
                raise TransformException('The latest robot pose is stale.')
        return self._matrix(result)

    def body_from_optical(self):
        body, optical = self.settings['camera_link_frame'], self.settings['optical_frame']
        if body == optical:
            return np.eye(4)
        return self._matrix(self.buffer.lookup_transform(body, optical, Time()))

    @staticmethod
    def _matrix(message):
        p, q = message.transform.translation, message.transform.rotation
        return transform(Rotation.from_quat([q.x, q.y, q.z, q.w]).as_matrix(), [p.x, p.y, p.z])
