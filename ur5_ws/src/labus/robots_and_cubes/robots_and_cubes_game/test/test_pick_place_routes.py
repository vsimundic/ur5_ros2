"""Check the direct pickup, clearance fallback, and final retreat sequence."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

pytest.importorskip('rclpy')
pytest.importorskip('moveit_msgs.action')
pytest.importorskip('robotiq_3f_interfaces.msg')

from robots_and_cubes_game.contracts import ExecutionErrorCode  # noqa: E402
from robots_and_cubes_game.real_pick_place import MoveFailure, RealPickPlace  # noqa: E402


@pytest.mark.parametrize('direct_fails', (False, True))
@pytest.mark.parametrize('carrying', (False, True))
def test_clearance_is_only_planned_after_a_direct_route_failure(direct_fails, carrying):
    start, clearance, targets = object(), object(), object()
    entry = SimpleNamespace(end=clearance)
    moves = object(), object(), object()
    error = MoveFailure(ExecutionErrorCode.PLANNING_FAILED, 'no direct path')
    node = SimpleNamespace(
        _plan_clearance=Mock(return_value=entry),
    )
    plan = Mock(side_effect=[error, moves] if direct_fails else [moves])
    node._plan_with_clearance = RealPickPlace._plan_with_clearance.__get__(node)

    if carrying:
        node._plan_drop = plan
        result = RealPickPlace._plan_delivery(node, None, start, targets, 'reward', clearance)
        options = ('reward', clearance)
    else:
        node._plan_source = plan
        result = RealPickPlace._plan_pickup(node, None, start, targets, clearance)
        options = (clearance,)

    assert result == (entry if direct_fails else None, *moves)
    assert plan.call_args_list[0].args == (None, start, targets, *options)
    if direct_fails:
        assert node._plan_clearance.call_count == 1
        assert plan.call_args.args == (None, clearance, targets, *options)
    else:
        node._plan_clearance.assert_not_called()


def test_move_ends_at_the_drop_off_retreat():
    above, descend, approach, drop, retreat = (object() for _ in range(5))
    lift = SimpleNamespace(end=object())
    node = SimpleNamespace(
        _live_joints=Mock(), _feedback=Mock(), _grip=Mock(), _arm_move=Mock(),
        _plan_pickup=Mock(return_value=(None, above, descend, lift)),
        _plan_delivery=Mock(return_value=(None, approach, drop, retreat)),
    )

    RealPickPlace._run_move(node, None, object(), 'reward', object())

    assert [call.args[1] for call in node._arm_move.call_args_list] == [
        above, descend, lift, approach, drop, retreat,
    ]
