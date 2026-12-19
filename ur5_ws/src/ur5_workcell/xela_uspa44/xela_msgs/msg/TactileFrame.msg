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
# Both arrays contain 16 complete XYZ triples in server order.
RawTaxel[] taxels
TaxelForce[] forces
bool calibrated
