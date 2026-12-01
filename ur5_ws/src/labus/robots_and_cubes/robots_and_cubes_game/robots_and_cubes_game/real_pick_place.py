"""Run one game pick-and-place operation through MoveIt and the Robotiq controller."""

from dataclasses import dataclass
from math import isfinite
from pathlib import Path
import signal
from threading import Event, Lock
from time import monotonic, sleep

from action_msgs.msg import GoalStatus
from control_msgs.action import GripperCommand
from moveit_msgs.action import ExecuteTrajectory, MoveGroup
from moveit_msgs.msg import MoveItErrorCodes
from moveit_msgs.srv import GetCartesianPath, GetPositionIK
import rclpy
from rclpy.action import ActionClient, ActionServer, CancelResponse, GoalResponse
from rclpy.callback_groups import MutuallyExclusiveCallbackGroup, ReentrantCallbackGroup
from rclpy.executors import MultiThreadedExecutor
from rclpy.node import Node
from rclpy.qos import DurabilityPolicy, qos_profile_sensor_data, QoSProfile
from rclpy.signals import SignalHandlerOptions
from robotiq_3f_interfaces.msg import Robotiq3FStatus
from robots_and_cubes_calibration.persistence import load_calibration, save_atomic
from robots_and_cubes_calibration.revisions import geometry_revision, pen_transform_revision
from robots_and_cubes_calibration.teaching_manager import ARM_JOINTS, TeachingManager
from robots_and_cubes_config import load_robot_commissioning, load_user_settings
from robots_and_cubes_interfaces.action import ExecutePickPlace
from robots_and_cubes_interfaces.msg import PickupCheckStatus
from sensor_msgs.msg import JointState
from std_msgs.msg import Bool, String

from .checkpoint import decode_round, RoundCheckpoint
from .contracts import (
    configuration_revision, ExecutionErrorCode, REAL_ACTION_NAME, REAL_EXECUTOR_STATUS_TOPIC,
    selection_destination,
)
from .models import GridCell
from .pick_place_motion import cartesian_request, ik_request, joint_endpoint, joints_match
from .pick_place_motion import transfer_goal
from .pick_place_targets import build_targets, resolve_destination
from .pickup_cells import checked_cells, excluded_rows, load_pickup_check, PICKUP_CHECK_FILE
from .pickup_cells import PICKUP_CHECK_TOPIC, pickup_key
from .state_machine import GameState, PhysicalProgress


STATE_AGE_SECONDS = 0.5


class MoveFailure(RuntimeError):
    """A failed stage with a game-facing diagnostic and result code."""

    def __init__(self, code: ExecutionErrorCode, message: str):
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class ArmMove:
    """Checked trajectory with its expected boundaries and operator-facing label."""

    trajectory: object
    start: dict
    end: dict
    label: str


class RealPickPlace(Node):
    """Own the real action endpoint and one operation at a time."""

    def __init__(self, stop: Event):
        super().__init__('robots_and_cubes_real_pick_place')
        self._stop = stop
        self._operation = Lock()
        self._last_operation_id = None
        self._unconfirmed = False
        self._progress = PhysicalProgress.NOT_STARTED
        self._joints = None
        self._gripper_status = None
        self._program_running = False

        paths = [self.declare_parameter(key, '').value for key in (
            'user_settings_path', 'robot_commissioning_path', 'runtime_data_dir',
        )]
        if not all(paths):
            raise ValueError('Supply the game settings, commissioning file and runtime directory.')
        self._settings = load_user_settings(paths[0])
        self._commissioning_path = Path(paths[1])
        self._commissioning = load_robot_commissioning(self._commissioning_path)
        self._runtime = Path(paths[2])
        self._checkpoint = RoundCheckpoint(self._runtime / 'active_round.yaml')
        self._check_path = self._runtime / PICKUP_CHECK_FILE
        self._revision = configuration_revision(self._settings, self._commissioning)
        self._ranges = {
            item.joint_name: (item.minimum_rad, item.maximum_rad)
            for item in self._commissioning.motion.allowed_joint_ranges_rad or ()
        }
        self._excursions = dict(self._commissioning.motion.maximum_joint_excursion_rad or ())
        self._christmas_body_m = self.declare_parameter('christmas_body_height_m', 0.050).value
        self._christmas_top_m = self.declare_parameter('christmas_top_height_m', 0.0525).value
        if not 0 < self._christmas_body_m <= self._christmas_top_m:
            raise ValueError('Check the Christmas cube body and total heights.')

        group = ReentrantCallbackGroup()
        self._planner = ActionClient(self, MoveGroup, '/move_action', callback_group=group)
        self._ik = self.create_client(GetPositionIK, '/compute_ik', callback_group=group)
        self._cartesian = self.create_client(
            GetCartesianPath, '/compute_cartesian_path', callback_group=group,
        )
        self._arm = ActionClient(
            self, ExecuteTrajectory, '/execute_trajectory', callback_group=group,
        )
        self._gripper = ActionClient(
            self, GripperCommand, self._commissioning.gripper.command_action, callback_group=group,
        )
        self.create_subscription(JointState, '/joint_states', self._on_joints,
                                 qos_profile_sensor_data)
        self.create_subscription(Robotiq3FStatus, self._commissioning.gripper.status_topic,
                                 self._on_gripper, 1)
        self.create_subscription(
            Bool, '/io_and_status_controller/robot_program_running', self._on_program,
            QoSProfile(depth=1, durability=DurabilityPolicy.TRANSIENT_LOCAL),
        )
        self._readiness = self.create_publisher(String, REAL_EXECUTOR_STATUS_TOPIC, 1)
        self._scan_publisher = self.create_publisher(PickupCheckStatus, PICKUP_CHECK_TOPIC, 1)
        self._scan_status = PickupCheckStatus(state=PickupCheckStatus.WAITING)
        self._scan_problem = ''
        self._scan_retry_at = 0.0
        self.create_timer(0.25, self._publish_readiness)
        self.create_timer(1.0, self._check_board, callback_group=MutuallyExclusiveCallbackGroup())
        self._server = ActionServer(
            self, ExecutePickPlace, REAL_ACTION_NAME, self._execute, goal_callback=self._accept,
            cancel_callback=lambda _handle: CancelResponse.ACCEPT, callback_group=group,
        )

    def _on_joints(self, message):
        values = dict(zip(message.name, message.position))
        if all(joint in values and isfinite(values[joint]) for joint in ARM_JOINTS):
            now = self.get_clock().now().nanoseconds / 1e9
            stamp = message.header.stamp.sec + message.header.stamp.nanosec / 1e9
            if 0 < stamp <= now and now - stamp <= STATE_AGE_SECONDS:
                self._joints = (monotonic(), {joint: values[joint] for joint in ARM_JOINTS})

    def _on_gripper(self, message):
        self._gripper_status = (monotonic(), message)

    def _on_program(self, message):
        self._program_running = message.data

    def _readiness_message(self):
        if self._unconfirmed:
            return ('A controller command did not finish cleanly. Verify the robot is stopped '
                    'and restart the game before retrying.')
        if not self._commissioning.real_execution_ready:
            return 'Complete motion and gripper commissioning before running the executor.'
        if set(self._ranges) != set(ARM_JOINTS) or set(self._excursions) != set(ARM_JOINTS):
            return 'Set a joint range and short-move limit for every UR arm joint.'
        if not self._planning_ready():
            return 'MoveIt planning is offline. Check move_group in the hardware launch.'
        if not self._arm.server_is_ready():
            return 'MoveIt trajectory execution is offline. Check the hardware launch.'
        if not self._program_running:
            return 'Start the External Control program on the UR pendant.'
        if self._joints is None or monotonic() - self._joints[0] > STATE_AGE_SECONDS:
            return 'No fresh arm joint positions. Check the UR driver and /joint_states.'
        if not self._gripper.server_is_ready():
            return 'The Robotiq gripper command action is offline. Check the gripper controller.'
        gripper_sample = self._gripper_status
        if gripper_sample is None or monotonic() - gripper_sample[0] > STATE_AGE_SECONDS:
            return 'No fresh Robotiq status. Check the gripper connection.'
        status = gripper_sample[1]
        if not status.connected or status.fault_status >= 0x09:
            return f'Robotiq unavailable (fault 0x{status.fault_status:02X}). {status.diagnostic}'
        if not status.activated or status.initialization_status != status.INITIALIZATION_READY:
            return 'Activate the gripper in the operator screen and wait for Ready.'
        return ''

    def _planning_ready(self):
        return (self._planner.server_is_ready() and self._ik.service_is_ready()
                and self._cartesian.service_is_ready())

    def _publish_readiness(self):
        self._readiness.publish(String(data=self._readiness_message()))
        self._scan_publisher.publish(self._scan_status)

    def _checked_setup(self):
        calibration = load_calibration(
            self._runtime / 'calibration.yaml',
            geometry_revision(self._settings, self._commissioning),
            pen_transform_revision(self._commissioning),
        )
        teaching = TeachingManager(
            self._revision, self._settings.calibration.maximum_taught_state_age_seconds,
            self._settings.teaching.beginner_correct_destination,
        )
        teaching.load(self._runtime / 'taught_poses.yaml')
        excluded = excluded_rows(
            self._commissioning_path, calibration.calibration_id, self._settings.board.rows,
        )
        key = pickup_key(self._revision, calibration.calibration_id, teaching.accepted, excluded,
                         (self._christmas_body_m, self._christmas_top_m))
        return calibration, teaching, excluded, key

    @staticmethod
    def _clearance(positions):
        pose = positions.get('safe') or positions.get('home')
        if pose is None:
            raise ValueError('Teach a clearance or home position to check robot pickup paths.')
        return dict(zip(pose.data['joint_names'], pose.data['joint_positions_rad']))

    def _targets(self, calibration, cell, christmas, destination):
        body = self._christmas_body_m if christmas else self._settings.cube.size_m.z
        top = self._christmas_top_m if christmas else body
        return build_targets(
            calibration.transform, self._commissioning.task_tcp,
            self._commissioning.motion.default_grasp_yaw_deg, cell.column, cell.row,
            self._settings.board.cell_size_m, body, top, destination.data,
        )

    def _check_board(self):
        if self._stop.is_set():
            return
        if not self._commissioning.real_execution_ready:
            self._scan_status = PickupCheckStatus(
                state=PickupCheckStatus.ERROR, detail='Complete motion and gripper commissioning.',
            )
            return
        if not self._planning_ready():
            self._scan_status = PickupCheckStatus(
                state=PickupCheckStatus.WAITING,
                detail='Waiting for MoveIt planning. Check move_group in the hardware launch.',
            )
            return
        acquired = False
        key = ''
        try:
            calibration, teaching, excluded, key = self._checked_setup()
            checked = load_pickup_check(self._check_path, key)
            if checked is not None and (
                max(len(checked['regular']), len(checked['christmas']))
                >= self._settings.game.cubes.total or monotonic() < self._scan_retry_at
            ):
                return
            acquired = self._operation.acquire(False)
            if not acquired:
                return
            data = {'key': key, 'calibration_id': calibration.calibration_id,
                    'regular': [], 'christmas': []}

            def report(completed, total):
                self._scan_status = PickupCheckStatus(
                    state=PickupCheckStatus.CHECKING, key=key, completed=completed, total=total,
                )

            report(0, 0)
            try:
                self._scan_cells(calibration, teaching.accepted, excluded, data, report)
            except (MoveFailure, ValueError, KeyError) as error:
                data['error'] = str(error)
            save_atomic(self._check_path, data)
            self._scan_status = PickupCheckStatus(state=PickupCheckStatus.WAITING)
            self._scan_retry_at = monotonic() + 15.0
            self._scan_problem = str(data.get('error', ''))
            self.get_logger().info(
                f"Pickup check complete, regular={len(data['regular'])}, "
                f"Christmas={len(data['christmas'])}. {self._scan_problem}"
            )
        except InterruptedError:
            pass
        except (ValueError, KeyError) as error:
            message = str(error)
            self._scan_status = PickupCheckStatus(
                state=PickupCheckStatus.ERROR, key=key, detail=message,
            )
            if message != self._scan_problem:
                self.get_logger().warning(f'Board pickup check is waiting for setup. {message}')
                self._scan_problem = message
        finally:
            if acquired:
                self._operation.release()

    def _scan_cells(self, calibration, positions, excluded, data, report):
        clearance = self._clearance(positions)
        reward = resolve_destination(positions, 'green_reward', 0)
        red = resolve_destination(positions, 'red_drop', 0)
        dropoffs = [reward, red]
        if red.data['destination_type'] == 'red_slot':
            dropoffs.extend(
                position for position in positions.values()
                if position.data.get('destination_type') == 'red_slot' and position != red
            )
        if self._settings.teaching.beginner_correct_destination != reward.name:
            dropoffs.append(resolve_destination(
                positions, self._settings.teaching.beginner_correct_destination, 0,
            ))
        cells = [GridCell(column, row) for row in range(self._settings.board.rows)
                 if row + 1 not in excluded for column in range(self._settings.board.columns)]
        total = len(dropoffs) + 2 * len(cells)
        completed = 0
        report(completed, total)
        destinations = []
        for destination in dropoffs:
            targets = self._targets(calibration, GridCell(0, 0), False, destination)
            _, _, retreat = self._plan_drop(None, clearance, targets, destination.name, clearance)
            destinations.append((destination.name, targets, retreat.end))
            completed += 1
            report(completed, total)
        for christmas, key in ((False, 'regular'), (True, 'christmas')):
            for cell in cells:
                self._check_stop(None)
                targets = self._targets(calibration, cell, christmas, reward)
                try:
                    _, _, lift = self._plan_source(None, clearance, targets, clearance)
                    for name, drop_targets, retreat_start in destinations:
                        self._plan_pickup(None, retreat_start, targets, clearance)
                        self._plan_delivery(None, lift.end, drop_targets, name, clearance)
                except MoveFailure as error:
                    self.get_logger().debug(
                        f'Cell {cell.column + 1},{cell.row + 1} excluded. {error}'
                    )
                else:
                    data[key].append([cell.column, cell.row])
                completed += 1
                report(completed, total)

    def _accept(self, request):
        if (self._stop.is_set() or not request.operation_id or not self._operation.acquire(False)):
            return GoalResponse.REJECT
        return GoalResponse.ACCEPT

    def _resolve(self, request):
        checkpoint = self._checkpoint.load()
        if (request.configuration_revision != self._revision
                or checkpoint.get('configuration_revision') != self._revision):
            raise ValueError('Motion settings changed. Restart the game and check the round.')
        if (checkpoint.get('state') != GameState.EXECUTING_SELECTION.value
                or checkpoint.get('pending_operation_id') != request.operation_id
                or checkpoint.get('pending_request_id') != request.request_id
                or checkpoint.get('pending_cube_id') != request.cube_id
                or request.operation_id == self._last_operation_id):
            raise ValueError('This cube move is already handled or no longer pending in the game.')
        game_round = decode_round(checkpoint['round'])
        cube = game_round.cube(request.cube_id)
        if (game_round.round_id != request.round_id
                or (cube.cell.column, cube.cell.row) != (request.grid_column, request.grid_row)
                or not 0 <= request.grid_column < self._settings.board.columns
                or not 0 <= request.grid_row < self._settings.board.rows):
            raise ValueError('The selected cell does not match the saved round.')
        if (request.destination_id, request.destination_policy) != selection_destination(
            self._settings, game_round, request.cube_id,
        ):
            raise ValueError('The drop-off does not match the pending selection.')

        calibration, teaching, _, key = self._checked_setup()
        if calibration.calibration_id != request.calibration_revision:
            raise ValueError('Board calibration changed. Check setup again.')
        allowed = checked_cells(load_pickup_check(self._check_path, key), game_round.christmas)
        if cube.cell not in allowed:
            raise ValueError('This cell is excluded from pickups. Generate a new round.')
        used_incorrect = sum(not game_round.is_correct(cube_id)
                             for cube_id in checkpoint['completed_selections'])
        destination = resolve_destination(
            teaching.accepted, request.destination_id, used_incorrect,
        )
        targets = self._targets(calibration, cube.cell, game_round.christmas, destination)
        clearance_joints = self._clearance(teaching.accepted)
        return targets, destination.name, clearance_joints

    def _execute(self, handle):
        request = handle.request
        self._progress = PhysicalProgress.NOT_STARTED
        result = ExecutePickPlace.Result()
        try:
            reason = self._readiness_message()
            if reason:
                raise MoveFailure(ExecutionErrorCode.INVALID_STATE, reason)
            try:
                targets, destination, clearance = self._resolve(request)
            except (ValueError, KeyError) as error:
                raise MoveFailure(ExecutionErrorCode.INVALID_STATE, str(error)) from error
            self._last_operation_id = request.operation_id
            self._run_move(handle, targets, destination, clearance)
        except (MoveFailure, InterruptedError) as error:
            canceled = handle.is_cancel_requested
            result.outcome = result.CANCELED if canceled else result.FAILED
            result.error.code = int(
                ExecutionErrorCode.RECONCILIATION_REQUIRED if self._unconfirmed else
                ExecutionErrorCode.CANCELED if canceled else
                error.code if isinstance(error, MoveFailure) else
                ExecutionErrorCode.EXECUTION_FAILED
            )
            result.error.summary = (f'Cube at column {request.grid_column + 1}, '
                                    f'row {request.grid_row + 1}. {error}')
            if canceled:
                handle.canceled()
            else:
                handle.abort()
        except Exception as error:
            self.get_logger().error(f'Unexpected pick-and-place error: {error!r}')
            self._progress = PhysicalProgress.UNKNOWN
            result.outcome = result.FAILED
            result.error.code = int(ExecutionErrorCode.RECONCILIATION_REQUIRED)
            result.error.summary = f'Unexpected executor error. Inspect the workcell. {error}'
            handle.abort()
        else:
            result.outcome = result.SUCCEEDED
            handle.succeed()
        finally:
            result.physical_progress = result.error.physical_progress = int(self._progress)
            result.error.recoverable = self._progress < PhysicalProgress.MAY_HAVE_GRASPED
            self._operation.release()
        return result

    def _plan_clearance(self, handle, start, clearance, label):
        if joints_match(start, clearance):
            return None
        return self._plan(handle, start, clearance, label)

    def _plan_with_clearance(self, handle, start, clearance, plan):
        try:
            return (None, *plan(start))
        except MoveFailure:
            entry = self._plan_clearance(handle, start, clearance, 'Reach the clearance pose')
            if entry is None:
                raise
            return (entry, *plan(entry.end))

    def _plan_pickup(self, handle, start, targets, clearance):
        return self._plan_with_clearance(
            handle, start, clearance,
            lambda joints: self._plan_source(handle, joints, targets, clearance),
        )

    def _plan_source(self, handle, start, targets, clearance):
        above = self._plan(
            handle, start, targets.above_source, 'Approach the selected cell', ik_seed=clearance,
        )
        descend = self._plan(handle, above.end, targets.grasp, 'Lower to the selected cube', True)
        lift = self._plan(
            handle, descend.end, targets.above_source, 'Lift the selected cube', True,
        )
        return above, descend, lift

    def _plan_delivery(self, handle, start, targets, destination, clearance):
        return self._plan_with_clearance(
            handle, start, clearance,
            lambda joints: self._plan_drop(handle, joints, targets, destination, clearance),
        )

    def _plan_drop(self, handle, start, targets, destination, clearance):
        approach = self._plan(
            handle, start, targets.above_destination, f'Approach drop-off {destination}',
            ik_seed=clearance,
        )
        drop = self._plan(handle, approach.end, targets.release, f'Lower at {destination}', True)
        retreat = self._plan(
            handle, drop.end, targets.retreat, f'Retreat from {destination}', True,
        )
        return approach, drop, retreat

    def _run_move(self, handle, targets, destination, clearance):
        feedback = ExecutePickPlace.Feedback
        self._progress = PhysicalProgress.PLANNING
        self._feedback(handle, feedback.PLANNING, f'Planning pickup and drop-off at {destination}')
        entry, above, descend, lift = self._plan_pickup(
            handle, self._live_joints(), targets, clearance,
        )
        via, approach, drop, retreat = self._plan_delivery(
            handle, lift.end, targets, destination, clearance,
        )

        if entry is not None:
            self._arm_move(handle, entry, feedback.MOVING_TO_PREGRASP)
        self._arm_move(handle, above, feedback.MOVING_TO_PREGRASP)
        self._grip(handle, False, 'Open the gripper above the board')
        self._arm_move(handle, descend, feedback.DESCENDING, PhysicalProgress.UNKNOWN)
        self._feedback(handle, feedback.GRASPING, 'Close on the selected cube')
        self._grip(handle, True, 'Grasp the selected cube', PhysicalProgress.MAY_HAVE_GRASPED)
        self._arm_move(handle, lift, feedback.LIFTING, PhysicalProgress.MAY_HAVE_TRANSPORTED)
        if via is not None:
            self._arm_move(handle, via, feedback.MOVING_TO_DESTINATION)
        self._arm_move(handle, approach, feedback.MOVING_TO_DESTINATION)
        self._arm_move(handle, drop, feedback.MOVING_TO_DESTINATION)
        self._feedback(handle, feedback.RELEASING, f'Release at {destination}')
        self._grip(handle, False, f'Release at {destination}', PhysicalProgress.MAY_HAVE_RELEASED)
        self._arm_move(handle, retreat, feedback.RETREATING)

    def _plan(self, handle, start, target, label, linear=False, *, ik_seed=None):
        code = ExecutionErrorCode.PLANNING_FAILED
        try:
            if linear:
                self._check_stop(handle)
                path = cartesian_request(self._commissioning, start, target)
                response = self._wait(self._cartesian.call_async(path), 8.0, handle)
                self._check_moveit(response.error_code)
                trajectory = response.solution
                if not isfinite(response.fraction) or response.fraction < 1.0 - 1e-6:
                    raise ValueError(
                        f'MoveIt planned {response.fraction:.0%} of the straight path.'
                    )
            else:
                if not isinstance(target, dict):
                    self._check_stop(handle)
                    solution = self._wait(
                        self._ik.call_async(ik_request(
                            self._commissioning, ik_seed or start, target,
                        )),
                        3.0, handle,
                    )
                    self._check_moveit(solution.error_code)
                    joint_state = solution.solution.joint_state
                    target = dict(zip(joint_state.name, joint_state.position))
                response = self._call_action(
                    self._planner, transfer_goal(self._commissioning, start, target), handle, 10.0,
                )
                trajectory = response.planned_trajectory
            self._check_moveit(response.error_code)
            excursions = self._excursions if linear else None
            end = joint_endpoint(trajectory, start, self._ranges, excursions)
        except (ValueError, KeyError, RuntimeError, TimeoutError) as error:
            raise MoveFailure(code, f'{label} failed during planning. {error}') from error
        return ArmMove(trajectory, start, end, label)

    def _arm_move(self, handle, move, feedback_stage, effect=None):
        self._feedback(handle, feedback_stage, move.label)
        try:
            if not self._program_running:
                raise ValueError('Restart the External Control program on the UR pendant.')
            if not joints_match(self._live_joints(), move.start):
                raise ValueError('The measured arm position differs from the planned start.')
            stamp = move.trajectory.joint_trajectory.points[-1].time_from_start
            duration = stamp.sec + stamp.nanosec / 1e9
            response = self._call_action(
                self._arm, ExecuteTrajectory.Goal(trajectory=move.trajectory), handle,
                max(25.0, 4.0 * duration + 10.0), physical=True,
            )
            self._check_moveit(response.error_code)
            deadline = monotonic() + 1.0
            while not joints_match(self._live_joints(), move.end):
                self._check_stop(handle)
                if monotonic() >= deadline:
                    raise ValueError('The arm did not reach the planned endpoint.')
                sleep(0.02)
        except (ValueError, RuntimeError, TimeoutError, InterruptedError) as error:
            if effect is not None and not self._unconfirmed:
                self._progress = effect
            raise MoveFailure(
                ExecutionErrorCode.EXECUTION_FAILED, f'{move.label} failed. {error}',
            ) from error
        if effect is not None and effect != PhysicalProgress.UNKNOWN:
            self._progress = effect

    def _grip(self, handle, close, label, effect=None):
        spec = self._commissioning.gripper
        goal = GripperCommand.Goal()
        goal.command.position = spec.cube_close_position_m if close else spec.open_position_m
        goal.command.max_effort = spec.cube_effort_n if close else 0.0
        if effect is not None:
            self._progress = effect
        try:
            if not self._program_running:
                raise ValueError('Restart the External Control program on the UR pendant.')
            response = self._call_action(self._gripper, goal, handle, 20.0, physical=True)
            if not close and (not response.reached_goal or response.stalled):
                raise ValueError('The gripper could not open fully. Check for an obstruction.')
        except (ValueError, RuntimeError, TimeoutError, InterruptedError) as error:
            raise MoveFailure(
                ExecutionErrorCode.GRIPPER_FAILED, f'{label} failed. {error}',
            ) from error

    def _call_action(self, client, goal, handle, timeout, physical=False):
        self._check_stop(handle)
        pending = client.send_goal_async(goal)
        downstream = None
        terminal = None
        try:
            downstream = self._wait(pending, 4.0, handle)
            if not downstream.accepted:
                raise ValueError('The downstream action rejected the command.')
            terminal = downstream.get_result_async()
            wrapped = self._wait(terminal, timeout, handle)
        except (TimeoutError, InterruptedError, RuntimeError):
            try:
                if downstream is None:
                    downstream = self._wait(pending, 2.0)
                if downstream.accepted:
                    downstream.cancel_goal_async()
                    terminal = terminal if terminal is not None else downstream.get_result_async()
                    stopped = self._wait(terminal, 4.0)
                    if stopped.status not in (
                        GoalStatus.STATUS_CANCELED, GoalStatus.STATUS_SUCCEEDED,
                        GoalStatus.STATUS_ABORTED,
                    ):
                        raise RuntimeError('The controller did not confirm a terminal state.')
            except (TimeoutError, RuntimeError):
                if physical:
                    self._unconfirmed = True
                    self._progress = PhysicalProgress.UNKNOWN
                if downstream is None:
                    pending.add_done_callback(self._cancel_late_goal)
            raise
        if wrapped.status != GoalStatus.STATUS_SUCCEEDED:
            error = getattr(wrapped.result, 'error_code', None)
            detail = self._moveit_detail(error) if error else f'action status {wrapped.status}'
            raise ValueError(detail)
        return wrapped.result

    @staticmethod
    def _cancel_late_goal(future):
        try:
            downstream = future.result()
            if downstream.accepted:
                downstream.cancel_goal_async()
        except RuntimeError:
            pass

    def _wait(self, future, timeout, handle=None):
        deadline = monotonic() + timeout
        while not future.done():
            if handle is not None:
                self._check_stop(handle)
            if monotonic() >= deadline:
                raise TimeoutError('Timed out waiting for the controller or planner response.')
            sleep(0.02)
        return future.result()

    def _check_stop(self, handle):
        if self._stop.is_set() or (handle is not None and handle.is_cancel_requested):
            raise InterruptedError('The move was interrupted.')

    def _live_joints(self):
        sample = self._joints
        if sample is None or monotonic() - sample[0] > STATE_AGE_SECONDS:
            raise MoveFailure(ExecutionErrorCode.EXECUTION_FAILED, 'The arm joint state is stale.')
        return sample[1]

    @staticmethod
    def _feedback(handle, stage, detail):
        handle.publish_feedback(ExecutePickPlace.Feedback(stage=stage, detail=detail))

    @staticmethod
    def _moveit_detail(error):
        hints = {
            MoveItErrorCodes.PLANNING_FAILED: 'MoveIt could not find a path.',
            MoveItErrorCodes.NO_IK_SOLUTION: 'No arm joint solution for the requested tool pose.',
            MoveItErrorCodes.CONTROL_FAILED: 'The arm controller failed. Check the UR pendant.',
            MoveItErrorCodes.TIMED_OUT: 'MoveIt timed out.',
            MoveItErrorCodes.START_STATE_IN_COLLISION: 'MoveIt reports contact at the start pose.',
            MoveItErrorCodes.GOAL_IN_COLLISION: 'MoveIt reports contact at the requested pose.',
            MoveItErrorCodes.FRAME_TRANSFORM_FAILURE: 'MoveIt could not look up the tool frame.',
        }
        detail = hints.get(error.val, f'MoveIt returned error {error.val}.')
        return f'{detail} {error.message}'.strip()

    def _check_moveit(self, error):
        if error.val != MoveItErrorCodes.SUCCESS:
            raise ValueError(self._moveit_detail(error))


def main():
    """Spin ROS callbacks while one worker plans or waits for a hardware action."""
    rclpy.init(signal_handler_options=SignalHandlerOptions.NO)
    stop = Event()
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    executor = MultiThreadedExecutor(num_threads=3)
    node = None
    try:
        node = RealPickPlace(stop)
        executor.add_node(node)
        while rclpy.ok() and (not stop.is_set() or node._operation.locked()):
            executor.spin_once(timeout_sec=0.1)
    finally:
        executor.shutdown()
        if node is not None:
            node.destroy_node()
        rclpy.try_shutdown()
