# Grid calibration

Use **Recalibrate** on the operator screen when running the
[real application launch](operator_guide.md). Capture reads live workcell TF.

Robots and Cubes stores task geometry in `base_link`. An accepted calibration
defines one fixed, right-handed `base_link -> grid_frame` transform. The
calibration adapter publishes the transform when it loads an accepted
calibration or the operator accepts a new one.

Mount the calibration pen, manually position it at P0, PX, and PY, and capture
each point. The adapter reads the measured `base_link -> tool0` transform and
calculates the pen-tip point with the complete tool rotation:

`T_base_pen = T_base_tool0 * T_tool0_pen`

The offset is the vector from the `tool0` origin to the pen tip, expressed in
the tool's X, Y, and Z axes. The default comes from
`config/robot_commissioning.yaml`. In **Recalibrate**, enter the offset in
millimetres and select **Apply offset** before capturing corners. The app
rotates the offset with the measured tool orientation for each capture.
Changing it clears the draft's captured corners. Accepting the calibration
saves its offset for the next draft.
PXY is optional and validates the constructed frame only.

P0/PX/PY validate measured board width, height, angle, and orthogonality.
PXY validates `P0 + width * ex + height * ey`. Tolerances and freshness limits
are in `config/user_settings.yaml`; board dimensions derive from rows, columns,
and cell size rather than a hard-coded 0.54 m.

Calibration is transactional. Starting a draft retains the active result;
canceling or failing validation does the same. Explicit acceptance atomically
writes `runtime_data/calibration.yaml`, then replaces the active transform.
Reload rejects malformed schema, changed board geometry, task frame, or
pen-transform revision and exposes an invalidation reason.

The separate application cube TCP is `cube_grasp_tcp`, `[0, 0, 0.275]` m from
`tool0`. Its configured orientation remains provisional and uncommissioned.
