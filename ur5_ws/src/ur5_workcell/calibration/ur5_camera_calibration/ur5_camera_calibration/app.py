"""Qt setup and calibration workflow for the ROS 2 workcell."""

from dataclasses import replace
from pathlib import Path
import sys

from ament_index_python.packages import get_package_share_directory
import cv2
import numpy as np
from python_qt_binding.QtCore import Qt, QTimer
from python_qt_binding.QtGui import QImage, QPixmap
from python_qt_binding.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QFileDialog, QFormLayout, QHBoxLayout,
    QLabel, QLineEdit, QMessageBox, QProgressBar, QPushButton, QTableWidget,
    QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget,
)
import rclpy
from rclpy.exceptions import InvalidTopicNameException
from rclpy.executors import SingleThreadedExecutor
from rclpy.utilities import remove_ros_args
from rclpy.validate_topic_name import validate_topic_name
from scipy.spatial.transform import Rotation
from tf2_ros import TransformException
import yaml

from .calibration import View, review_error, solve
from .camera import CameraNode, MAX_PAIR_AGE
from .capture import CaptureGate
from .export import save_candidate


PACKAGE = 'ur5_camera_calibration'
TEXT_FIELDS = {
    'image_topic': 'Color image topic',
    'camera_info_topic': 'CameraInfo topic',
    'base_frame': 'Robot base frame',
    'tool_frame': 'Robot tool frame',
    'optical_frame': 'Camera optical frame',
    'camera_link_frame': 'Camera body frame',
    'marker_ids': 'Marker IDs',
    'marker_size_mm': 'Marker side (mm)',
    'pen_offset_mm': 'Initial pen tip X, Y, Z (mm)',
    'target_views': 'Target views',
    'hold_seconds': 'Hold time (s)',
    'new_view_distance_mm': 'New viewpoint distance (mm)',
    'new_view_angle_deg': 'New viewpoint angle (°)',
}
SOLVERS = {'similarity': 'Similarity fit (Horn)', 'rigid_svd': 'Rigid SVD'}


def read_settings(path):
    with open(path, encoding='utf-8') as file:
        settings = yaml.safe_load(file)
    if not isinstance(settings, dict) or not {*TEXT_FIELDS, 'solver'} <= settings.keys():
        raise ValueError('The YAML must contain all calibration settings.')
    if settings['solver'] == 'legacy':
        settings['solver'] = 'similarity'
    if settings['solver'] not in SOLVERS:
        raise ValueError('Choose similarity or rigid_svd in the YAML.')
    return settings


class SetupWindow(QWidget):
    def __init__(self):
        super().__init__()
        self.setWindowTitle('UR5 camera calibration setup')
        self.calibration = None
        self.fields = {}
        form = QFormLayout(self)
        for key, label in TEXT_FIELDS.items():
            self.fields[key] = QLineEdit()
            form.addRow(label, self.fields[key])
        self.fields['marker_size_mm'].setPlaceholderText('Enter measured marker side')
        self.fields['pen_offset_mm'].setPlaceholderText('Enter X, Y, Z in mm')
        self.solver = QComboBox()
        for value, label in SOLVERS.items():
            self.solver.addItem(label, value)
        form.addRow('Solver', self.solver)

        load = QPushButton('Load settings YAML…')
        load.clicked.connect(self.open_settings)
        start = QPushButton('Open calibration')
        start.clicked.connect(self.start)
        form.addRow(load, start)
        default = Path(get_package_share_directory(PACKAGE)) / 'config' / 'calibration.yaml'
        self.load_settings(default)

    def load_settings(self, path):
        settings = read_settings(path)
        for key, field in self.fields.items():
            value = settings[key]
            if isinstance(value, list):
                value = ', '.join(map(str, value))
            field.setText('' if value is None else str(value))
        self.solver.setCurrentIndex(self.solver.findData(settings['solver']))

    def open_settings(self):
        path, _ = QFileDialog.getOpenFileName(self, 'Load settings', '', 'YAML (*.yaml *.yml)')
        if path:
            try:
                self.load_settings(path)
            except (OSError, ValueError, yaml.YAMLError) as error:
                QMessageBox.warning(self, 'Cannot load settings', str(error))

    def start(self):
        values = {key: field.text().strip() for key, field in self.fields.items()}
        try:
            for key, value in values.items():
                if not value:
                    raise ValueError(f'Enter {TEXT_FIELDS[key].lower()}.')
            for key in ('image_topic', 'camera_info_topic'):
                validate_topic_name(values[key])
            if values['base_frame'] == values['tool_frame']:
                raise ValueError('The robot base and tool must be different frames.')
            for key in ('marker_size_mm', 'hold_seconds', 'new_view_distance_mm', 'new_view_angle_deg'):
                values[key] = float(values[key])
                if not np.isfinite(values[key]) or values[key] <= 0:
                    raise ValueError(f'{TEXT_FIELDS[key]} must be positive.')
            values['target_views'] = int(values['target_views'])
            if values['target_views'] < 3:
                raise ValueError('Target views must be at least three.')
            ids = [int(value) for value in values['marker_ids'].split(',')]
            if len(set(ids)) != len(ids) or any(not 0 <= marker_id < 1000 for marker_id in ids):
                raise ValueError('Enter distinct marker IDs from 0 to 999.')
            values['marker_ids'] = ids
            pen = [float(value) for value in values['pen_offset_mm'].split(',')]
            if len(pen) != 3 or not np.isfinite(pen).all():
                raise ValueError('Enter three finite pen-tip coordinates.')
            values['pen_offset_mm'] = pen
            values['solver'] = self.solver.currentData()
            self.calibration = CalibrationWindow(values)
        except (InvalidTopicNameException, ValueError, RuntimeError) as error:
            QMessageBox.warning(self, 'Check calibration settings', str(error))
            return

        self.calibration.destroyed.connect(self.show)
        self.calibration.show()
        self.hide()


class CalibrationWindow(QWidget):
    def __init__(self, settings):
        super().__init__()
        self.setWindowTitle('UR5 camera calibration')
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.resize(960, 840)
        self.settings = settings
        self.node = CameraNode(settings)
        self.node.set_stationary_capture(True)
        self.executor = SingleThreadedExecutor()
        self.executor.add_node(self.node)
        self.gate = CaptureGate(
            settings['hold_seconds'], settings['new_view_distance_mm'] / 1000,
            settings['new_view_angle_deg'],
        )
        self.samples, self.touches, self.errors = [], {}, {}
        self.review_frame = self.solution = self.body_from_optical = None
        self.capturing_review = False
        self.last_frame = self.last_evaluated = self.preview_frame = None
        self.generation = self.node.generation

        layout = QVBoxLayout(self)
        self.preview = QLabel('Waiting for color image')
        self.preview.setMinimumSize(480, 280)
        self.preview.setAlignment(Qt.AlignCenter)
        layout.addWidget(self.preview, 1)
        self.stream_status = QLabel()
        layout.addWidget(self.stream_status)
        self.capture_status = QLabel()
        layout.addWidget(self.capture_status)
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        layout.addWidget(self.progress)

        self.steps = QTabWidget()
        layout.addWidget(self.steps)
        board = self.add_step('1. Board views', 'Move to a new viewpoint, click Capture board view, then hold still.')
        touches = self.add_step('2. Pen touches', 'Install the pen. Select each marker and record a touch at its center.')
        solve_step = self.add_step('3. Solve', 'Solve once the target view count and all calibration touches are recorded.')
        review = self.add_step('4. Review and save', 'Show all markers, capture a review image, then record fresh pen touches after solving.')
        self.steps.currentChanged.connect(self.change_step)

        self.stationary = QPushButton('Capture board view')
        self.stationary.setCheckable(True)
        self.stationary.toggled.connect(self.stationary_capture)
        self.count = QLabel()
        self.sample_picker = QComboBox()
        self.remove = QPushButton('Discard selected view')
        self.remove.clicked.connect(self.discard_view)
        self.add_row(board, self.stationary, self.count, self.sample_picker, self.remove)

        self.markers = QComboBox()
        self.touch = QPushButton('Record calibration touch')
        self.touch.clicked.connect(self.record_touch)
        self.solve_button = QPushButton('Solve')
        self.solve_button.clicked.connect(self.solve)
        self.add_row(touches, self.markers, self.touch)
        solve_step.addWidget(self.solve_button)
        self.readiness = QLabel()
        solve_step.addWidget(self.readiness)
        self.result = QLabel()
        self.result.setWordWrap(True)
        self.result.setTextInteractionFlags(Qt.TextSelectableByMouse)
        solve_step.addWidget(self.result)

        self.reserve = QPushButton('Capture review image')
        self.reserve.clicked.connect(self.start_review)
        self.show_review = QCheckBox('Show captured review image')
        self.show_review.toggled.connect(self.show_frame)
        self.review_status = QLabel()
        self.add_row(review, self.reserve, self.show_review)
        review.addWidget(self.review_status)
        self.review_markers = QComboBox()
        self.review_touch = QPushButton('Record review touch')
        self.review_touch.clicked.connect(self.record_review_touch)
        self.save = QPushButton('Save candidate YAML…')
        self.save.clicked.connect(self.save_result)
        self.add_row(review, self.review_markers, self.review_touch, self.save)
        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(['Marker', 'Fit touch', 'ΔX (mm)', 'ΔY (mm)', 'ΔZ (mm)', 'Error (mm)'])
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.setMaximumHeight(155)
        review.addWidget(self.table)

        self.touch_status = QLabel()
        touches.addWidget(self.touch_status)
        for step in (board, touches, solve_step):
            step.addStretch()
        self.refresh()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.timer.start(30)

    @staticmethod
    def add_row(layout, *widgets):
        row = QHBoxLayout()
        for widget in widgets:
            row.addWidget(widget)
        layout.addLayout(row)

    def add_step(self, title, instruction):
        page = QWidget()
        layout = QVBoxLayout(page)
        label = QLabel(instruction)
        label.setWordWrap(True)
        layout.addWidget(label)
        self.steps.addTab(page, title)
        return layout

    def change_step(self, index):
        self.stationary.setChecked(False)
        self.show_review.setChecked(index == 3 and self.review_frame is not None)

    def stationary_capture(self, enabled):
        if not enabled:
            self.capturing_review = False
        self.reserve.setText('Cancel review capture' if self.capturing_review else 'Capture review image')
        self.stationary.setText('Cancel board capture' if enabled else 'Capture board view')
        self.gate.reset()
        self.last_evaluated = self.last_frame
        self.progress.setValue(0)
        self.capture_status.setText('Hold still' if enabled else '')
        if enabled:
            self.show_review.setChecked(False)

    def tick(self):
        if not rclpy.ok():
            self.close()
            return

        # Pump subscriptions and TF from Qt without a second event thread.
        for _ in range(10):
            self.executor.spin_once(timeout_sec=0)

        self.last_frame = self.node.poll()
        self.stream_status.setText(self.node.status)
        if self.node.generation != self.generation:
            self.generation = self.node.generation
            self.gate.reset()
            self.last_evaluated = None
            self.progress.setValue(0)

        self.show_frame()
        self.update_review_controls()
        if not self.stationary.isChecked():
            return
        frame = self.last_frame
        if frame is None:
            self.gate.reset()
            self.progress.setValue(0)
            self.capture_status.setText(self.node.status)
            return
        if frame is self.last_evaluated:
            return

        if (
            self.last_evaluated is not None
            and frame.received - self.last_evaluated.received > MAX_PAIR_AGE
        ):
            self.gate.reset()
        self.last_evaluated = frame
        if self.capturing_review:
            missing = sorted(set(self.settings['marker_ids']) - frame.centers.keys())
            if missing or any(frame.stamp == sample.stamp for sample in self.samples):
                self.gate.reset()
                self.progress.setValue(0)
                message = f'Show review markers {missing}' if missing else 'Waiting for a fresh review frame'
                self.capture_status.setText(message)
                return
        try:
            pose = self.node.stationary_pose()
        except ValueError as error:
            self.gate.reset()
            self.progress.setValue(0)
            self.capture_status.setText(str(error))
            return
        frame = replace(frame, view=View(pose, frame.centers), stationary=True)
        progress, status = self.gate.observe(
            frame.received, frame.view.base_from_tool, frame.corners,
            [] if self.capturing_review else [sample.view.base_from_tool for sample in self.samples],
        )
        self.progress.setValue(round(progress * 100))
        self.capture_status.setText(status)
        if progress == 1.0:
            if self.capturing_review:
                self.freeze_review(frame)
                return
            self.node.profile = frame.profile
            self.samples.append(frame)
            self.stationary.setChecked(False)
            self.invalidate_solution()
            self.capture_status.setText(f'Captured view {len(self.samples)}')
            self.refresh()
            self.sample_picker.setCurrentIndex(self.sample_picker.count() - 1)

    def show_frame(self):
        frame = self.review_frame if self.show_review.isChecked() else self.last_frame
        if frame is self.preview_frame:
            return
        self.preview_frame = frame
        if frame is None:
            self.preview.clear()
            self.preview.setText(self.node.status)
            return
        rgb = cv2.cvtColor(frame.image, cv2.COLOR_BGR2RGB)
        image = QImage(rgb.data, rgb.shape[1], rgb.shape[0], rgb.strides[0], QImage.Format_RGB888)
        pixmap = QPixmap.fromImage(image)
        self.preview.setPixmap(pixmap.scaled(self.preview.size(), Qt.KeepAspectRatio, Qt.SmoothTransformation))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.preview_frame = None
        self.show_frame()

    def discard_view(self):
        index = self.sample_picker.currentIndex()
        if index < 0:
            return
        self.stationary.setChecked(False)
        del self.samples[index]
        self.invalidate_solution()
        if not self.samples and self.review_frame is None:
            self.node.profile = None
        self.refresh()

    def marker_ids(self):
        return sorted({marker_id for sample in self.samples for marker_id in sample.centers})

    @staticmethod
    def fill_markers(combo, ids):
        selected = combo.currentData()
        combo.clear()
        for marker_id in ids:
            combo.addItem(str(marker_id), marker_id)
        if selected in ids:
            combo.setCurrentIndex(combo.findData(selected))

    def refresh(self):
        ids = self.marker_ids()
        target, count = self.settings['target_views'], len(self.samples)
        self.count.setText(f'{count} / {target} accepted views')
        selected = self.sample_picker.currentIndex()
        self.sample_picker.clear()
        for index, sample in enumerate(self.samples, start=1):
            ids_text = ", ".join(map(str, sorted(sample.centers)))
            label = " · stationary" if sample.stationary else ""
            self.sample_picker.addItem(f'View {index} · markers {ids_text}{label}')
        if selected >= 0:
            self.sample_picker.setCurrentIndex(min(selected, count - 1))
        self.remove.setEnabled(bool(count))
        self.fill_markers(self.markers, ids)
        self.touch.setEnabled(bool(ids))
        missing = sorted(set(ids) - self.touches.keys())
        self.touch_status.setText(
            "Still needed: " + ", ".join(map(str, missing)) if missing
            else "All pen touches recorded" if ids else "Capture board views to populate the marker list"
        )
        remaining = []
        if count < target:
            remaining.append(f'{target - count} more views')
        if missing:
            remaining.append(f'pen touches for markers {", ".join(map(str, missing))}')
        self.readiness.setText('Still needed: ' + ' · '.join(remaining) if remaining else 'Ready to solve')
        self.solve_button.setEnabled(not remaining and self.solution is None)
        self.save.setEnabled(self.solution is not None)
        self.update_review_controls()
        self.update_table()

    def update_review_controls(self):
        self.show_review.setEnabled(self.review_frame is not None)
        ready = self.solution is not None and self.review_frame is not None
        self.review_touch.setEnabled(ready)
        self.review_markers.setEnabled(ready)

    def update_table(self):
        used_ids = self.marker_ids()
        ids = self.settings['marker_ids'] if self.review_frame is not None else used_ids
        self.table.setRowCount(len(ids))
        for row, marker_id in enumerate(ids):
            touch = 'Recorded' if marker_id in self.touches else 'Needed'
            values = [str(marker_id), touch if marker_id in used_ids else '—']
            error = self.errors.get(marker_id)
            if error is not None:
                values.extend(f'{value * 1000:+.2f}' for value in error)
                values.append(f'{np.linalg.norm(error) * 1000:.2f}')
            values.extend([''] * (6 - len(values)))
            for column, value in enumerate(values):
                self.table.setItem(row, column, QTableWidgetItem(value))

        if self.review_frame is None:
            self.review_status.setText('Capture a fresh review image with all configured markers visible.')
        elif self.errors:
            self.review_status.setText(
                f'Review touches {len(self.errors)} / {len(self.settings["marker_ids"])}'
            )
        else:
            self.review_status.setText('Review image captured. Solve, then record fresh touches for review.')

    def record_touch(self):
        self.stationary.setChecked(False)
        try:
            pose = self.node.stationary_pose()
        except (TransformException, ValueError) as error:
            QMessageBox.warning(self, 'Robot pose unavailable', str(error))
            return
        self.touches[self.markers.currentData()] = pose
        self.invalidate_solution()
        self.refresh()
        self.select_next(self.markers, self.touches)

    @staticmethod
    def select_next(combo, recorded):
        for index in range(combo.count()):
            if combo.itemData(index) not in recorded:
                combo.setCurrentIndex(index)
                break

    def invalidate_solution(self):
        self.solution = self.body_from_optical = None
        self.errors.clear()
        self.result.clear()

    def solve(self):
        self.stationary.setChecked(False)
        try:
            result = solve(
                [sample.view for sample in self.samples], self.touches,
                np.asarray(self.settings['pen_offset_mm']) / 1000, self.settings['solver'],
            )
        except (ValueError, np.linalg.LinAlgError) as error:
            QMessageBox.warning(self, 'Cannot solve calibration', str(error))
            return
        self.solution = result
        try:
            self.body_from_optical = self.node.body_from_optical()
        except (TransformException, ValueError):
            self.body_from_optical = None
        optical = result.tool_from_optical
        xyz = ', '.join(f'{value:.2f}' for value in optical[:3, 3] * 1000)
        angles = Rotation.from_matrix(optical[:3, :3]).as_euler('xyz', degrees=True)
        rpy = ', '.join(f'{value:.2f}' for value in angles)
        pen = ', '.join(f'{value:.2f}' for value in result.pen_in_tool * 1000)
        self.result.setText(
            f'{self.settings["optical_frame"]} in {self.settings["tool_frame"]}\n'
            f'Position XYZ (mm) {xyz}\nRoll, pitch, yaw (°) {rpy}\nFitted pen tip XYZ (mm) {pen}'
        )
        if self.review_frame is not None:
            self.show_review.setChecked(True)
        self.refresh()

    def start_review(self):
        if self.capturing_review:
            self.stationary.setChecked(False)
            return
        self.stationary.setChecked(False)
        self.capturing_review = True
        self.stationary.setChecked(True)

    def freeze_review(self, frame):
        self.stationary.setChecked(False)
        self.review_frame = frame
        self.capture_status.setText('Review image captured')
        self.node.profile = self.review_frame.profile
        self.errors.clear()
        self.fill_markers(self.review_markers, self.settings['marker_ids'])
        if self.solution is not None:
            self.show_review.setChecked(True)
        self.refresh()

    def record_review_touch(self):
        try:
            pose = self.node.stationary_pose()
        except (TransformException, ValueError) as error:
            QMessageBox.warning(self, 'Robot pose unavailable', str(error))
            return
        marker_id = self.review_markers.currentData()
        self.errors[marker_id] = review_error(self.review_frame.view, marker_id, pose, self.solution)
        self.update_table()
        self.select_next(self.review_markers, self.errors)

    def save_result(self):
        filename, _ = QFileDialog.getSaveFileName(
            self, 'Save candidate', 'camera_extrinsics_candidate.yaml', 'YAML (*.yaml *.yml)',
            options=QFileDialog.DontConfirmOverwrite,
        )
        if not filename:
            return
        mount = self.body_from_optical
        if mount is None:
            try:
                mount = self.node.body_from_optical()
            except (TransformException, ValueError):
                QMessageBox.warning(
                    self, 'Camera mount TF unavailable',
                    'Saving the optical pose. The camera body-to-optical TF is needed to export the workcell mount.',
                )
        try:
            save_candidate(filename, self.solution, self.settings, mount, self.errors, len(self.samples))
        except FileExistsError:
            QMessageBox.warning(self, 'Choose a new file', 'The selected YAML already exists.')
        except (OSError, ValueError, yaml.YAMLError) as error:
            QMessageBox.warning(self, 'Cannot save candidate', str(error))
        else:
            self.readiness.setText(f'Saved candidate to {filename}')

    def closeEvent(self, event):
        self.timer.stop()
        self.executor.shutdown()
        self.node.destroy_node()
        super().closeEvent(event)


def main(args=None):
    rclpy.init(args=args)
    app = QApplication(remove_ros_args(args=sys.argv))
    rclpy.get_default_context().on_shutdown(app.quit)
    try:
        try:
            window = SetupWindow()
        except (OSError, ValueError, yaml.YAMLError) as error:
            QMessageBox.critical(None, 'Cannot load calibration settings', str(error))
            return 1
        window.show()
        return app.exec_()
    finally:
        rclpy.try_shutdown()
