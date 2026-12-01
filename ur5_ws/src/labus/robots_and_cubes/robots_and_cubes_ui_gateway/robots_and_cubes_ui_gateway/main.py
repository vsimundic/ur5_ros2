"""Console entry point for the hardware-safe Robots and Cubes web gateway."""

import os
from pathlib import Path

from robots_and_cubes_config import load_user_settings

import uvicorn

from .app import create_ros_app


def load_operator_password(path: str, environment_variable: str) -> str:
    """Prefer a local operator password file, or use the existing environment value."""
    if path:
        try:
            password = Path(path).read_text(encoding='utf-8').rstrip('\r\n')
        except (OSError, UnicodeError) as error:
            raise RuntimeError(f'Could not read operator password file {path}: {error}') from error
    else:
        password = os.environ.get(environment_variable, '')
    if not password.strip() or '\n' in password or '\r' in password:
        raise RuntimeError(
            f'Set a single-line password in operator_password_file or {environment_variable}.'
        )
    return password


def main() -> None:
    """Serve only application UI transport; starting it never starts robot hardware."""
    import rclpy
    from rclpy.node import Node

    rclpy.init()
    bootstrap = Node('robots_and_cubes_ui_gateway_configuration')
    try:
        settings_path = bootstrap.declare_parameter('user_settings_path', '').value
        child_text_path = bootstrap.declare_parameter('child_text_path', '').value
        web_dist_path = bootstrap.declare_parameter('web_dist_path', '').value
        host = bootstrap.declare_parameter('host', '127.0.0.1').value
        port = bootstrap.declare_parameter('port', 8080).value
        operator_token_env = bootstrap.declare_parameter(
            'operator_token_env', 'ROBOTS_AND_CUBES_OPERATOR_TOKEN'
        ).value
        password_file = bootstrap.declare_parameter('operator_password_file', '').value
        synthetic_mock = bootstrap.declare_parameter('synthetic_mock', True).value
    finally:
        bootstrap.destroy_node()
        rclpy.shutdown()
    if not settings_path or not child_text_path:
        raise RuntimeError('user_settings_path and child_text_path are required')
    operator_token = load_operator_password(password_file, operator_token_env)
    settings = load_user_settings(Path(settings_path))
    app = create_ros_app(
        settings.board.rows, settings.board.columns, child_text_path, operator_token,
        web_dist_path or None, synthetic_mock=synthetic_mock,
    )
    uvicorn.run(app, host=host, port=int(port), log_level='info')
