from itertools import batched
import json
import math

from xela_msgs.msg import RawTaxel, TactileFrame, TaxelForce


class CalibrationUnavailable(Exception):
    """The sensor supplied no calibrated forces."""


def decode(packet, sensor_id):
    """Return one uSPa44 measurement, skipping greetings and other sensors."""
    data = json.loads(packet)
    if not isinstance(data, dict):
        raise ValueError('expected a JSON object')
    if data['message'] == 'Welcome':
        return None

    for key, sensor in data.items():
        if key.isdigit() and int(sensor['sensor']) == sensor_id:
            break
    else:
        return None

    raw = [int(value, 16) for value in sensor['data'].split(',')]
    if sensor['taxels'] != 16 or len(raw) != 48 or any(v < 0 or v > 65535 for v in raw):
        raise ValueError('expected 16 raw uint16 triples')

    forces = sensor.get('calibrated')
    if forces is None or forces == [] or forces == [None] * 48:
        raise CalibrationUnavailable
    if not isinstance(forces, list) or len(forces) != 48 or None in forces:
        raise ValueError('expected 16 complete calibrated triples')
    forces = [float(v) for v in forces]
    if any(not math.isfinite(v) or abs(v) > 3.402823466e38 for v in forces):
        raise ValueError('invalid calibrated force')

    sequence = data['message']
    timestamp = float(sensor['time'])
    if not isinstance(sequence, int) or not 0 <= sequence < 2**32 or not math.isfinite(timestamp):
        raise ValueError('invalid sequence or timestamp')
    return TactileFrame(
        sequence=sequence, source_timestamp=timestamp,
        sensor_id=sensor_id, model=str(sensor['model']), rows=4, columns=4,
        taxels=[RawTaxel(x=x, y=y, z=z) for x, y, z in batched(raw, 3)],
        forces=[TaxelForce(x=x, y=y, z=z) for x, y, z in batched(forces, 3)],
        calibrated=True,
    )
