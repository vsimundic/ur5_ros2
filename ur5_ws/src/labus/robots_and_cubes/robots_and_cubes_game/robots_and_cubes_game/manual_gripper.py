"""Allow the operator to monitor and manually actuate the real Robotiq 3F."""

from time import monotonic

from action_msgs.msg import GoalStatus

from control_msgs.action import GripperCommand

from rclpy.action import ActionClient

from robotiq_3f_interfaces.msg import Robotiq3FStatus

from robots_and_cubes_interfaces.msg import ManualGripperStatus
from robots_and_cubes_interfaces.srv import CommandManualGripper, GetManualGripperStatus

from std_srvs.srv import Trigger


ACTIVATE = CommandManualGripper.Request.ACTIVATE
OPEN = CommandManualGripper.Request.OPEN
CLOSE = CommandManualGripper.Request.CLOSE


class ManualGripper:
    """Serialize manual commands on the real game node's ROS executor."""

    def __init__(self, node, config, game_block_reason) -> None:
        """Attach the fixed status and controller endpoints without commanding motion."""
        namespace = config.command_action.rpartition('/')[0]
        self._activate = node.create_client(Trigger, f'{namespace}/activate')
        self._motion = ActionClient(node, GripperCommand, config.command_action)
        self._positions = {OPEN: config.open_position_m, CLOSE: config.cube_close_position_m}
        self._game_block_reason = game_block_reason
        self._feedback = None
        self._last_feedback_time = 0.0
        self._last_request_id = None
        self.busy = False
        self._command_message = ''
        self._command_failed = False
        node.create_subscription(Robotiq3FStatus, config.status_topic, self._on_feedback, 1)
        node.create_service(
            GetManualGripperStatus, 'get_manual_gripper_status', self._get_status,
        )
        node.create_service(CommandManualGripper, 'command_manual_gripper', self._command)

    def _on_feedback(self, message):
        self._feedback = message
        self._last_feedback_time = monotonic()

    def _snapshot(self) -> ManualGripperStatus:
        status = ManualGripperStatus()
        status.busy = self.busy
        status.command_message = self._command_message
        status.command_failed = self._command_failed
        status.blocked_reason = self._game_block_reason()
        feedback = self._feedback
        if feedback is not None and monotonic() - self._last_feedback_time <= 0.5:
            status.fresh = True
            status.connected = feedback.connected
            status.activated = feedback.activated and feedback.connected
            status.fault_code = feedback.fault_status
            status.diagnostic = feedback.diagnostic
            status.ready = (
                status.activated
                and feedback.initialization_status == feedback.INITIALIZATION_READY
                and feedback.fault_status == 0
            )
        else:
            status.diagnostic = 'No recent status from the Robotiq 3F controller.'
        available = status.connected and not status.busy and not status.blocked_reason
        status.can_activate = available and not status.ready and self._activate.service_is_ready()
        positions_configured = all(position is not None for position in self._positions.values())
        status.can_move = (
            available and status.ready and positions_configured and self._motion.server_is_ready()
        )
        if available and not (status.can_activate or status.can_move):
            if status.ready and not positions_configured:
                status.blocked_reason = (
                    'Set gripper.open_position_m and gripper.cube_close_position_m '
                    'in robot_commissioning.yaml.'
                )
            else:
                status.blocked_reason = (
                    'The Robotiq 3F controller command interface is unavailable.'
                )
        return status

    def _get_status(self, _request, response):
        response.status = self._snapshot()
        return response

    def _command(self, request, response):
        if request.request_id and request.request_id == self._last_request_id:
            response.accepted = True
            return response
        status = self._snapshot()
        command = request.command
        if self.busy:
            response.message = 'A manual gripper command is already pending.'
        elif status.blocked_reason:
            response.message = status.blocked_reason
        elif not status.connected:
            response.message = 'The Robotiq 3F is disconnected or its status is stale.'
        elif command == ACTIVATE and not status.can_activate:
            response.message = 'The Robotiq 3F is already active and ready.'
        elif command in (OPEN, CLOSE) and not status.can_move:
            response.message = 'Activate the gripper and wait for it to be ready.'
        elif command not in (ACTIVATE, OPEN, CLOSE):
            response.message = 'Unknown manual gripper command.'
        else:
            self._dispatch(command, response)
            if response.accepted:
                self._last_request_id = request.request_id
        return response

    def _dispatch(self, command, response):
        self.busy = True
        self._command_failed = False
        try:
            if command == ACTIVATE:
                self._command_message = 'Activating the gripper…'
                self._activate.call_async(Trigger.Request()).add_done_callback(self._on_activation)
            else:
                self._command_message = (
                    'Opening the gripper…' if command == OPEN else 'Closing the gripper…'
                )
                goal = GripperCommand.Goal()
                goal.command.position = self._positions[command]
                goal.command.max_effort = 0.0  # Use the gripper controller's configured default.
                self._motion.send_goal_async(goal).add_done_callback(self._on_goal)
        except Exception as error:
            response.message = f'Could not send the gripper request: {error}'
            self._finish(response.message, failed=True)
        else:
            response.accepted = True

    def _finish(self, message: str, *, failed=False) -> None:
        self.busy = False
        self._command_message = message
        self._command_failed = failed

    def _on_activation(self, future):
        try:
            result = future.result()
            self._finish(result.message, failed=not result.success)
        except Exception as error:
            self._finish(f'Could not confirm gripper activation: {error}', failed=True)

    def _on_goal(self, future):
        try:
            goal = future.result()
            if goal.accepted:
                goal.get_result_async().add_done_callback(self._on_result)
            else:
                self._finish('The controller rejected the gripper move.', failed=True)
        except Exception as error:
            self._finish(f'Could not confirm the gripper goal: {error}', failed=True)

    def _on_result(self, future):
        try:
            wrapped = future.result()
            if wrapped.status != GoalStatus.STATUS_SUCCEEDED:
                self._finish('Gripper move ended early. Check the controller status.', failed=True)
            elif wrapped.result.stalled:
                self._finish('Gripper stopped on contact.')
            else:
                self._finish('Gripper move complete.')
        except Exception as error:
            self._finish(f'Could not confirm the gripper result: {error}', failed=True)
