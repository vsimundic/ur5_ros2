"""Check frame composition and fixed drop-off selection without hardware."""

from types import SimpleNamespace

import pytest

pytest.importorskip('geometry_msgs')
np = pytest.importorskip('numpy')
Rotation = pytest.importorskip('scipy.spatial.transform').Rotation

from robots_and_cubes_game.pick_place_targets import (  # noqa: E402
    build_targets, resolve_destination,
)


def test_pickup_uses_board_axes_and_inverts_tool_offset():
    board_rotation = Rotation.from_euler('z', 60, degrees=True)
    origin = np.asarray((0.2, 0.3, 0.1))
    grid = SimpleNamespace(translation_m=origin, rotation_matrix=board_rotation.as_matrix().T)
    tcp = SimpleNamespace(translation_m=(0.01, -0.02, 0.275), orientation_rpy_rad=(0, 0, -0.4))
    release = {'release_pose': {'translation_m': [0.3, 0.2, 0.4], 'rotation_xyzw': [1, 0, 0, 0]}}
    targets = build_targets(grid, tcp, 180, 1, 0, 0.09, 0.050, 0.0525, release)
    position = targets.grasp.position
    quaternion = targets.grasp.orientation
    tool_rotation = Rotation.from_quat([quaternion.x, quaternion.y, quaternion.z, quaternion.w])
    tcp_center = np.asarray((position.x, position.y, position.z)) + tool_rotation.apply(
        tcp.translation_m,
    )
    assert board_rotation.inv().apply(tcp_center - origin) == pytest.approx((0.135, 0.045, 0.025))
    assert targets.above_source.position.z - position.z == pytest.approx(0.1275)
    assert targets.release.position.z == pytest.approx(0.4)
    assert targets.retreat.position.z == pytest.approx(0.5)


def test_incorrect_pick_prefers_bin_and_does_not_reuse_an_occupied_slot():
    slot = SimpleNamespace(name='red_1', kind='cartesian_destination',
                           data={'destination_type': 'red_slot'})
    bin_position = SimpleNamespace(name='red_bin', kind='cartesian_destination',
                                   data={'destination_type': 'red_bin'})
    positions = {'red_1': slot, 'red_bin': bin_position}
    assert resolve_destination(positions, 'red_drop', 1) is bin_position
    assert resolve_destination({'red_1': slot}, 'red_drop', 0) is slot
    with pytest.raises(ValueError, match='No free incorrect-answer spot'):
        resolve_destination({'red_1': slot}, 'red_drop', 1)
