from setuptools import setup

setup(
    name='xela_driver',
    version='0.1.0',
    packages=['xela_driver'],
    data_files=[
        ('share/ament_index/resource_index/packages', ['resource/xela_driver']),
        ('share/xela_driver', ['package.xml']),
        ('share/xela_driver/config', ['config/xServ.ini']),
        ('share/xela_driver/launch', ['launch/xela.launch.py']),
    ],
    install_requires=['setuptools'],
    tests_require=['pytest'],
    maintainer='UR5 ROS 2 maintainers',
    maintainer_email='simundicv@gmail.com',
    description='XELA Server WebSocket driver and RViz tactile force markers.',
    license='Apache-2.0',
    entry_points={'console_scripts': [
        'xela_driver = xela_driver.driver_node:main',
        'xela_visualizer = xela_driver.visualizer:main',
    ]},
)
