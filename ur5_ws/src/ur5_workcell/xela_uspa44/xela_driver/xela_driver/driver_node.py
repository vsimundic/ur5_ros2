from contextlib import closing
from threading import Event, Thread
from time import monotonic

from diagnostic_msgs.msg import DiagnosticArray, DiagnosticStatus, KeyValue
import rclpy
from rclpy.executors import ExternalShutdownException
from rclpy.node import Node
from rclpy.qos import qos_profile_sensor_data
import websocket
from xela_msgs.msg import TactileFrame

from .decoder import CalibrationUnavailable, decode


class Driver(Node):
    def __init__(self):
        super().__init__('driver')
        host = self.declare_parameter('server_ip', '127.0.0.1').value
        port = self.declare_parameter('server_port', 5000).value
        self.url = f'ws://{host}:{port}'
        self.sensor = self.declare_parameter('sensor_name', 'finger_a').value
        self.sensor_id = self.declare_parameter('sensor_id', 1).value
        self.frame_id = self.declare_parameter('frame_id', 'xela_finger_a_link').value
        self.data = self.create_publisher(TactileFrame, f'{self.sensor}/data', qos_profile_sensor_data)
        self.diagnostics = self.create_publisher(DiagnosticArray, '/diagnostics', 1)
        self.connected = False
        self.calibrated = False
        self.last_frame = None
        self.last_packet = None
        self.invalid = False
        self.frames = self.errors = 0
        self.previous = (monotonic(), 0)
        self.create_timer(1.0, self.report)
        self.stop = Event()

    def receive(self):
        delay = 0.5
        while not self.stop.is_set():
            try:
                with closing(websocket.create_connection(self.url, timeout=2)) as ws:
                    self.connected = True
                    while not self.stop.is_set():
                        packet = ws.recv()
                        if not packet or self.stop.is_set() or not rclpy.ok():
                            break
                        stamp = self.get_clock().now().to_msg()
                        try:
                            frame = decode(packet, self.sensor_id)
                        except CalibrationUnavailable:
                            self.last_packet = monotonic()
                            self.calibrated = self.invalid = False
                            self.get_logger().warning(
                                'Calibration unavailable, pausing publication', throttle_duration_sec=5.0
                            )
                            continue
                        except (ValueError, KeyError, TypeError, AttributeError, OverflowError) as exc:
                            self.last_packet = monotonic()
                            self.calibrated = False
                            self.invalid = True
                            self.errors += 1
                            self.get_logger().error(f'Invalid XELA packet: {exc}', throttle_duration_sec=5.0)
                            continue
                        if frame is None:
                            continue
                        delay = 0.5
                        frame.header.stamp = stamp
                        frame.header.frame_id = self.frame_id
                        frame.sensor_name = self.sensor
                        self.data.publish(frame)
                        self.last_packet = self.last_frame = monotonic()
                        self.invalid = False
                        self.calibrated = True
                        self.frames += 1
            except (OSError, websocket.WebSocketException) as exc:
                self.get_logger().warning(f'{self.url}: {exc}', throttle_duration_sec=5.0)
            finally:
                self.connected = False
            self.stop.wait(delay)
            delay = min(delay * 2, 5.0)

    def report(self):
        now = monotonic()
        start, count = self.previous
        rate = (self.frames - count) / (now - start)
        self.previous = (now, self.frames)
        age = now - self.last_frame if self.last_frame is not None else float('inf')
        if not self.connected:
            level, message = DiagnosticStatus.ERROR, 'Disconnected'
        elif self.last_packet is None or now - self.last_packet > 0.5:
            level, message = DiagnosticStatus.STALE, 'No recent measurement'
        elif self.invalid:
            level, message = DiagnosticStatus.ERROR, 'Invalid measurement'
        elif not self.calibrated:
            level, message = DiagnosticStatus.WARN, 'Calibration unavailable'
        else:
            level, message = DiagnosticStatus.OK, 'Streaming'

        status = DiagnosticStatus(
            name=f'xela/{self.sensor}', hardware_id=str(self.sensor_id),
            level=level, message=message,
            values=[
                KeyValue(key='connected', value=str(self.connected)),
                KeyValue(key='age_s', value=f'{age:.3f}'),
                KeyValue(key='rate_hz', value=f'{rate:.1f}'),
                KeyValue(key='calibrated', value=str(self.calibrated)),
                KeyValue(key='decode_errors', value=str(self.errors)),
            ],
        )
        report = DiagnosticArray(status=[status])
        report.header.stamp = self.get_clock().now().to_msg()
        self.diagnostics.publish(report)


def main(args=None):
    rclpy.init(args=args)
    node = Driver()
    worker = Thread(target=node.receive)
    worker.start()
    try:
        rclpy.spin(node)
    except (KeyboardInterrupt, ExternalShutdownException):
        pass
    finally:
        node.stop.set()
        worker.join()
        node.destroy_node()
        rclpy.try_shutdown()
