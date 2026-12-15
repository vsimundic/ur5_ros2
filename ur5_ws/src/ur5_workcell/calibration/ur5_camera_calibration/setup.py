from setuptools import setup


package = 'ur5_camera_calibration'

setup(
    name=package,
    version='0.1.0',
    packages=[package],
    data_files=[
        ('share/ament_index/resource_index/packages', [f'resource/{package}']),
        (f'share/{package}', ['package.xml']),
        (f'share/{package}/config', ['config/calibration.yaml']),
    ],
    install_requires=['setuptools'],
    tests_require=['pytest'],
    maintainer='UR5 ROS 2 maintainers',
    maintainer_email='maintainers@example.com',
    description='Wrist camera and pen calibration for the UR5 workcell.',
    license='BSD-3-Clause',
    entry_points={'console_scripts': [
        'calibration_gui = ur5_camera_calibration.app:main',
    ]},
)
