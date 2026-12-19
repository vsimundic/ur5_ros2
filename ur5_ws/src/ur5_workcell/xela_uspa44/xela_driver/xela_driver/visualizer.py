from colorsys import hsv_to_rgb
from math import hypot

from geometry_msgs.msg import Point
import rclpy
from rclpy.duration import Duration
from rclpy.executors import ExternalShutdownException
from rclpy.node import Node
from rclpy.qos import qos_profile_sensor_data
from visualization_msgs.msg import Marker, MarkerArray
from xela_msgs.msg import TactileFrame


class Visualizer(Node):
    def __init__(self):
        super().__init__('visualizer')
        sensor = self.declare_parameter('sensor_name', 'finger_a').value
        self.scale = self.declare_parameter('arrow_scale', 0.01).value
        self.shaft = self.declare_parameter('shaft_diameter', 0.0007).value
        self.head = self.declare_parameter('head_diameter', 0.0015).value
        self.pitch = self.declare_parameter('taxel_pitch', 0.0047).value
        self.max_force = self.declare_parameter('max_force', 1.0).value
        if self.max_force <= 0:
            raise ValueError('max_force must be positive')
        self.markers = self.create_publisher(MarkerArray, f'{sensor}/markers', 1)
        self.create_subscription(TactileFrame, f'{sensor}/data', self.draw, qos_profile_sensor_data)

    def draw(self, frame):
        if not frame.calibrated:
            self.markers.publish(MarkerArray(markers=[Marker(action=Marker.DELETEALL)]))
            return

        markers = []
        for index, force in enumerate(frame.forces):
            # With the cable up, server rows run from bottom to top.
            row, col = divmod(index, 4)
            x = 0.001 + (1.5 - row) * self.pitch
            y = (col - 1.5) * self.pitch
            z = -0.00275
            # Leave the marker stamp at zero so RViz uses the latest fingertip TF.
            arrow = Marker(id=index, type=Marker.ARROW, frame_locked=True)
            arrow.header.frame_id = frame.header.frame_id
            arrow.lifetime = Duration(seconds=0.5).to_msg()
            arrow.scale.x = self.shaft
            arrow.scale.y = self.head
            magnitude = hypot(force.x, force.y, force.z)
            if magnitude == 0:
                arrow.action = Marker.DELETE
            arrow.points = [
                Point(x=x, y=y, z=z),
                Point(x=x + force.x * self.scale, y=y + force.y * self.scale,
                      z=z + force.z * self.scale),
            ]
            hue = (1 - min(magnitude / self.max_force, 1.0)) * 2 / 3
            arrow.color.r, arrow.color.g, arrow.color.b = hsv_to_rgb(hue, 1.0, 1.0)
            arrow.color.a = 1.0
            markers.append(arrow)
        self.markers.publish(MarkerArray(markers=markers))


def main(args=None):
    rclpy.init(args=args)
    node = Visualizer()
    try:
        rclpy.spin(node)
    except (KeyboardInterrupt, ExternalShutdownException):
        pass
    finally:
        node.destroy_node()
        rclpy.try_shutdown()
