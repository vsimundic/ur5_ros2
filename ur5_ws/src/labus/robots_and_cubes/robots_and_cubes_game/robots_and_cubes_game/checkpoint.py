"""Persist the active round and the last confirmed physical game progress."""

from dataclasses import asdict
from pathlib import Path

import yaml

from robots_and_cubes_calibration.persistence import RuntimeDataError, save_atomic

from .models import Cube, CubeKind, GameCoordinate, GameMode, GameRound, GridCell
from .models import Handedness, QuarterTurn


class RoundCheckpoint:
    """Store one replaceable round checkpoint in local operator runtime data."""

    def __init__(self, path: Path) -> None:
        """Use an operator-managed path for the active round."""
        self.path = path

    def load(self) -> dict:
        """Read an existing checkpoint, treating a missing file as a fresh session."""
        try:
            data = yaml.safe_load(self.path.read_text(encoding='utf-8'))
        except FileNotFoundError:
            return {}
        except (OSError, UnicodeError, yaml.YAMLError) as error:
            raise RuntimeDataError(f'Cannot read round checkpoint {self.path}: {error}') from error
        if not isinstance(data, dict) or data.get('schema_version') != 1:
            raise RuntimeDataError(f'Invalid round checkpoint {self.path}')
        return data

    def save(self, data: dict) -> None:
        """Atomically save a checkpoint or an idle session marker."""
        save_atomic(self.path, {'schema_version': 1, **data})


def encode_round(game_round: GameRound) -> dict:
    """Store the generated layout itself so recovery is independent of generation."""
    data = asdict(game_round)
    data['mode'] = game_round.mode.value
    data['rotation'] = int(game_round.rotation)
    data['handedness'] = game_round.handedness.value
    data['answer_order'] = list(game_round.answer_order)
    data['cubes'] = [
        {**asdict(cube), 'kind': cube.kind.value}
        for cube in game_round.cubes
    ]
    return data


def decode_round(data: dict) -> GameRound:
    """Reconstruct and validate the immutable stored round."""
    origin = data['origin_cell']
    return GameRound(
        round_id=data['round_id'],
        random_seed=data['random_seed'],
        mode=GameMode(data['mode']),
        origin_cell=None if origin is None else GridCell(**origin),
        rotation=QuarterTurn(data['rotation']),
        handedness=Handedness(data['handedness']),
        cubes=tuple(
            Cube(cube['cube_id'], CubeKind(cube['kind']), GridCell(**cube['cell']),
                 GameCoordinate(**cube['game_coordinate']))
            for cube in data['cubes']
        ),
        target_cube_id=data['target_cube_id'],
        answer_order=tuple(data['answer_order']),
        attempts=data['attempts'],
        christmas=data.get('christmas', False),
    )
