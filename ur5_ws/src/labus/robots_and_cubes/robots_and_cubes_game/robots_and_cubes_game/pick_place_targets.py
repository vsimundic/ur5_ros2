"""Convert the game cell and accepted teaching into fixed tool0 targets."""

from dataclasses import dataclass

from geometry_msgs.msg import Pose
import numpy as np
from scipy.spatial.transform import Rotation


@dataclass(frozen=True)
class PickPlaceTargets:
    """One pickup and one drop-off, all expressed in the board's parent frame."""

    above_source: Pose
    grasp: Pose
    above_destination: Pose
    release: Pose
    retreat: Pose


def _vector(value, size: int) -> np.ndarray:
    result = np.asarray(value, dtype=float)
    if result.shape != (size,) or not np.isfinite(result).all():
        raise ValueError(f'expected {size} finite coordinates')
    return result


def _pose(position, orientation: Rotation) -> Pose:
    result = Pose()
    result.position.x, result.position.y, result.position.z = map(float, position)
    result.orientation.x, result.orientation.y, result.orientation.z, result.orientation.w = (
        map(float, orientation.as_quat())
    )
    return result


def resolve_destination(positions, destination_id: str, used_incorrect: int):
    """Prefer the taught bin, or use one distinct slot per completed incorrect pick."""
    destinations = [
        position for position in sorted(positions.values(), key=lambda item: item.name)
        if position.kind == 'cartesian_destination'
    ]
    if destination_id != 'red_drop':
        for position in destinations:
            if position.name == destination_id:
                return position
        raise ValueError(f'Teach the {destination_id} drop-off in the operator screen.')
    for position in destinations:
        if position.data['destination_type'] == 'red_bin':
            return position
    slots = [
        position for position in destinations if position.data['destination_type'] == 'red_slot'
    ]
    if used_incorrect >= len(slots):
        raise ValueError('No free incorrect-answer spot. Teach a collection bin or another spot.')
    return slots[used_incorrect]


def build_targets(
    grid, tcp, yaw_deg: float, column: int, row: int, pitch_m: float,
    body_height_m: float, top_height_m: float, destination,
) -> PickPlaceTargets:
    """Set source orientation from board yaw and preserve the taught tool0 release pose."""
    grid_rotation = Rotation.from_matrix(np.asarray(grid.rotation_matrix).T)
    grid_yaw = Rotation.from_euler('z', yaw_deg, degrees=True)
    down = Rotation.from_euler('x', 180.0, degrees=True)
    tool_from_tcp = Rotation.from_euler('xyz', tcp.orientation_rpy_rad)
    base_from_tool = grid_rotation * grid_yaw * down * tool_from_tcp.inv()
    tool_offset = base_from_tool.apply(tcp.translation_m)
    source_xy = ((column + 0.5) * pitch_m, (row + 0.5) * pitch_m)
    center = grid_rotation.apply((*source_xy, body_height_m / 2.0))
    upper = grid_rotation.apply((*source_xy, top_height_m + 0.10))
    base_origin = np.asarray(grid.translation_m)

    release = destination['release_pose']
    release_position = _vector(release['translation_m'], 3)
    release_orientation = Rotation.from_quat(_vector(release['rotation_xyzw'], 4))
    approach_offset = _vector(destination.get('approach_offset_m', (0.0, 0.0, 0.10)), 3)
    retreat_offset = _vector(destination.get('retreat_offset_m', (0.0, 0.0, 0.10)), 3)
    if approach_offset[2] <= 0 or retreat_offset[2] <= 0:
        raise ValueError('Drop-off approach and retreat must rise above the release pose.')

    return PickPlaceTargets(
        above_source=_pose(base_origin + upper - tool_offset, base_from_tool),
        grasp=_pose(base_origin + center - tool_offset, base_from_tool),
        above_destination=_pose(release_position + approach_offset, release_orientation),
        release=_pose(release_position, release_orientation),
        retreat=_pose(release_position + retreat_offset, release_orientation),
    )
