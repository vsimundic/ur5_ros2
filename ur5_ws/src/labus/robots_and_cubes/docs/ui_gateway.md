# Robots and Cubes UI gateway

The gateway exposes the browser application controls through narrow game and
calibration services.

```text
React Kid / Operator UI
        |
  HTTP + WebSocket DTOs
        |
FastAPI transport / snapshot relay
        |
thread-confined rclpy application bridge
        |
game manager + command-free calibration/teaching services
```

The bridge owns all rclpy clients, subscriptions, executor spinning and
destruction on one private thread. FastAPI work submits only named,
allowlisted requests to that thread. It cannot expose arbitrary ROS services,
topics, actions, parameters, drivers, controllers, or robot hardware details.
`ExecutePickPlace` remains the only long-running operation and is still owned
by the game manager/action-server pair.

## Browser API

`GET /api/state` and WebSocket `/api/ws` deliver complete versioned snapshots.
The first WebSocket message is always a complete snapshot; later messages have
a newer `version`. A reconnect fetches the current backend snapshot and never
generates a round or replays state history.

State-changing routes require a browser-created `request_id` and pass it, plus
round/operation identity when required, unchanged to the existing application
services:

- `POST /api/rounds`
- `POST /api/rounds/confirm-setup`
- `POST /api/rounds/selections`
- `POST /api/operations/retry`
- `POST /api/operations/reconcile`
- `POST /api/rounds/abort`

Calibration and teaching routes expose the measured-state services in the real
application launch. Use the operator screen to capture and accept new values.
`GET /api/operator/state` provides the full diagnostic summary after sign-in.
The public state routes provide the child-facing error status.

## Mock UI development

Build the React project after the normal Docker image has been rebuilt (it now
includes Node/npm and FastAPI/Uvicorn):

```bash
cd /workspaces/ur5_ros2/ur5_ws/src/labus/robots_and_cubes/web/robots_and_cubes_web
npm ci
npm run build
```

Then launch the mock-only backend and gateway. This starts no UR, MoveIt,
controller, Modbus, gripper, camera, or hardware network client:

```bash
read -rs -p "Operator password: " ROBOTS_AND_CUBES_OPERATOR_TOKEN
export ROBOTS_AND_CUBES_OPERATOR_TOKEN
ros2 launch robots_and_cubes_bringup mock_game.launch.py \
  user_settings_path:=/workspaces/ur5_ros2/ur5_ws/src/labus/robots_and_cubes/config/user_settings.yaml \
  child_text_path:=/workspaces/ur5_ros2/ur5_ws/src/labus/robots_and_cubes/config/child_text_hr.yaml \
  event_log_path:=/tmp/robots_and_cubes_mock_events.jsonl \
  web_dist_path:=/workspaces/ur5_ros2/ur5_ws/src/labus/robots_and_cubes/web/robots_and_cubes_web/dist
```

Open `http://127.0.0.1:8080/kid` or `/operator`. For frontend development,
use `npm run dev`; Vite proxies `/api` and the WebSocket to the local gateway.
The default bind address is loopback. A supervised LAN display requires the
explicit `gateway_host:=0.0.0.0` launch argument; a route is not an access
control boundary.

All Kid Mode copy is central UTF-8 data in `config/child_text_hr.yaml`. The
gateway rejects missing keys at startup and the frontend does not provide an
English fallback.

## Operator authorization

Every operator-only HTTP request checks the operator password. Supply it with
`operator_password_file` in the real launch or with the existing
`ROBOTS_AND_CUBES_OPERATOR_TOKEN` environment variable. The operator browser
can keep the password for the current tab. The public state stream is read-only.
