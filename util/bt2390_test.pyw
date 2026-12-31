#!/usr/bin/env python3
"""Copy a BT.2390 roll-off as 1024 luminance values to the clipboard."""

import importlib
import os
import sys
import traceback

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from qtpy.QtCore import Qt
from qtpy.QtWidgets import (
    QApplication,
    QDoubleSpinBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QSlider,
    QWidget,
)

from displaycal.color import colormath as cm


def get_bt2390_values(min_lum, max_lum, lb, lw, output_offset):
    """Return the luminance values in cd/m2, one per line."""
    bt2390 = cm.BT2390(min_lum * (1 - output_offset), max_lum, lb, lw)
    txt = ""
    for i in range(1024):
        txt += "%f\n" % cm.convert_range(
            cm.special_pow(bt2390.apply(i / 1023.0), -2084) * 10000,
            0,
            max_lum,
            min_lum * output_offset,
            max_lum,
        )
    return txt


def luminance_ctrl(minimum, value, step, decimals):
    ctrl = QDoubleSpinBox()
    ctrl.setDecimals(decimals)
    ctrl.setRange(minimum, 10000.0)
    ctrl.setSingleStep(step)
    ctrl.setValue(value)
    ctrl.setAlignment(Qt.AlignRight)
    return ctrl


class Window(QWidget):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("BT.2390 Test")
        self.min_lum = luminance_ctrl(0.0, 0.0, 0.0001, 4)
        self.max_lum = luminance_ctrl(100.0, 10000.0, 0.1, 1)
        self.lb = luminance_ctrl(0.0, 0.0, 0.0001, 4)
        self.lw = luminance_ctrl(100.0, 10000.0, 0.1, 1)
        self.output_offset = QSlider(Qt.Horizontal)
        self.output_offset.setRange(0, 100)
        offset_label = QLabel("0")
        self.output_offset.valueChanged.connect(
            lambda value: offset_label.setText(str(value))
        )
        offset_row = QHBoxLayout()
        offset_row.addWidget(self.output_offset)
        offset_row.addWidget(offset_label)
        reload_button = QPushButton("Reload colormath module")
        reload_button.clicked.connect(lambda: importlib.reload(cm))
        copy_button = QPushButton("Copy BT.2390 values")
        copy_button.clicked.connect(self.copy_values)

        layout = QFormLayout(self)
        layout.addRow("", reload_button)
        layout.addRow("Target display minimum black luminance cd/m\u00b2", self.min_lum)
        layout.addRow("Output offset %", offset_row)
        layout.addRow("Target display peak white luminance cd/m\u00b2", self.max_lum)
        layout.addRow("Mastering display minimum black luminance cd/m\u00b2", self.lb)
        layout.addRow("Mastering display peak white luminance cd/m\u00b2", self.lw)
        layout.addRow("", copy_button)

    def copy_values(self):
        try:
            txt = get_bt2390_values(
                self.min_lum.value(),
                self.max_lum.value(),
                self.lb.value(),
                self.lw.value(),
                self.output_offset.value() / 100.0,
            )
        except Exception:
            QMessageBox.critical(self, "Exception", traceback.format_exc())
        else:
            QApplication.clipboard().setText(txt)


if __name__ == "__main__":
    app = QApplication(sys.argv)
    window = Window()
    window.show()
    sys.exit(app.exec())
