import json

import pytest

from xela_driver.decoder import CalibrationUnavailable, decode


def test_uspa44_packet():
    sensor = {
        'sensor': '1', 'time': 1695696620.5, 'model': 'uSPa44', 'taxels': 16,
        'data': ','.join(f'{v:04x}' for v in range(32768, 32816)),
        'calibrated': [-0.5, 0, 1.25] * 16,
    }
    packet = {'message': 5548, '0': sensor}
    assert decode(json.dumps(packet), 2) is None
    frame = decode(json.dumps(packet), 1)
    assert frame.sequence == 5548 and frame.source_timestamp == sensor['time']
    assert len(frame.taxels) == len(frame.forces) == 16
    assert frame.taxels[15].z == 32815
    assert frame.calibrated and frame.forces[0].x == -0.5

    del sensor['calibrated']
    with pytest.raises(CalibrationUnavailable):
        decode(json.dumps(packet), 1)
    for forces in (None, [], [None] * 48):
        sensor['calibrated'] = forces
        with pytest.raises(CalibrationUnavailable):
            decode(json.dumps(packet), 1)

    sensor['calibrated'] = [0.0] * 47 + [None]
    with pytest.raises(ValueError):
        decode(json.dumps(packet), 1)
    sensor['calibrated'] = [0.0] * 48
    assert decode(json.dumps(packet), 1).calibrated

    sensor['data'] = '8000,8001,8002'
    with pytest.raises(ValueError):
        decode(json.dumps(packet), 1)
