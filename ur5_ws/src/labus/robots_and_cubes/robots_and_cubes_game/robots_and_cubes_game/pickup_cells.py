"""Share one calibration-specific pickup check between the game and executor."""

from hashlib import sha256
import json

import yaml

from .models import GridCell


PICKUP_CHECK_FILE = 'pickup_check.yaml'
PICKUP_CHECK_VERSION = 3
PICKUP_CHECK_TOPIC = 'pickup_check_status'
BOARD_UNCHECKED = ('Checking the calibrated board for reachable cube pickups. '
                   'Wait for MoveIt and try generating the round again.')


def excluded_rows(commissioning_path, calibration_id, row_count):
    """Read operator exclusions in the one-based numbering shown by the app."""
    path = commissioning_path.with_name('pickup_exclusions.yaml')
    try:
        rows = (yaml.safe_load(path.read_text(encoding='utf-8')) or {}).get(calibration_id, [])
    except FileNotFoundError:
        return []
    except (OSError, yaml.YAMLError, AttributeError) as error:
        raise ValueError(f'Could not read pickup_exclusions.yaml: {error}') from error
    if not isinstance(rows, list) or any(type(row) is not int or not 1 <= row <= row_count
                                         for row in rows):
        raise ValueError(f'Pickup exclusions must list rows from 1 to {row_count}.')
    return sorted(set(rows))


def pickup_key(configuration_revision, calibration_id, positions, excluded, christmas_heights):
    """Invalidate the check when the board, settings, or accepted teaching changes."""
    payload = [PICKUP_CHECK_VERSION, configuration_revision, calibration_id,
               excluded, christmas_heights,
               {name: position.data for name, position in positions.items()}]
    return sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def load_pickup_check(path, key):
    """Read a completed check if it matches this exact setup."""
    try:
        data = yaml.safe_load(path.read_text(encoding='utf-8'))
    except (OSError, yaml.YAMLError):
        return None
    if not isinstance(data, dict) or data.get('key') != key:
        return None
    if not all(isinstance(data.get(name), list) for name in ('regular', 'christmas')):
        return None
    return data


def checked_cells(data, christmas):
    """Decode the list used by round generation or raise an operator-facing error."""
    if data is None:
        raise ValueError(BOARD_UNCHECKED)
    if data.get('error'):
        raise ValueError(data['error'])
    try:
        return frozenset(GridCell(*cell) for cell in data['christmas' if christmas else 'regular'])
    except (KeyError, TypeError, ValueError) as error:
        raise ValueError('The saved board pickup check could not be read.') from error
