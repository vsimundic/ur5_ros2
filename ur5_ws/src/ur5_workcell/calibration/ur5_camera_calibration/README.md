# UR5 wrist camera calibration

The Qt application uses color images, camera intrinsics, and the robot pose
from the running workcell. It supports the existing marker board and calibration
pen. The app issues zero robot or gripper commands.

## Open the app

From the sourced Jazzy development container:

```bash
cd /workspaces/ur5_ros2/ur5_ws
colcon build --symlink-install --packages-select ur5_camera_calibration
source install/setup.bash
ros2 run ur5_camera_calibration calibration_gui
```

The workcell bringup supplies the camera and robot TF. For another camera, load
a settings YAML in the Setup window and set the color image and CameraInfo
topics along with the camera body and optical frames. The supplied profile uses
4x4 ArUco markers numbered 1–9, 150 mm sides, and a 310 mm initial tool-Z
offset for the pen tip. Use the measured side length of the printed marker,
including its black border. Board and robot positions should share the
workcell's fixed reference.

## Capture and solve

1. In **Board views**, move the wrist to a distinct viewpoint, click
   **Capture board view**, and hold still until the bar fills. The app checks
   stable marker corners and computes the wrist pose from live arm joint states
   and the calibrated URDF. Vary wrist orientation as well as position. The
   default target is 20 accepted views.
2. In **Pen touches**, install the pen and record a touch at each observed
   marker center. Redo a touch by selecting that ID and recording it again.
   If the pen is remounted, redo the calibration touches.
3. In **Solve**, estimate the camera pose and pen tip. Horn’s quaternion similarity fit estimates
   scale and refines the pen tip before exporting a rigid pose. Rigid SVD
   refines the pen tip with unit scale. The app displays XYZ in millimetres and
   roll, pitch, and yaw in degrees.

A camera dropout resets the hold timer. The app keeps the accepted views,
touches, and results and resumes an active capture if the same camera profile
returns. If the optical frame, resolution, or intrinsics change, restore the
original settings or start a new session.

## Review and apply

Click **Capture review image** with all configured markers in view and hold
still until the bar fills. Review capture uses live arm joint states. This can be
done before installing the pen or after solving. The frozen frame is excluded
from fitting. With the result visible, record fresh review touches and inspect
the per-marker errors in the robot base frame. Errors are the camera prediction
minus the pen tip position using the exported rigid pose and fitted pen offset.
The RMS and worst error cover the review touches recorded so far.

**Save candidate YAML…** writes a new file without changing the installed
workcell calibration. With the camera body-to-optical TF available, the file
also contains the mount pose needed by the description. Inspect that candidate
in a description-only session:

```bash
ros2 launch ur5_workcell_description view_description.launch.py \
  camera_extrinsics_file:=/absolute/path/to/camera_extrinsics_candidate.yaml
```

The same `camera_extrinsics_file` argument is available in
`ur5_workcell_bringup hardware.launch.py`. The workcell's accepted
`camera_extrinsics.yaml` remains the default. The fixed mount continues to be
published by the robot description and the camera driver supplies its
downstream optical frames.
