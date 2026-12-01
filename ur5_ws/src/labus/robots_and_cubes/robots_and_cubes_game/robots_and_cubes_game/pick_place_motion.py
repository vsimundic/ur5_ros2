"""Build and check MoveIt requests for the fixed pick-and-place sequence."""

from math import isfinite

from geometry_msgs.msg import PoseStamped
from moveit_msgs.action import MoveGroup
from moveit_msgs.msg import Constraints, JointConstraint, RobotState
from moveit_msgs.srv import GetCartesianPath, GetPositionIK
from robots_and_cubes_calibration.teaching_manager import ARM_JOINTS
from sensor_msgs.msg import JointState


JOINT_TOLERANCE_RAD = 0.02
PLANNING_TIME_SECONDS = 4.0
MOTION_SCALE = 0.10


def _start_state(joints):
    return RobotState(
        is_diff=True,
        joint_state=JointState(name=list(ARM_JOINTS), position=[joints[j] for j in ARM_JOINTS]),
    )


def _range_constraints(commissioning):
    return Constraints(joint_constraints=[
        JointConstraint(
            joint_name=joint.joint_name,
            position=(joint.minimum_rad + joint.maximum_rad) / 2.0,
            tolerance_above=(joint.maximum_rad - joint.minimum_rad) / 2.0,
            tolerance_below=(joint.maximum_rad - joint.minimum_rad) / 2.0,
            weight=1.0,
        )
        for joint in commissioning.motion.allowed_joint_ranges_rad
    ])


def ik_request(commissioning, start, target):
    """Resolve a transfer waypoint to joints using the previous endpoint as the seed."""
    request = GetPositionIK.Request()
    ik = request.ik_request
    ik.group_name = commissioning.robot.planning_group
    ik.ik_link_name = commissioning.robot.planning_end_link
    ik.pose_stamped = PoseStamped(pose=target)
    ik.pose_stamped.header.frame_id = commissioning.frames.task_reference_frame
    ik.robot_state = _start_state(start)
    ik.avoid_collisions = True
    ik.constraints = _range_constraints(commissioning)
    ik.timeout.nanosec = 300_000_000
    return request


def transfer_goal(commissioning, start, target):
    """Plan a transfer to a resolved joint target through the current MoveIt pipeline."""
    goal = MoveGroup.Goal()
    goal.planning_options.plan_only = True
    goal.planning_options.planning_scene_diff.is_diff = True
    goal.planning_options.planning_scene_diff.robot_state.is_diff = True
    request = goal.request
    request.group_name = commissioning.robot.planning_group
    request.pipeline_id = commissioning.motion.primary_pipeline
    if request.pipeline_id == 'ompl':
        request.planner_id = 'RRTConnectkConfigDefault'
    request.start_state = _start_state(start)
    request.num_planning_attempts = 2
    request.allowed_planning_time = PLANNING_TIME_SECONDS
    request.max_velocity_scaling_factor = MOTION_SCALE
    request.max_acceleration_scaling_factor = MOTION_SCALE
    request.path_constraints = _range_constraints(commissioning)
    request.goal_constraints = [Constraints(joint_constraints=[
        JointConstraint(joint_name=joint, position=target[joint],
                        tolerance_above=0.005, tolerance_below=0.005, weight=1.0)
        for joint in ARM_JOINTS
    ])]
    return goal


def cartesian_request(commissioning, start, target):
    """Interpolate a complete short path using the workcell's MoveIt configuration."""
    request = GetCartesianPath.Request(
        group_name=commissioning.robot.planning_group,
        link_name=commissioning.robot.planning_end_link,
        start_state=_start_state(start),
        waypoints=[target],
        max_step=0.005,
        avoid_collisions=True,
        max_velocity_scaling_factor=MOTION_SCALE,
        max_acceleration_scaling_factor=MOTION_SCALE,
    )
    request.header.frame_id = commissioning.frames.task_reference_frame
    return request


def joint_endpoint(trajectory, start, ranges, excursions=None):
    """Validate the planned arm path and return its joint endpoint for the next plan."""
    if trajectory.multi_dof_joint_trajectory.points:
        raise ValueError('MoveIt returned a multi-DOF trajectory for the UR arm.')
    path = trajectory.joint_trajectory
    names = path.joint_names
    if len(names) != len(ARM_JOINTS) or set(names) != set(ARM_JOINTS) or not path.points:
        raise ValueError('MoveIt returned no complete six-joint path.')

    previous_time = -1
    previous = start
    for point in path.points:
        stamp = point.time_from_start
        elapsed = stamp.sec * 1_000_000_000 + stamp.nanosec
        if elapsed <= previous_time or len(point.positions) != len(names):
            raise ValueError('MoveIt returned an invalid joint path or timing.')
        previous_time = elapsed
        for values in (point.velocities, point.accelerations, point.effort):
            if values and (len(values) != len(names) or not all(map(isfinite, values))):
                raise ValueError('MoveIt returned invalid trajectory derivatives.')
        endpoint = dict(zip(names, point.positions))
        for joint, position in endpoint.items():
            minimum, maximum = ranges[joint]
            if not isfinite(position) or not minimum <= position <= maximum:
                raise ValueError(f'{joint} leaves the commissioned joint range.')
            if abs(position - previous[joint]) > 3.14:
                raise ValueError(f'{joint} has a discontinuity in the planned path.')
            if excursions is not None and abs(position - start[joint]) > excursions[joint]:
                raise ValueError(f'{joint} exceeds its commissioned short-move limit.')
        previous = endpoint

    if not joints_match(start, dict(zip(names, path.points[0].positions))):
        raise ValueError('The planned start differs from the requested arm position.')
    return endpoint


def joints_match(first, second):
    """Compare measurements in the same joint branch used by the planned path."""
    return all(abs(first[joint] - second[joint]) <= JOINT_TOLERANCE_RAD for joint in ARM_JOINTS)
