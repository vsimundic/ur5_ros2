# ROS reception time and sensor frame.
std_msgs/Header header
string sensor_name
uint32 sensor_id
string model

# Original XELA Server message number and timestamp.
uint32 sequence
float64 source_timestamp

uint16 rows
uint16 columns
# Always 16 raw XYZ readings in server order.
RawTaxel[] taxels
# 16 XYZ forces in the same order when calibrated is true, otherwise empty.
TaxelForce[] forces
bool calibrated
