"""Serve Robots and Cubes against the real workcell ROS interfaces."""

from launch import LaunchDescription
from launch.actions import DeclareLaunchArgument
from launch.conditions import IfCondition
from launch.substitutions import LaunchConfiguration

from launch_ros.actions import Node
from launch_ros.parameter_descriptions import ParameterValue


def generate_launch_description():
    """Start the game, pick-and-place executor, and web gateway."""
    workcell_parameters = {
        name: LaunchConfiguration(name) for name in (
            'user_settings_path', 'robot_commissioning_path', 'runtime_data_dir',
        )
    }
    pickup_parameters = {
        name: ParameterValue(LaunchConfiguration(name), value_type=float) for name in (
            'christmas_body_height_m', 'christmas_top_height_m',
        )
    }
    return LaunchDescription([
        DeclareLaunchArgument('user_settings_path'),
        DeclareLaunchArgument('robot_commissioning_path'),
        DeclareLaunchArgument('runtime_data_dir'),
        DeclareLaunchArgument('child_text_path'),
        DeclareLaunchArgument('web_dist_path'),
        DeclareLaunchArgument('operator_password_file', default_value=''),
        DeclareLaunchArgument('gateway_host', default_value='127.0.0.1'),
        DeclareLaunchArgument('gateway_port', default_value='8080'),
        DeclareLaunchArgument('launch_executor', default_value='true'),
        DeclareLaunchArgument('christmas_body_height_m', default_value='0.050'),
        DeclareLaunchArgument('christmas_top_height_m', default_value='0.0525'),
        Node(
            package='robots_and_cubes_game',
            executable='real_game_manager',
            parameters=[workcell_parameters, pickup_parameters],
        ),
        Node(
            package='robots_and_cubes_game',
            executable='real_pick_place',
            condition=IfCondition(LaunchConfiguration('launch_executor')),
            parameters=[workcell_parameters, pickup_parameters],
        ),
        Node(
            package='robots_and_cubes_ui_gateway',
            executable='ui_gateway',
            parameters=[{
                'user_settings_path': LaunchConfiguration('user_settings_path'),
                'child_text_path': LaunchConfiguration('child_text_path'),
                'web_dist_path': LaunchConfiguration('web_dist_path'),
                'operator_password_file': LaunchConfiguration('operator_password_file'),
                'synthetic_mock': False,
                'host': LaunchConfiguration('gateway_host'),
                'port': LaunchConfiguration('gateway_port'),
            }],
        ),
    ])
