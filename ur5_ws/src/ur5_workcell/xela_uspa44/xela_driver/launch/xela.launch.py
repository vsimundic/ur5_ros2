from pathlib import Path

from ament_index_python.packages import get_package_share_directory
from launch import LaunchDescription
from launch.actions import DeclareLaunchArgument, ExecuteProcess
from launch.conditions import IfCondition
from launch.substitutions import LaunchConfiguration
from launch_ros.actions import Node
from launch_ros.parameter_descriptions import ParameterValue


def generate_launch_description():
    config = Path(get_package_share_directory('xela_driver')) / 'config' / 'xServ.ini'
    driver = {
        'server_ip': '192.168.88.253',
        'server_port': 5000,
        'sensor_name': 'finger_a',
        'sensor_id': 1,
        'frame_id': 'xela_finger_a_link',
    }
    display = {
        'arrow_scale': 0.01,
        'shaft_diameter': 0.0007,
        'head_diameter': 0.0015,
        'taxel_pitch': 0.0047,
        'max_force': 1.0,
    }
    defaults = {
        'launch_xela_server': 'true',
        'launch_xela_visualization': 'false',
        **driver, **display,
    }
    arguments = [
        DeclareLaunchArgument(name, default_value=str(value))
        for name, value in defaults.items()
    ]

    def parameters(names):
        return {key: ParameterValue(LaunchConfiguration(key), value_type=type(defaults[key]))
                for key in names}

    server = ExecuteProcess(
        condition=IfCondition(LaunchConfiguration('launch_xela_server')),
        cmd=['xela_server', '-f', str(config), '--ip', LaunchConfiguration('server_ip'),
             '--port', LaunchConfiguration('server_port')],
        output='screen', respawn=True, respawn_delay=3.0,
    )
    acquisition = Node(
        package='xela_driver', executable='xela_driver', namespace='xela',
        parameters=[parameters(driver)], output='screen',
    )
    visualizer = Node(
        condition=IfCondition(LaunchConfiguration('launch_xela_visualization')),
        package='xela_driver', executable='xela_visualizer', namespace='xela',
        parameters=[parameters([*display, 'sensor_name'])], output='screen',
    )
    return LaunchDescription(arguments + [server, acquisition, visualizer])
