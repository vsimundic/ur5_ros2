"""ROS services for calibration and teaching using measured hardware state."""

from math import isfinite
from pathlib import Path

from geometry_msgs.msg import TransformStamped

from rclpy.qos import qos_profile_sensor_data
from rclpy.time import Time

from robots_and_cubes_interfaces.msg import CalibrationStatus, ErrorSummary, TaughtPositionInfo
from robots_and_cubes_interfaces.srv import (
    AcceptGridCalibration,
    AcceptTaughtPosition,
    CancelGridCalibration,
    CaptureCalibrationPoint,
    CaptureTaughtPosition,
    DeleteTaughtPosition,
    GetCalibrationStatus,
    ListTaughtPositions,
    SetCalibrationPenOffset,
    StartGridCalibration,
    ValidateGridCalibration,
)

from sensor_msgs.msg import JointState

from tf2_ros import Buffer, StaticTransformBroadcaster, TransformException, TransformListener

from .calibration_manager import CalibrationManager, CalibrationState, MeasuredToolPose
from .geometry import GridTransform
from .persistence import RuntimeDataError, load_calibration
from .revisions import geometry_revision, pen_transform_revision
from .ros_adapter import CalibrationRosAdapter
from .teaching_manager import ARM_JOINTS, MeasuredCartesianPose, MeasuredJointState
from .teaching_manager import TeachingManager


def _seconds(stamp) -> float:
    """Convert a ROS stamp without substituting a local receipt time."""
    return float(stamp.sec) + float(stamp.nanosec) / 1_000_000_000.0


def _rotation_matrix(quaternion) -> tuple[tuple[float, float, float], ...]:
    """Return the normalized rotation matrix for a geometry message quaternion."""
    x, y, z, w = quaternion.x, quaternion.y, quaternion.z, quaternion.w
    magnitude = (x * x + y * y + z * z + w * w) ** 0.5
    if not isfinite(magnitude) or magnitude == 0.0:
        raise ValueError('tool transform has a zero-length quaternion')
    x, y, z, w = x / magnitude, y / magnitude, z / magnitude, w / magnitude
    return (
        (1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)),
        (2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)),
        (2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)),
    )


def _matrix_quaternion(matrix) -> tuple[float, float, float, float]:
    """Convert the accepted right-handed rotation matrix to an XYZW quaternion."""
    m00, m01, m02 = matrix[0]
    m10, m11, m12 = matrix[1]
    m20, m21, m22 = matrix[2]
    trace = m00 + m11 + m22
    if trace > 0.0:
        scale = (trace + 1.0) ** 0.5 * 2.0
        return ((m21 - m12) / scale, (m02 - m20) / scale,
                (m10 - m01) / scale, 0.25 * scale)
    if m00 > m11 and m00 > m22:
        scale = (1.0 + m00 - m11 - m22) ** 0.5 * 2.0
        return (0.25 * scale, (m01 + m10) / scale,
                (m02 + m20) / scale, (m21 - m12) / scale)
    if m11 > m22:
        scale = (1.0 + m11 - m00 - m22) ** 0.5 * 2.0
        return ((m01 + m10) / scale, 0.25 * scale,
                (m12 + m21) / scale, (m02 - m20) / scale)
    scale = (1.0 + m22 - m00 - m11) ** 0.5 * 2.0
    return ((m02 + m20) / scale, (m12 + m21) / scale,
            0.25 * scale, (m10 - m01) / scale)


class CalibrationServices:
    """Bind the existing workflows to one node and the game's idle state."""

    def __init__(
        self, node, settings, commissioning, runtime_dir: Path, configuration_revision: str,
        begin_calibration, finish_calibration, is_idle, is_calibrating, pickup_check_status=None,
    ) -> None:
        """Register measured-state providers and the existing commissioning services."""
        self._node = node
        self._begin = begin_calibration
        self._finish = finish_calibration
        self._is_idle = is_idle
        self._is_calibrating = is_calibrating
        self._pickup_check_status = pickup_check_status
        self._joint_state = None
        self._tf_buffer = Buffer(node=node)
        self._tf_listener = TransformListener(self._tf_buffer, node)
        self._broadcaster = StaticTransformBroadcaster(node)
        node.create_subscription(JointState, '/joint_states', self._on_joints,
                                 qos_profile_sensor_data)

        calibration = CalibrationManager(
            settings, commissioning.calibration_pen.tip_translation_m,
            geometry_revision(settings, commissioning), pen_transform_revision(commissioning),
            clock=self._now,
        )
        teaching = TeachingManager(
            configuration_revision, settings.calibration.maximum_taught_state_age_seconds,
            settings.teaching.beginner_correct_destination, clock=self._now,
        )
        self.adapter = CalibrationRosAdapter(
            calibration, teaching, self._measured_tool, self._measured_joints,
            self._measured_destination, self, runtime_dir / 'calibration.yaml',
            runtime_dir / 'taught_poses.yaml',
        )
        self._restore()
        for service, name, callback in (
            (GetCalibrationStatus, 'get_calibration_status', self._get_status),
            (StartGridCalibration, 'start_grid_calibration', self._start),
            (CaptureCalibrationPoint, 'capture_calibration_point', self._capture),
            (SetCalibrationPenOffset, 'set_calibration_pen_offset', self._set_pen_offset),
            (ValidateGridCalibration, 'validate_grid_calibration', self._validate),
            (AcceptGridCalibration, 'accept_grid_calibration', self._accept),
            (CancelGridCalibration, 'cancel_grid_calibration', self._cancel),
            (ListTaughtPositions, 'list_taught_positions', self._list_taught),
            (CaptureTaughtPosition, 'capture_taught_position', self._capture_taught),
            (AcceptTaughtPosition, 'accept_taught_position', self._accept_taught),
            (DeleteTaughtPosition, 'delete_taught_position', self._delete_taught),
        ):
            node.create_service(service, name, callback)

    def _restore(self) -> None:
        calibration = self.adapter.calibration
        path = self.adapter.calibration_path
        if not path.exists():
            calibration.invalidate('No saved board calibration. Open Recalibrate to capture it.')
        else:
            try:
                record = load_calibration(
                    path, calibration.geometry_revision, calibration.pen_transform_revision
                )
                status = calibration.restore(record)
                if status.active_valid:
                    self.publish_grid_transform(record.transform)
            except RuntimeDataError as error:
                calibration.invalidate(f'Could not load calibration: {error}')
        taught_path = self.adapter.taught_poses_path
        if taught_path.exists():
            try:
                self.adapter.teaching.load(taught_path)
            except RuntimeDataError as error:
                self._node.get_logger().error(f'Could not load taught positions: {error}')

    def _now(self) -> float:
        return self._node.get_clock().now().nanoseconds / 1e9

    def _on_joints(self, message: JointState) -> None:
        positions = dict(zip(message.name, message.position))
        if all(joint in positions and isfinite(positions[joint]) for joint in ARM_JOINTS):
            self._joint_state = MeasuredJointState(
                ARM_JOINTS, tuple(positions[joint] for joint in ARM_JOINTS),
                _seconds(message.header.stamp),
            )

    def _measured_joints(self) -> MeasuredJointState:
        if self._joint_state is None or self._joint_state.stamp_seconds <= 0:
            raise ValueError('No measured UR arm joint state. Check the robot driver.')
        if self._joint_state.stamp_seconds > self._now():
            raise ValueError('Joint state timestamp is in the future. Check the robot clock.')
        return self._joint_state

    def _tool_transform(self):
        try:
            message = self._tf_buffer.lookup_transform('base_link', 'tool0', Time())
        except TransformException as error:
            raise ValueError(
                f'No measured base_link to tool0 transform. Check the driver: {error}'
            ) from error
        stamp = _seconds(message.header.stamp)
        if stamp <= 0 or stamp > self._now():
            raise ValueError('Tool pose timestamp is invalid. Check the robot clock and TF.')
        translation = message.transform.translation
        if not all(isfinite(value) for value in (translation.x, translation.y, translation.z)):
            raise ValueError('Tool transform has a non-finite position. Check the driver TF.')
        return message.transform, stamp

    def _measured_tool(self) -> MeasuredToolPose:
        transform, stamp = self._tool_transform()
        return MeasuredToolPose(
            (transform.translation.x, transform.translation.y, transform.translation.z),
            _rotation_matrix(transform.rotation), stamp,
        )

    def _measured_destination(self) -> MeasuredCartesianPose:
        transform, stamp = self._tool_transform()
        translation, rotation = transform.translation, transform.rotation
        return MeasuredCartesianPose(
            'base_link', (translation.x, translation.y, translation.z),
            (rotation.x, rotation.y, rotation.z, rotation.w), stamp,
        )

    def publish_grid_transform(self, transform: GridTransform) -> None:
        """Publish the active calibration as the fixed workcell grid transform."""
        message = TransformStamped()
        message.header.stamp = self._node.get_clock().now().to_msg()
        message.header.frame_id = transform.parent_frame
        message.child_frame_id = transform.child_frame
        translation = message.transform.translation
        translation.x, translation.y, translation.z = transform.translation_m
        rotation = message.transform.rotation
        # The stored grid basis contains axes as rows, while a TF matrix uses columns.
        rotation.x, rotation.y, rotation.z, rotation.w = _matrix_quaternion(
            tuple(zip(*transform.rotation_matrix))
        )
        self._broadcaster.sendTransform(message)

    def _status(self) -> CalibrationStatus:
        value = self.adapter.get_calibration_status()
        message = CalibrationStatus()
        message.state = tuple(CalibrationState).index(value.state)
        message.active_valid = value.active_valid
        message.active_calibration_id = value.active_calibration_id or ''
        message.reason_code = value.reason or ''
        message.captured_points = list(value.captured_points)
        message.pen_offset_m = value.pen_offset_m
        if self._pickup_check_status is not None:
            message.pickup_check = self._pickup_check_status()
        return message

    def _get_status(self, _request, response):
        response.status = self._status()
        return response

    def _calibration(self, response, operation, *, start=False, close=False):
        try:
            if start:
                self._begin()
            elif not self._is_calibrating():
                raise ValueError('Open Recalibrate to start a calibration session.')
            operation()
            if close:
                self._finish()
            response.accepted = True
        except (RuntimeError, ValueError, OSError) as error:
            response.error.code = ErrorSummary.INVALID_STATE
            response.error.summary = str(error)
        response.status = self._status()
        return response

    def _start(self, request, response):
        return self._calibration(
            response, lambda: self.adapter.start_calibration(request.request_id), start=True,
        )

    def _capture(self, request, response):
        return self._calibration(response, lambda: self.adapter.capture_calibration_point(
            request.request_id, request.point_name
        ))

    def _set_pen_offset(self, request, response):
        x, y, z = request.pen_offset_m
        return self._calibration(response, lambda: self.adapter.set_pen_offset(
            request.request_id, (x, y, z)
        ))

    def _validate(self, request, response):
        return self._calibration(
            response, lambda: self.adapter.validate_calibration(request.request_id)
        )

    def _accept(self, request, response):
        return self._calibration(
            response, lambda: self.adapter.accept_calibration(request.request_id), close=True,
        )

    def _cancel(self, request, response):
        return self._calibration(
            response, lambda: self.adapter.cancel_calibration(request.request_id), close=True,
        )

    @staticmethod
    def _position(value, accepted=True) -> TaughtPositionInfo:
        message = TaughtPositionInfo()
        message.name = value.name
        message.kind = value.kind
        message.accepted = accepted
        message.frame_id = value.data.get('frame_id', '')
        message.destination_type = value.data.get('destination_type', '')
        message.configuration_revision = value.configuration_revision
        return message

    def _list_taught(self, _request, response):
        response.positions = [
            self._position(position) for position in self.adapter.list_taught_positions()
        ]
        return response

    def _teaching(self, response, operation, *, accepted=True):
        try:
            if not self._is_idle():
                raise ValueError('End the active round or calibration before editing positions.')
            value = operation()
            if hasattr(response, 'position'):
                response.position = self._position(value, accepted=accepted)
            response.accepted = True
        except (RuntimeError, ValueError, OSError) as error:
            response.error.code = ErrorSummary.INVALID_STATE
            response.error.summary = str(error)
        return response

    def _capture_taught(self, request, response):
        def capture():
            if request.kind == 'joint_state':
                return self.adapter.capture_taught_joint_position(request.request_id, request.name)
            if request.kind == 'cartesian_destination':
                return self.adapter.capture_taught_destination(
                    request.request_id, request.name, request.destination_type
                )
            raise ValueError('Choose a joint position or Cartesian destination.')
        return self._teaching(response, capture, accepted=False)

    def _accept_taught(self, request, response):
        return self._teaching(response, lambda: self.adapter.accept_taught_position(
            request.request_id, request.name
        ))

    def _delete_taught(self, request, response):
        return self._teaching(response, lambda: self.adapter.delete_taught_position(
            request.request_id, request.name
        ))
