"""Evaluate the calibrated URDF chain from the arm joint positions."""

from xml.etree import ElementTree

import numpy as np
from scipy.spatial.transform import Rotation

from .calibration import transform


class ToolKinematics:
    def __init__(self, urdf, base, tool):
        joints = {
            joint.find('child').get('link'): joint
            for joint in ElementTree.fromstring(urdf).findall('joint')
        }
        chain = []
        while tool != base:
            joint = joints.get(tool)
            if joint is None:
                raise ValueError(f'No URDF chain from {base} to {tool}')
            origin = joint.find('origin')
            xyz = [0, 0, 0] if origin is None else list(map(float, origin.get('xyz', '0 0 0').split()))
            rpy = [0, 0, 0] if origin is None else list(map(float, origin.get('rpy', '0 0 0').split()))
            kind = joint.get('type')
            if kind not in ('fixed', 'revolute', 'continuous'):
                raise ValueError(f'Unsupported arm joint type {kind}')
            axis = joint.find('axis')
            axis = np.fromstring(axis.get('xyz'), sep=' ') if axis is not None else np.array([1., 0., 0.])
            chain.append((joint.get('name'), kind, transform(Rotation.from_euler('xyz', rpy).as_matrix(), xyz), axis))
            tool = joint.find('parent').get('link')
        self.chain = chain[::-1]
        self.names = {name for name, kind, _, _ in chain if kind != 'fixed'}

    def pose(self, positions):
        pose = np.eye(4)
        for name, kind, origin, axis in self.chain:
            pose = pose @ origin
            if kind != 'fixed':
                pose[:3, :3] = pose[:3, :3] @ Rotation.from_rotvec(axis * positions[name]).as_matrix()
        return pose
