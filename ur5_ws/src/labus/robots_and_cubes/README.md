# Robots and Cubes

This directory contains the task-specific Robots and Cubes application. It is
an organizational directory, not a ROS 2 package; colcon discovers the packages
below it recursively. Shared robot, MoveIt, simulation and peripheral packages
remain under `ur5_ws/src/ur5_workcell/`.

## Current implementation

- `robots_and_cubes_config`: validated YAML configuration and runtime schemas.
- `robots_and_cubes_game`: game models, round generation, state machine and ROS manager.
- `robots_and_cubes_interfaces`: application messages, services and pick/place action.
- `robots_and_cubes_calibration`: live grid calibration and teaching with
  persisted accepted values.
- `robots_and_cubes_mock_execution`: synthetic pick/place action server and mock readiness.
- `robots_and_cubes_ui_gateway`: HTTP/WebSocket gateway to application ROS interfaces.
- `robots_and_cubes_bringup`: application and gateway launch.
- `web/robots_and_cubes_web`: React child and operator interfaces.

## Real-workcell quick start

### 1. Build the workcell and app

From the repository root on the workstation, start the development container.

```bash
./docker/build_docker.sh
./docker/run_docker.sh
```

In the container, build the workcell and game packages, then build the web UI.

```bash
cd /workspaces/ur5_ros2/ur5_ws
source /opt/ros/jazzy/setup.bash
source /opt/realsense_ws/install/setup.bash
colcon build --symlink-install --packages-up-to ur5_workcell_bringup robots_and_cubes_bringup
source install/setup.bash

cd src/labus/robots_and_cubes/web/robots_and_cubes_web
npm ci
npm run build
```

### 2. Launch the UR5 workcell

In the same container shell, start the UR5 driver, Robotiq 3F, and MoveIt.

```bash
ros2 launch ur5_workcell_bringup hardware.launch.py \
  robot_ip:=192.168.88.252 \
  gripper_ip:=192.168.88.227 \
  use_mock_hardware:=false \
  launch_gripper:=true \
  launch_moveit:=true \
  launch_rviz:=false \
  launch_moveit_rviz:=false
```

The cell defaults point to the UR5 at `192.168.88.245` and the gripper at
`192.168.88.237`. Use `robot_ip:=...` and `gripper_ip:=...` if the endpoints
differ. The camera and FT streamer are enabled by default. For arm and gripper
bringup alone, add `launch_camera:=false launch_ft_sensor:=false`.

For motion, start the configured **External Control** program on the pendant
after the UR driver is up. Activate the gripper with the work area clear.
Check the robot program, active controller, and gripper status before letting
the game command a move. [UR driver startup](https://docs.universal-robots.com/Universal_Robots_ROS2_Documentation/jazzy/doc/ur_robot_driver/ur_robot_driver/doc/usage/startup.html),
[gripper activation](../../../../README.md#robotiq-3f-control), [workcell health checks](../../../../README.md#health-checks)

### 3. Launch Robots and Cubes

Keep the hardware launch running. From a second terminal **on the workstation**,
open another shell in the same container.

```bash
docker exec -it ur5_ros2_dev bash
```

In that shell, source the build and enter the application directory.

```bash
source /workspaces/ur5_ros2/ur5_ws/install/setup.bash
cd /workspaces/ur5_ros2/ur5_ws/src/labus/robots_and_cubes
```

On first use, create `runtime_data/operator-password` with your chosen
password on a single line. This file is ignored by Git.

```bash
nano runtime_data/operator-password
chmod 600 runtime_data/operator-password
```

Start the app from the application directory.

```bash
ros2 launch robots_and_cubes_bringup real_game.launch.py \
  user_settings_path:="$PWD/config/user_settings.yaml" \
  robot_commissioning_path:="$PWD/config/robot_commissioning.yaml" \
  runtime_data_dir:="$PWD/runtime_data" \
  child_text_path:="$PWD/config/child_text_hr.yaml" \
  web_dist_path:="$PWD/web/robots_and_cubes_web/dist" \
  operator_password_file:="$PWD/runtime_data/operator-password"
```

Open [operator screen](http://127.0.0.1:8080/operator) and sign in. Open the
[child screen](http://127.0.0.1:8080/kid) in a second browser window.

For a tablet and phone, join both devices to the lab Wi-Fi that reaches the
robot PC. Add `gateway_host:=192.168.88.253 gateway_port:=80` to the game launch
command above. The robot PC advertises its name as `robot-pc.local` on the lab
network. The child screen opens at the root URL.

- Tablet · [Child screen](http://robot-pc.local/)
- Phone · [Operator screen](http://robot-pc.local/operator), with the existing operator password

If the robot PC's IP address changes, use its current lab IPv4 address in
`gateway_host`. You can also use [the PC's lab IP](http://192.168.88.253/) in
the browser and append `/operator` for the operator screen.

### 4. Check readiness for cube motion

The game launch starts the real executor at `/execute_real_pick_place`.
Cube movement requires an accepted board calibration, taught drop-offs,
commissioned settings, MoveIt, an active External Control program, and a
ready gripper. Use `launch_executor:=false` for calibration or teaching
with automatic cube motion disabled. To check for the executor, run this
from another sourced shell.

```bash
ros2 action info /execute_real_pick_place
```

The executor uses the workcell's MoveIt configuration and fixed approaches
above pickup and drop-off. It has no scene model for the cubes, carried cube,
board, or bin. With children outside the work area, check clearance through
a supervised pickup and drop-off using the actual cubes and fixtures. Check
adjacent placements as well before using them in a round. Empty the reward
and any single-cube drop-off spots when setting up a new round.

In the operator screen, generate a round, match the physical cubes to the
displayed board, and select **Confirm pieces**. The app enables child
selections once preflight passes. Standard pickup height uses `cube.size_m.z`
in `user_settings.yaml`. Christmas pickup uses the printed model dimensions
unless overridden with `christmas_body_height_m` and `christmas_top_height_m`.
[Operator guide](docs/operator_guide.md)

Local passwords, calibration, taught positions, checkpoints, and event logs
live in `runtime_data/`. Rebuild `dist/` after changing frontend source.

## Frontend checks

Run `npm run typecheck`, `npm run lint`, `npm test` and `npm run build` from the
frontend directory. ROS integration checks require the sourced ROS environment.
