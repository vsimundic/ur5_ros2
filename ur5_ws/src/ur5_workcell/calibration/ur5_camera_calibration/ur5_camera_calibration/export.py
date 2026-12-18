"""Save an immutable calibration candidate in the workcell YAML format."""

import os
from pathlib import Path
from tempfile import NamedTemporaryFile

import numpy as np
from scipy.spatial.transform import Rotation
import yaml

from .calibration import inverse


def save_candidate(filename, solution, settings, body_from_optical, errors, view_count):
    optical = solution.tool_from_optical
    result = {
        'calibrated_parent_frame': settings['tool_frame'],
        'calibrated_child_frame': settings['optical_frame'],
        'camera_link_frame': settings['camera_link_frame'],
        'solver': settings['solver'],
        'calibration_views': view_count,
        'marker_size_mm': settings['marker_size_mm'],
        'initial_pen_offset_mm': settings['pen_offset_mm'],
        'fitted_pen_offset_mm': (solution.pen_in_tool * 1000).tolist(),
        'rotation_scale': solution.scale,
        'normalized_tool0_to_color_optical_matrix': optical.tolist(),
        'tool_from_optical': {
            'xyz': optical[:3, 3].tolist(),
            'quaternion_xyzw': Rotation.from_matrix(optical[:3, :3]).as_quat().tolist(),
        },
    }
    if solution.raw_similarity is not None:
        result['raw_similarity_matrix'] = solution.raw_similarity.tolist()
    if body_from_optical is not None:
        mount = optical @ inverse(body_from_optical)
        result['camera_link_to_color_optical'] = {
            'xyz': body_from_optical[:3, 3].tolist(),
            'quaternion_xyzw': Rotation.from_matrix(body_from_optical[:3, :3]).as_quat().tolist(),
        }
        result['derived_tool0_to_camera_link'] = {
            'xyz': mount[:3, 3].tolist(),
            'rpy': Rotation.from_matrix(mount[:3, :3]).as_euler('xyz').tolist(),
        }
    if errors:
        result['review'] = {
            'frame': settings['base_frame'],
            'markers': {
                marker_id: {
                    'xyz_error_mm': (error * 1000).tolist(),
                    'distance_mm': float(np.linalg.norm(error) * 1000),
                }
                for marker_id, error in sorted(errors.items())
            },
        }

    output = Path(filename)
    # Publish a complete file and fail if the chosen name is already in use.
    with NamedTemporaryFile(mode='w', encoding='utf-8', dir=output.parent, delete=False) as file:
        temporary = Path(file.name)
        try:
            yaml.safe_dump({'camera_extrinsics': result}, file, sort_keys=False)
            file.close()
            os.link(temporary, output)
        finally:
            temporary.unlink(missing_ok=True)
