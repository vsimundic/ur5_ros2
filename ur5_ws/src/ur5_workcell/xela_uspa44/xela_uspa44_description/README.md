# XELA uSPa44 description

The visual and collision boxes use the 24.6 × 22.6 × 5.5 mm housing in
[Figure 9 of the XELA drawing](https://xelarobotics.com/wp-content/uploads/2025/12/uSPa44_Specsheet_Oct_2024.pdf#page=7).
The origin of `xela_finger_a_link` is the housing center. Looking at the
sensing surface with the cable at the top, +X points down, +Y right and
+Z into the housing.

The workcell attaches the sensor to Finger A's `AGS_finger-dist002` link
at the legacy center position. The cable runs over the fingertip, so
sensor −X points toward the tip and +Z into the finger. Verify this
orientation and the mounting position on the physical gripper.
