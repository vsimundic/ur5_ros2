"""Check the real gripper command routing with in-process recording clients."""

from concurrent.futures import Future
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

pytest.importorskip('rclpy')
pytest.importorskip('control_msgs.action')
GoalStatus = pytest.importorskip('action_msgs.msg').GoalStatus
Robotiq3FStatus = pytest.importorskip('robotiq_3f_interfaces.msg').Robotiq3FStatus
CommandManualGripper = pytest.importorskip('robots_and_cubes_interfaces.srv').CommandManualGripper
Trigger = pytest.importorskip('std_srvs.srv').Trigger

from robots_and_cubes_game import manual_gripper  # noqa: E402


@pytest.fixture
def gripper(monkeypatch):
    node = Mock()
    activate = Mock()
    motion = Mock()
    node.create_client.side_effect = lambda kind, _name: {Trigger: activate}[kind]
    activate.service_is_ready.return_value = True
    motion.server_is_ready.return_value = True
    monkeypatch.setattr(manual_gripper, 'ActionClient', lambda *_args: motion)
    game_block = Mock(return_value='')
    controls = manual_gripper.ManualGripper(
        node,
        SimpleNamespace(
            command_action='/robotiq_3f/gripper_command', status_topic='/robotiq_3f/status',
            open_position_m=0.100, cube_close_position_m=0.035,
        ),
        game_block,
    )
    return controls, activate, motion, game_block


def command(controls, selected, request_id):
    return controls._command(
        CommandManualGripper.Request(request_id=request_id, command=selected),
        CommandManualGripper.Response(),
    )


def test_activation_requires_live_status_and_waits_for_the_controller(gripper):
    controls, activate, _motion, _game_block = gripper
    assert not command(controls, manual_gripper.ACTIVATE, 'offline').accepted
    activate.call_async.assert_not_called()

    controls._on_feedback(Robotiq3FStatus(connected=True))
    assert controls._snapshot().can_activate
    activation = Future()
    activate.call_async.return_value = activation
    assert command(controls, manual_gripper.ACTIVATE, 'start').accepted
    assert controls.busy
    assert not command(controls, manual_gripper.OPEN, 'during').accepted
    activation.set_result(Trigger.Response(success=True, message='gripper activated'))
    assert not controls.busy
    assert controls._snapshot().command_message == 'gripper activated'


@pytest.mark.parametrize(('action', 'position'), [
    (manual_gripper.OPEN, 0.100),
    (manual_gripper.CLOSE, 0.035),
])
def test_manual_move_uses_commissioned_position_and_respects_game_lock(gripper, action, position):
    controls, _activate, motion, game_block = gripper
    status = Robotiq3FStatus(
        connected=True, activated=True, initialization_status=Robotiq3FStatus.INITIALIZATION_READY,
    )
    controls._on_feedback(status)
    game_block.return_value = 'Round in progress'
    assert command(controls, action, 'blocked').message == 'Round in progress'
    motion.send_goal_async.assert_not_called()
    game_block.return_value = ''

    pending_goal = Future()
    motion.send_goal_async.return_value = pending_goal
    pending_result = Future()
    assert command(controls, action, 'move').accepted
    goal = motion.send_goal_async.call_args.args[0]
    assert goal.command.position == position
    assert goal.command.max_effort == 0.0
    pending_goal.set_result(SimpleNamespace(
        accepted=True, get_result_async=lambda: pending_result,
    ))
    assert controls.busy
    pending_result.set_result(SimpleNamespace(
        status=GoalStatus.STATUS_SUCCEEDED, result=SimpleNamespace(stalled=True),
    ))
    assert not controls.busy
    assert controls._snapshot().command_message == 'Gripper stopped on contact.'
