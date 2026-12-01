# Robots and Cubes operator guide

## Start the application

Build and source the ROS workspace and build the frontend as described in the
[application README](../README.md). Run the following from the Robots and
Cubes directory in the sourced workspace. Put your chosen password on one line
in `runtime_data/operator-password`. Keep that local file readable only by the
account running the gateway. You can also set `ROBOTS_AND_CUBES_OPERATOR_TOKEN`
to a fixed password and omit the file argument.

```bash
ros2 launch robots_and_cubes_bringup real_game.launch.py \
  user_settings_path:="$PWD/config/user_settings.yaml" \
  robot_commissioning_path:="$PWD/config/robot_commissioning.yaml" \
  runtime_data_dir:="$PWD/runtime_data" \
  child_text_path:="$PWD/config/child_text_hr.yaml" \
  web_dist_path:="$PWD/web/robots_and_cubes_web/dist" \
  operator_password_file:="$PWD/runtime_data/operator-password"
```

Open `http://127.0.0.1:8080/operator` to sign in and `/kid` for the child
display. The operator tab can retain the password for that tab's session.

Launch the workcell separately for live calibration and teaching. The game
launch starts its real executor. The operator screen reports problems with
commissioning, MoveIt, the UR External Control program, and the gripper.

## Božićni način

Dok je igra spremna za novu rundu, uključi **Božićni način** i odaberi način
igre kao i inače. Izgled i motivi primjenjuju se na generiranu rundu i
ostaju spremljeni ako se runda nastavi poslije prekida.
[Modeli kocki za ispis i uređivanje](../assets/christmas-cubes/README.md)
koriste iste motive kao dječji zaslon.

## Manual gripper controls

The **Gripper** panel displays the live Robotiq 3F connection, activation, and
fault status. With the fingers clear, choose **Activate** and wait for **Ready**.
**Open** commands **0.100 m** and **Close** commands **0.035 m** using the
positions in `robot_commissioning.yaml` and the controller’s default effort.
Manual commands are available during setup and a preflight
pause. The game waits for a pending manual command to finish before proceeding.

Commissioning values and the real pick-and-place executor are still required
for automatic cube moves.

## Calibration and teaching

The game loads the last accepted `runtime_data/calibration.yaml` at startup.
The operator screen displays its ID or the reason it could not be loaded.
Between rounds, choose **Recalibrate** and place the pen at P0, PX, and PY to
capture each point from live tool TF. Use PXY for the optional cross-check,
then validate and accept the draft. Canceling a draft keeps the prior
calibration.

In **Teach robot positions**, **Home position** and **Clearance position**
capture live arm joint angles. Teach drop-offs at the gripper's release pose.
Use **Correct answer (reward drop-off)** for a correctly selected cube. For
incorrect selections, use **Incorrect answer (single-cube spot)** for a
fixed spot that holds one cube or **Incorrect answer (collection bin)** for
a physical bin or tray that can hold several. The executor prefers the bin
when both are taught. Empty the reward drop-off and single-cube spots before
confirming a new physical layout.

The robot stops at the retreat pose after each drop-off. It tries the direct
route first for pickup and carry, with the taught clearance pose as a fallback.
The taught home pose serves as clearance if needed. The board check tests
pickup and carry routes after accepting calibration or changing a taught pose.
The progress bar shows how many checks have finished. The result is saved in
`runtime_data/pickup_check.yaml` and reused at restart for the same setup.
The game places cubes only in checked cells. The
numbered rows listed for this calibration in `config/pickup_exclusions.yaml`
are skipped. If a saved layout now includes an excluded cell, end that round
and generate a fresh layout.

## Resolve a fault and resume

The operator screen shows the failing stage, pending cube and cell, and
any details reported by the motion executor. Before resuming, verify the
robot is idle and the physical layout matches the displayed board. Return
the selected cube to its highlighted source cell if it was moved. Select
**Resume round** after confirming the inspection. To abandon a round after
an uncertain move, use **End after inspection**.

The game stores the mode, layout, target, remaining attempts, and selections
in `runtime_data/active_round.yaml`. Restarting after an interrupted move
requires inspection even if the robot appears to have finished it. A browser
refresh displays the current round without resending the selection.

A checkpoint belongs to its game and commissioning configuration. If either
changes while a checkpoint is active, the application reports the mismatch.
After inspecting the robot and board, archive the incompatible checkpoint and
restart the application to start a new round under the new configuration.
