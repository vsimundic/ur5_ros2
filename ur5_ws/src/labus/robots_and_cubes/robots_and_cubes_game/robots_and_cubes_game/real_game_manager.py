"""Start the game and measured calibration services for the real workcell."""

from pathlib import Path
from time import monotonic

import rclpy
from rclpy.executors import ExternalShutdownException
from rclpy.node import Node
from robots_and_cubes_calibration.ros_node import CalibrationServices
from robots_and_cubes_config import load_robot_commissioning, load_user_settings
from robots_and_cubes_interfaces.msg import PickupCheckStatus
from std_msgs.msg import String

from .checkpoint import RoundCheckpoint
from .contracts import (
    configuration_revision, ExecutionErrorCode, ExecutionOutcome, ExecutionResult,
    REAL_ACTION_NAME, REAL_EXECUTOR_STATUS_TOPIC,
)
from .event_log import JsonlEventLogger
from .manual_gripper import ManualGripper
from .pick_place_targets import resolve_destination
from .pickup_cells import checked_cells, excluded_rows, load_pickup_check, PICKUP_CHECK_FILE
from .pickup_cells import PICKUP_CHECK_TOPIC, pickup_key
from .ros_game_manager import RosGameManagerNode
from .state_machine import GameState


class RealGameNode(RosGameManagerNode):
    """Own the game and calibration lifecycle on a single ROS executor thread."""

    def __init__(
        self, settings, commissioning, runtime_dir: Path, commissioning_path: Path,
    ) -> None:
        """Attach real preflight and calibration services to the saved game."""
        revision = configuration_revision(settings, commissioning)
        super().__init__(
            settings, configuration_revision=revision, preflight=self._preflight,
            event_writer=JsonlEventLogger(runtime_dir / 'events.jsonl').write,
            checkpoint=RoundCheckpoint(runtime_dir / 'active_round.yaml'),
            active_calibration=self._calibration_id, action_name=REAL_ACTION_NAME,
        )
        self._commissioning = commissioning
        self._commissioning_path = commissioning_path
        self._settings = settings
        self._revision = revision
        self._pickup_check_path = runtime_dir / PICKUP_CHECK_FILE
        self._christmas_heights = (
            self.declare_parameter('christmas_body_height_m', 0.050).value,
            self.declare_parameter('christmas_top_height_m', 0.0525).value,
        )
        self._calibration = CalibrationServices(
            self, settings, commissioning, runtime_dir, revision,
            self._manager.start_calibration, self._manager.finish_calibration,
            lambda: self._manager.machine.state is GameState.IDLE,
            lambda: self._manager.machine.state is GameState.CALIBRATION,
            pickup_check_status=self._pickup_check_status,
        )
        self._manual_gripper = ManualGripper(
            self, commissioning.gripper, self._gripper_block_reason,
        )
        self._executor_status = None
        self._scan_status = None
        self.create_subscription(String, REAL_EXECUTOR_STATUS_TOPIC, self._on_executor_status, 1)
        self.create_subscription(PickupCheckStatus, PICKUP_CHECK_TOPIC, self._on_scan_status, 1)

    def _on_executor_status(self, message):
        self._executor_status = (monotonic(), message.data)

    def _on_scan_status(self, message):
        self._scan_status = (monotonic(), message)

    def _gripper_block_reason(self) -> str:
        snapshot = self._manager.snapshot()
        if snapshot.game_flow_ready or self._manager.machine.state in (
            GameState.ROUND_PREFLIGHT, GameState.EXECUTING_SELECTION,
        ):
            return 'Finish or pause the round before using the manual gripper controls.'
        if snapshot.operation_state == 'reconciliation_required':
            return 'Resolve the interrupted robot operation before using the manual gripper.'
        return ''

    def _calibration_id(self) -> str:
        value = self._calibration.adapter.calibration.accepted
        return value.calibration_id if value else ''

    def _pickup_cells_provider(self, christmas: bool):
        return lambda: self._allowed_pickups(christmas)

    def _pickup_scope(self):
        adapter = self._calibration.adapter
        status = adapter.get_calibration_status()
        if not status.active_valid:
            raise ValueError(status.reason or 'Accept the board calibration before generating.')
        calibration_id = self._calibration_id()
        positions = adapter.teaching.accepted
        if not any(name in positions for name in ('safe', 'home')):
            raise ValueError('Teach a clearance or home position to check robot pickup paths.')
        resolve_destination(positions, 'green_reward', 0)
        resolve_destination(positions, 'red_drop', 0)
        rows = excluded_rows(self._commissioning_path, calibration_id, self._settings.board.rows)
        return pickup_key(self._revision, calibration_id, positions, rows, self._christmas_heights)

    def _pickup_check_status(self):
        status = PickupCheckStatus
        if not self._calibration.adapter.get_calibration_status().active_valid:
            return status()
        try:
            key = self._pickup_scope()
        except ValueError as error:
            return status(state=status.ERROR, detail=str(error))
        return self._pickup_status_for(key, load_pickup_check(self._pickup_check_path, key))

    def _pickup_status_for(self, key, saved):
        status = PickupCheckStatus
        progress = None
        if self._scan_status is not None and monotonic() - self._scan_status[0] <= 2.0:
            reported = self._scan_status[1]
            if reported.key in ('', key):
                progress = reported
        if progress is not None and progress.state == status.CHECKING:
            return progress
        if saved is not None:
            if saved.get('error'):
                return status(state=status.ERROR, detail=saved['error'])
            return status(state=status.READY)
        if not self._motion_client.server_is_ready():
            return status(state=status.ERROR, detail='The pick-and-place executor is offline.')
        return progress or status(state=status.WAITING)

    def _allowed_pickups(self, christmas: bool):
        key = self._pickup_scope()
        saved = load_pickup_check(self._pickup_check_path, key)
        if saved is None:
            status = self._pickup_status_for(key, saved)
            if status.detail:
                raise ValueError(status.detail)
        return checked_cells(saved, christmas)

    def _preflight(self) -> tuple[bool, str]:
        if self._manual_gripper.busy:
            return False, 'Wait for the manual gripper command to finish, then check setup again.'
        status = self._calibration.adapter.get_calibration_status()
        if not status.active_valid:
            return False, status.reason or 'Board calibration is missing. Open Recalibrate.'
        if not self._commissioning.real_execution_ready:
            motion, gripper = self._commissioning.motion, self._commissioning.gripper
            required = {
                'motion.primary_pipeline': motion.primary_pipeline,
                'motion.allowed_joint_ranges_rad': motion.allowed_joint_ranges_rad,
                'motion.maximum_joint_excursion_rad': motion.maximum_joint_excursion_rad,
                'motion.default_grasp_yaw_deg': motion.default_grasp_yaw_deg,
                'gripper.open_position_m': gripper.open_position_m,
                'gripper.cube_close_position_m': gripper.cube_close_position_m,
                'gripper.cube_effort_n': gripper.cube_effort_n,
            }
            missing = ', '.join(name for name, value in required.items() if value is None)
            return False, (
                'Motion and gripper commissioning is incomplete. '
                f'Check robot_commissioning.yaml for {missing}.'
            )
        if not self._motion_client.server_is_ready():
            return False, (
                'The real pick-and-place executor is offline. Check the executor and ROS graph '
                f'for {REAL_ACTION_NAME}.'
            )
        if self._executor_status is None or monotonic() - self._executor_status[0] > 1.0:
            return False, 'No recent status from the real pick-and-place executor. Check its logs.'
        if self._executor_status[1]:
            return False, self._executor_status[1]
        teaching = self._calibration.adapter.teaching
        correct_destination = (
            teaching.beginner_correct_destination if self._manager.snapshot().mode == 'beginner'
            else 'green_reward'
        )
        try:
            resolve_destination(teaching.accepted, correct_destination, 0)
            resolve_destination(teaching.accepted, 'red_drop', 0)
            round_data = self._manager.machine.round
            if round_data is not None:
                allowed = self._allowed_pickups(round_data.christmas)
                for cube in round_data.cubes:
                    if (cube.cube_id not in self._manager.machine.removed_cubes
                            and cube.cell not in allowed):
                        return False, (
                            f'Column {cube.cell.column + 1}, row {cube.cell.row + 1} is excluded '
                            'from robot pickups. End this round and generate a new layout.'
                        )
        except ValueError as error:
            return False, str(error)
        return True, ''

    def _dispatch_operation(self, operation) -> None:
        """Recheck commissioning and action availability at the point of dispatch."""
        ready, error = self._preflight()
        if not ready:
            self._manager.handle_execution_result(ExecutionResult(
                operation.operation_id, ExecutionOutcome.FAILED,
                ExecutionErrorCode.INVALID_STATE, error,
            ))
            return
        super()._dispatch_operation(operation)


def main() -> None:
    """Load real workcell settings and serve the game without launching hardware."""
    rclpy.init()
    bootstrap = Node('robots_and_cubes_real_game_configuration')
    try:
        settings = bootstrap.declare_parameter('user_settings_path', '').value
        commissioning = bootstrap.declare_parameter('robot_commissioning_path', '').value
        runtime_dir = bootstrap.declare_parameter('runtime_data_dir', '').value
    finally:
        bootstrap.destroy_node()

    node = None
    try:
        if not all((settings, commissioning, runtime_dir)):
            raise ValueError('Supply the game settings, commissioning file and runtime directory.')
        node = RealGameNode(
            load_user_settings(settings), load_robot_commissioning(commissioning),
            Path(runtime_dir), Path(commissioning),
        )
        rclpy.spin(node)
    except (KeyboardInterrupt, ExternalShutdownException):
        pass
    finally:
        if node is not None:
            node.destroy_node()
        rclpy.try_shutdown()
