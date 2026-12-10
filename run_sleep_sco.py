"""
# Nap_in_the_vineyard - V1 - 26/08/2026 - Adapted by Marine Thieux (UR2NF-CRCN/LN2T - ULB), built for python => 3.9

Based on Combrisson E, Vallat R, Eichenlaub J-B, O’Reilly C,Lajnef T, Guillot A, Ruby P and Jerbi K (2017).  
         Sleep: An Open-Source Python Software for Visualization, Analysis, and Staging of Sleep Data. Front. Neuroinform. 11:60.  
         doi:10.3389/fninf.2017.00060 
"""

from __future__ import annotations

import argparse
import csv
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Sequence

import mne
import numpy as np
from sleep_scoring.gui import Sleep


STAGE_MAPPING = {
    "W": 0,
    "WAKE": 0,
    "N1": 1,
    "N2": 2,
    "N3": 3,
    "R": 4,
    "REM": 4,
    "ART": -1,
    "A": -1,
    "U": -1,
    "UNKNOWN": -1,
}
EEG_CHANNEL_RENAME = {
    "eegch1": "T9",
    "eegch2": "Fp1",
    "eegch3": "Fp2",
    "eegch4": "T10",
}


def read_recording(edf_path: str | os.PathLike[str]) -> tuple[np.ndarray, float, list[str], datetime | None]:
    path = Path(edf_path).expanduser()
    if not path.is_file():
        raise FileNotFoundError(f"EDF file not found: {path}")

    raw = mne.io.read_raw(path, preload=True)
    if "eeg" in path.name.lower() and "tsss" not in path.name.lower():
        rename = {
            old: new
            for old, new in EEG_CHANNEL_RENAME.items()
            if old in raw.ch_names
        }
        if rename:
            raw.rename_channels(rename)
            raw.set_montage(
                mne.channels.make_standard_montage("standard_1020"),
                on_missing="warn",
            )

    return (
        raw.get_data().astype(np.float32),
        float(raw.info["sfreq"]),
        list(raw.info["ch_names"]),
        raw.info["meas_date"],
    )


def csv_to_hypnogram(
    csv_path: str | os.PathLike[str],
    sf: float,
    edf_start_time: datetime | None,
    n_samples: int,
    epoch_duration: float = 30,
    csv_to_edf_offset_hours: float = 1,
) -> np.ndarray:
    path = Path(csv_path).expanduser()
    if not path.is_file():
        raise FileNotFoundError(f"Hypnogram CSV not found: {path}")
    if edf_start_time is None:
        raise ValueError("The EDF has no measurement start time; CSV alignment is unavailable.")
    if sf <= 0 or epoch_duration <= 0 or n_samples < 0:
        raise ValueError("sf, epoch_duration, and n_samples must be valid positive values.")

    if path.suffix.lower() == ".txt":
        with path.open() as text_file:
            text_values = [
                line.split()[0]
                for line in text_file
                if line.strip() and not line.lstrip().startswith("#")
            ]
        if not text_values:
            raise ValueError("Hypnogram text file is empty.")

        def parse_stage(value: str) -> int:
            label = value.strip().upper()
            if label in STAGE_MAPPING:
                return STAGE_MAPPING[label]
            try:
                numeric = float(label)
            except ValueError as error:
                raise ValueError(f"Invalid sleep stage in text file: {value}") from error
            if not np.isfinite(numeric) or numeric not in {-1, 0, 1, 2, 3, 4}:
                raise ValueError(f"Invalid sleep stage in text file: {value}")
            return int(numeric)

        text_stages = np.asarray([parse_stage(value) for value in text_values], dtype = np.int16)
        if len(text_stages) == n_samples:
            return text_stages
        hypnogram = np.repeat(text_stages, round(sf * epoch_duration))
        if len(hypnogram) < n_samples:
            hypnogram = np.pad(hypnogram, (0, n_samples - len(hypnogram)), constant_values = -1)
        return hypnogram[:n_samples]

    with path.open(newline = "") as csv_file:
        rows = list(csv.reader(csv_file))
    if not rows:
        raise ValueError("Hypnogram CSV is empty.")

    header = [column.strip() for column in rows[0]]
    required_columns = {"sleep_stage", "timestamps"}
    missing_columns = required_columns.difference(header)
    if missing_columns:
        # Converted hypnograms contain one numeric stage per sample and no header.
        if len(header) == 1:
            sample_values = [row[0].strip() for row in rows if row]
            try:
                sample_stages = np.asarray(sample_values, dtype = np.float64)
            except ValueError as error:
                raise ValueError(
                    "Sample-level hypnogram contains invalid stage values."
                ) from error
            if not np.isfinite(sample_stages).all():
                raise ValueError("Sample-level hypnogram contains invalid stage values.")
            hypnogram = sample_stages.astype(np.int16)
            if len(hypnogram) < n_samples:
                hypnogram = np.pad(
                    hypnogram, (0, n_samples - len(hypnogram)), constant_values = -1
                )
            return hypnogram[:n_samples]
        missing = ", ".join(sorted(missing_columns))
        raise ValueError(f"CSV is missing required column(s): {missing}")

    timestamp_index = header.index("timestamps")
    stage_index = header.index("sleep_stage")
    timestamped_rows = []
    for row in rows[1:]:
        if len(row) <= max(timestamp_index, stage_index):
            continue
        try:
            timestamp = float(row[timestamp_index])
        except ValueError:
            continue
        if np.isfinite(timestamp):
            timestamped_rows.append((timestamp, row[stage_index]))
    if not timestamped_rows:
        raise ValueError("No valid timestamps found in CSV.")

    csv_start = datetime.fromtimestamp(
        timestamped_rows[0][0],
        tz=timezone.utc,
    )
    hypnogram_start = csv_start + timedelta(hours = csv_to_edf_offset_hours)
    if edf_start_time.tzinfo is None:
        edf_start_time = edf_start_time.replace(tzinfo = timezone.utc)
    offset_samples = round((hypnogram_start - edf_start_time).total_seconds() * sf)

    stages = np.asarray(
        [STAGE_MAPPING.get(stage.strip().upper(), -1) for _, stage in timestamped_rows],
        dtype=np.int16,
    )
    samples_per_epoch = round(sf * epoch_duration)
    hypnogram = np.repeat(stages, samples_per_epoch)

    if offset_samples > 0:
        hypnogram = np.concatenate((np.full(offset_samples, -1, dtype=np.int16), hypnogram))
    elif offset_samples < 0:
        hypnogram = hypnogram[abs(offset_samples):]

    if len(hypnogram) < n_samples:
        hypnogram = np.pad(hypnogram, (0, n_samples - len(hypnogram)), constant_values = -1)
    return hypnogram[:n_samples]


def select_file(title: str, file_filter: str) -> str | None:
    from PyQt5.QtWidgets import QApplication, QFileDialog

    app = QApplication.instance() or QApplication([])
    selected, _ = QFileDialog.getOpenFileName(None, title, "", file_filter)
    del app
    return selected or None


def select_output_directory(start_directory: str | os.PathLike[str]) -> str | None:
    from PyQt5.QtWidgets import QApplication, QDialog, QFileDialog

    app = QApplication.instance() or QApplication([])
    dialog = QFileDialog(None, "Choose output folder")
    dialog.setOption(QFileDialog.DontUseNativeDialog)
    dialog.setFileMode(QFileDialog.Directory)
    dialog.setOption(QFileDialog.ShowDirsOnly, True)
    dialog.setDirectory(str(Path(start_directory).expanduser()))
    dialog.setLabelText(QFileDialog.FileName, "Folder for all exported files:")
    dialog.setLabelText(QFileDialog.Accept, "Use this folder")
    selected = ""
    if dialog.exec_() == QDialog.Accepted:
        selected_files = dialog.selectedFiles()
        selected = selected_files[0] if selected_files else ""
    del app
    return selected or None


def configure_output_directory(output_directory: str | os.PathLike[str]) -> None:
    from sleep_scoring.gui.sleep.interface.ui_elements import ui_menu, ui_screenshot
    from sleep_scoring.io import dialog_save

    output_path = Path(output_directory).expanduser().resolve()
    if not output_path.is_dir():
        raise NotADirectoryError(f"Output directory does not exist: {output_path}")

    def save_in_output_directory(
        parent,
        name: str = "Save file",
        default: str = "file",
        allext: str | Sequence[str] = ("All files (*.*)",),
    ) -> str:
        default_name = Path(default).name or "file"
        return dialog_save(parent, name, str(output_path / default_name), allext)

    ui_menu.dialog_save = save_in_output_directory
    ui_screenshot.dialog_save = save_in_output_directory


def configure_baseline_parameters(sleep_gui: Sleep) -> None:
    amplitude = 70.0

    sleep_gui._fcn_select_all_chan()
    sleep_gui._PanAmpAuto.setChecked(False)
    sleep_gui._PanAmpSym.setChecked(True)
    sleep_gui._fcn_chan_auto_amp()
    sleep_gui._fcn_chan_sym_amp()
    sleep_gui._PanAllAmpMax.setMaximum(
        max(amplitude, sleep_gui._PanAllAmpMax.maximum())
    )
    for channel_amplitude in sleep_gui._ymaxSpin:
        channel_amplitude.setMaximum(
            max(amplitude, channel_amplitude.maximum())
        )
    sleep_gui._PanAllAmpMax.setValue(amplitude)
    sleep_gui._fcn_all_amp()

    sleep_gui._SigFiltFrom.setValue(0.3)
    sleep_gui._SigFiltTo.setValue(30.0)
    sleep_gui._SigFiltBand.setCurrentText("bandpass")
    sleep_gui._SigFiltDisp.setCurrentText("filter")
    sleep_gui._SigFiltChan.setCurrentIndex(0)
    sleep_gui._SigFilt.setChecked(True)
    sleep_gui._fcn_filt_band()
    sleep_gui._fcn_filt_viz()
    sleep_gui._fcn_sig_processing()

    sleep_gui._slAbsTime.setChecked(True)
    sleep_gui._slGrid.setChecked(True)
    sleep_gui._PanHypnoColor.setChecked(True)
    sleep_gui._fcn_slider_move()
    sleep_gui._fcn_grid_toggle()
    sleep_gui._fcn_set_hypno_color()
    sleep_gui._HypW.setMaximumHeight(120)
    sleep_gui._hypLabel.setMaximumHeight(120)
    sleep_gui._TimeAxisW.setMaximumHeight(70)


def configure_drag_annotations(sleep_gui: Sleep) -> None:
    from PyQt5 import QtWidgets
    from vispy.scene.visuals import Polygon
    from vispy.visuals.filters import Alpha

    table = sleep_gui._AnnotateTable
    # Keep annotation table rows aligned with the row-indexed time markers.
    table.setSortingEnabled(False)
    label_row = QtWidgets.QHBoxLayout()
    label_row.addWidget(
        QtWidgets.QLabel("Label for EEG drag annotations:", sleep_gui.tab)
    )
    label_selector = QtWidgets.QComboBox(sleep_gui.tab)
    label_selector.setEditable(True)
    label_selector.setInsertPolicy(QtWidgets.QComboBox.NoInsert)
    label_selector.addItem("ME")
    label_selector.setCurrentText("ME")
    label_selector.setToolTip(
        "Choose or type the label to use for click-and-drag annotations."
    )
    label_row.addWidget(label_selector)
    sleep_gui.verticalLayout_11.insertLayout(0, label_row)

    annotation_regions = []
    displayed_intervals: tuple[tuple[float, float], ...] | None = None

    def update_annotation_regions() -> None:
        nonlocal displayed_intervals
        intervals = []
        for row in range(table.rowCount()):
            start_item, end_item = table.item(row, 0), table.item(row, 1)
            if start_item is None or end_item is None:
                continue
            try:
                start = float(start_item.text())
                end = float(end_item.text())
            except ValueError:
                continue
            if not np.isfinite(start) or not np.isfinite(end):
                continue
            if start != end:
                intervals.append((min(start, end), max(start, end)))

        current_intervals = tuple(intervals)
        if current_intervals == displayed_intervals:
            return

        for region in annotation_regions:
            region.parent = None
        annotation_regions.clear()
        displayed_intervals = current_intervals

        for channel_index, parent in enumerate(sleep_gui._chan.node):
            channel_data = sleep_gui._data[channel_index]
            y_min = min(
                float(np.min(channel_data)),
                float(sleep_gui._ylims[channel_index, 0]),
            )
            y_max = max(
                float(np.max(channel_data)),
                float(sleep_gui._ylims[channel_index, 1]),
            )
            for start, end in current_intervals:
                region = Polygon(
                    [
                        (start, y_min, 0.0),
                        (end, y_min, 0.0),
                        (end, y_max, 0.0),
                        (start, y_max, 0.0),
                    ],
                    color="#f4c542",
                    border_color=None,
                    parent=parent,
                )
                region.attach(Alpha(0.35))
                annotation_regions.append(region)

    table.itemChanged.connect(update_annotation_regions)
    table.model().rowsInserted.connect(update_annotation_regions)
    table.model().rowsRemoved.connect(update_annotation_regions)

    def add_annotation(start: float, end: float) -> None:
        label = label_selector.currentText().strip()
        if not label:
            return

        row = table.rowCount()
        table.insertRow(row)
        table.setItem(row, 0, QtWidgets.QTableWidgetItem(f"{start:.3f}"))
        table.setItem(row, 1, QtWidgets.QTableWidgetItem(f"{end:.3f}"))
        table.setItem(row, 2, QtWidgets.QTableWidgetItem(label))
        sleep_gui._annot_mark = np.append(
            sleep_gui._annot_mark,
            (start + end) / 2,
        )
        if label_selector.findText(label) < 0:
            label_selector.addItem(label)
            label_selector.setCurrentText(label)
        sleep_gui.QuickSettings.setCurrentIndex(5)
        sleep_gui._fcn_slider_move()

    def connect_drag_handlers(canvas) -> None:
        drag_start: float | None = None

        def time_at_x(x: float) -> float | None:
            width = float(canvas.size[0])
            if width <= 0:
                return None
            x = min(max(float(x), 0.0), width)
            start = sleep_gui._SlVal.value() * sleep_gui._SigSlStep.value()
            duration = sleep_gui._SigWin.value()
            return start + duration * x / width

        def on_mouse_press(event) -> None:
            nonlocal drag_start
            if (
                not sleep_gui._is_left_click(event)
                or sleep_gui._is_modifier(event, "Control")
                or sleep_gui._slMagnify.isChecked()
            ):
                drag_start = None
                return
            drag_start = time_at_x(event.pos[0])

        def on_mouse_release(event) -> None:
            nonlocal drag_start
            start = drag_start
            drag_start = None
            if start is None or not sleep_gui._is_left_click(event):
                return
            end = time_at_x(event.pos[0])
            if end is None or abs(end - start) < 0.05:
                return
            add_annotation(min(start, end), max(start, end))

        canvas.events.mouse_press.connect(on_mouse_press)
        canvas.events.mouse_release.connect(on_mouse_release)

    for channel_canvas in sleep_gui._chanCanvas:
        connect_drag_handlers(channel_canvas.canvas)


def create_yasa_detection_function(
    sleep_gui: Sleep,
    method: str,
) -> Callable[..., np.ndarray]:
    import yasa

    detector_name, include_stages = {
        "Spindles": ("spindles_detect", (1, 2, 3)),
        "Slow waves": ("sw_detect", (2, 3)),
    }[method]
    yasa_detector = getattr(yasa, detector_name)

    def detect_with_yasa(
        data: np.ndarray,
        sf: float,
        time: np.ndarray,
        hypno: np.ndarray,
    ) -> np.ndarray:
        hypnogram = np.asarray(hypno)
        if not sleep_gui._yasa_hypnogram_loaded and not np.any(
            hypnogram != 0
        ):
            hypnogram = None
        else:
            hypnogram = hypnogram.astype(np.int16, copy=False)

        if hypnogram is not None and not np.isin(
            hypnogram,
            include_stages,
        ).any():
            return np.empty((0, 2), dtype=int)

        results = yasa_detector(
            data,
            sf=float(sf),
            hypno=hypnogram,
            include=include_stages,
            verbose=False,
        )
        if results is None:
            return np.empty((0, 2), dtype=int)

        summary = results.summary()
        if summary.empty:
            return np.empty((0, 2), dtype=int)

        sample_times = np.asarray(time, dtype=float)
        start_times = summary["Start"].to_numpy(dtype=float)
        end_times = summary["End"].to_numpy(dtype=float)
        start_indices = np.rint(
            (start_times - sample_times[0]) * sf
        ).astype(int)
        end_indices = np.rint(
            (end_times - sample_times[0]) * sf
        ).astype(int)
        start_indices = np.clip(start_indices, 0, len(data) - 1)
        end_indices = np.clip(end_indices, 0, len(data) - 1)
        if np.any(end_indices < start_indices):
            raise ValueError("YASA returned an event ending before it starts.")
        return np.column_stack((start_indices, end_indices))

    return detect_with_yasa


def configure_yasa_detections(
    sleep_gui: Sleep,
    hypnogram_loaded: bool,
) -> None:
    from PyQt5 import QtWidgets

    detector_row = QtWidgets.QWidget(sleep_gui.groupBox_2)
    detector_layout = QtWidgets.QHBoxLayout(detector_row)
    detector_layout.setContentsMargins(0, 0, 0, 0)
    detector_label = QtWidgets.QLabel("Algorithm:", detector_row)
    detector_selector = QtWidgets.QComboBox(detector_row)
    detector_selector.addItems(["Original", "YASA"])
    detector_selector.setToolTip(
        "Choose the original sleep_scoring detector or YASA."
    )
    detector_layout.addWidget(detector_label)
    detector_layout.addWidget(detector_selector)
    sleep_gui.verticalLayout_26.insertWidget(1, detector_row)

    def update_detector_visibility() -> None:
        detector_row.setVisible(
            sleep_gui._ToolDetectType.currentText()
            in ("Spindles", "Slow waves")
        )

    sleep_gui._ToolDetectType.currentIndexChanged.connect(
        update_detector_visibility
    )
    update_detector_visibility()

    sleep_gui._yasa_hypnogram_loaded = hypnogram_loaded
    original_load_hypno = sleep_gui._load_hypno

    def load_hypnogram_with_tracking(
        *args: object,
        **kwargs: object,
    ) -> object:
        previous_hypnogram = sleep_gui._hypno
        result = original_load_hypno(*args, **kwargs)
        if sleep_gui._hypno is not previous_hypnogram:
            sleep_gui._yasa_hypnogram_loaded = True
        return result

    sleep_gui._load_hypno = load_hypnogram_with_tracking
    sleep_gui.menuLoadHypno.triggered.disconnect()
    sleep_gui.menuLoadHypno.triggered.connect(load_hypnogram_with_tracking)

    original_get_detection_function = sleep_gui._fcn_get_detection_function

    def get_detection_function(method: str) -> Callable[..., np.ndarray]:
        if (
            detector_selector.currentText() == "YASA"
            and method in ("Spindles", "Slow waves")
        ):
            return create_yasa_detection_function(sleep_gui, method)

        return original_get_detection_function(method)

    sleep_gui._fcn_get_detection_function = get_detection_function


def export_all_detections_csv(
    sleep_gui: Sleep,
    filename: str | os.PathLike[str],
) -> None:
    time = np.asarray(sleep_gui._time)
    hypnogram = np.asarray(sleep_gui._hypno)
    sampling_frequency = float(sleep_gui._sf)
    stage_names = {
        -1: "ART",
        0: "Wake",
        1: "N1",
        2: "N2",
        3: "N3",
        4: "REM",
        5: "ART",
    }

    with Path(filename).open("w", newline="", encoding="utf-8") as output_file:
        writer = csv.writer(output_file)
        writer.writerow(
            [
                "Channel",
                "Event type",
                "Event number",
                "Start time (s)",
                "End time (s)",
                "Duration (s)",
                "Sleep stage",
            ]
        )
        for (channel, event_type), detection in sleep_gui._detect.dict.items():
            indices = np.asarray(detection["index"])
            if not indices.size:
                continue
            if indices.ndim != 2 or indices.shape[1] != 2:
                raise ValueError(
                    f"Unexpected detection indices for {channel} {event_type}."
                )
            for event_number, (start_index, end_index) in enumerate(
                indices, start=1
            ):
                start_index, end_index = int(start_index), int(end_index)
                if (
                    start_index < 0
                    or end_index < start_index
                    or end_index >= len(time)
                    or start_index >= len(hypnogram)
                    or end_index >= len(hypnogram)
                ):
                    raise ValueError(
                        f"Detection indices are outside the recording for "
                        f"{channel} {event_type}."
                    )

                start_time = float(time[start_index])
                end_time = float(time[end_index])
                stage_code = int(hypnogram[start_index])
                writer.writerow(
                    [
                        channel,
                        event_type,
                        event_number,
                        f"{start_time:.6f}",
                        f"{end_time:.6f}",
                        f"{(end_index - start_index) / sampling_frequency:.6f}",
                        stage_names.get(stage_code, str(stage_code)),
                    ]
                )


def configure_detection_csv_export(sleep_gui: Sleep) -> None:
    from PyQt5 import QtWidgets
    from sleep_scoring.gui.sleep.interface.ui_elements import ui_menu

    def save_all_detections_csv() -> None:
        filename = ui_menu.dialog_save(
            sleep_gui,
            "Save all detections as CSV",
            "detections.csv",
            "CSV files (*.csv)",
        )
        if not filename:
            return
        csv_path = Path(filename)
        if csv_path.suffix.casefold() != ".csv":
            csv_path = csv_path.with_suffix(".csv") if csv_path.suffix else Path(
                f"{csv_path}.csv"
            )
        export_all_detections_csv(sleep_gui, csv_path)

    action = QtWidgets.QAction("All detections (CSV)", sleep_gui)
    action.triggered.connect(save_all_detections_csv)
    sleep_gui.menuSaveDetections.addAction(action)


def configure_detection_signal_annotations(sleep_gui: Sleep) -> None:
    from vispy.scene.visuals import Polygon
    from vispy.visuals.filters import Alpha

    colors = {
        "Spindles": "#ed75b5",
        "REM": "#36a7c8",
        "K-complexes": "#9b82d4",
        "Slow waves": "#5288cf",
        "Muscle twitches": "#55a875",
        "Peaks": "#d2a52c",
    }
    time = np.asarray(sleep_gui._time)
    regions = []
    displayed_events: tuple[tuple[str, str, int, int, int], ...] | None = None
    event_visibility: dict[tuple[str, str], bool] = {}

    def hide_original_detection_marks() -> None:
        sleep_gui._detect.hyp.visible = False
        for visual in (
            *sleep_gui._detect.line.values(),
            *sleep_gui._detect.peaks.values(),
        ):
            visual.visible = False

    def refresh_regions() -> None:
        nonlocal displayed_events
        hide_original_detection_marks()
        events = []
        for (channel, event_type), detection in sleep_gui._detect.dict.items():
            if not event_visibility.get((channel, event_type), True):
                continue
            indices = np.asarray(detection["index"])
            if not indices.size:
                continue
            channel_index = sleep_gui._channels.index(channel)
            for start_index, end_index in indices:
                start_index, end_index = int(start_index), int(end_index)
                if (
                    start_index < 0
                    or end_index < start_index
                    or end_index >= len(time)
                ):
                    continue
                events.append(
                    (channel, event_type, channel_index, start_index, end_index)
                )

        current_events = tuple(events)
        if current_events == displayed_events:
            return

        for region in regions:
            region.parent = None
        regions.clear()
        displayed_events = current_events

        for channel, event_type, channel_index, start_index, end_index in current_events:
            start = float(time[start_index])
            end = float(time[end_index])
            if end <= start:
                half_width = max(0.05, 0.5 / float(sleep_gui._sf))
                start = max(float(time[0]), start - half_width)
                end = min(float(time[-1]), end + half_width)
                if end <= start:
                    continue

            channel_data = sleep_gui._data[channel_index]
            y_min = min(
                float(np.min(channel_data)),
                float(sleep_gui._ylims[channel_index, 0]),
            )
            y_max = max(
                float(np.max(channel_data)),
                float(sleep_gui._ylims[channel_index, 1]),
            )
            region = Polygon(
                [
                    (start, y_min, 0.0),
                    (end, y_min, 0.0),
                    (end, y_max, 0.0),
                    (start, y_max, 0.0),
                ],
                color=colors.get(event_type, "#a0a0a0"),
                border_color=None,
                parent=sleep_gui._chan.node[channel_index],
            )
            region.attach(Alpha(0.3))
            regions.append(region)

    def on_detection_visibility_toggled() -> None:
        channel, event_type = sleep_gui._get_current_chan_type()
        if channel and event_type:
            visible = sleep_gui._DetectViz.isChecked()
            event_visibility[(channel, event_type)] = visible
            sleep_gui._DetectLocations.setEnabled(visible)
        refresh_regions()

    original_switch_location = sleep_gui._fcn_run_switch_location

    def switch_location_with_regions(*args):
        result = original_switch_location(*args)
        channel, event_type = sleep_gui._get_current_chan_type()
        if channel and event_type:
            visible = event_visibility.get((channel, event_type), True)
            sleep_gui._DetectViz.setChecked(visible)
            sleep_gui._DetectLocations.setEnabled(visible)
        refresh_regions()
        return result

    original_line_report = sleep_gui._loc_line_report

    def line_report_with_regions(*args, **kwargs):
        result = original_line_report(*args, **kwargs)
        channel, event_type = sleep_gui._get_current_chan_type()
        if channel and event_type:
            visible = event_visibility.get((channel, event_type), True)
            sleep_gui._DetectViz.setChecked(visible)
            sleep_gui._DetectLocations.setEnabled(visible)
        refresh_regions()
        return result

    sleep_gui._fcn_run_switch_location = switch_location_with_regions
    sleep_gui._DetectChanSw.currentIndexChanged.disconnect()
    sleep_gui._DetectChanSw.currentIndexChanged.connect(switch_location_with_regions)
    sleep_gui._DetectViz.clicked.connect(on_detection_visibility_toggled)
    sleep_gui._loc_line_report = line_report_with_regions
    refresh_regions()


def launch(
    edf_path: str | os.PathLike[str],
    hypnogram_path: str | os.PathLike[str] | None = None,
    epoch_duration: float = 30,
    csv_to_edf_offset_hours: float = 1,
    output_directory: str | os.PathLike[str] | None = None,
) -> None:
    if output_directory is not None:
        configure_output_directory(output_directory)

    data, sf, channels, edf_start_time = read_recording(edf_path)
    hypnogram = np.zeros(data.shape[1], dtype = np.int16)
    if hypnogram_path is not None:
        hypnogram = csv_to_hypnogram(
            hypnogram_path,
            sf,
            edf_start_time,
            data.shape[1],
            epoch_duration,
            csv_to_edf_offset_hours,
        )

    from PyQt5.QtWidgets import QApplication

    app = QApplication.instance()
    owns_app = app is None
    if owns_app:
        app = QApplication(sys.argv)
    sleep_gui = Sleep(data=data, sf=sf, channels=channels, hypno=hypnogram)
    sleep_gui.setWindowTitle(Path(edf_path).name)
    if edf_start_time is not None:
        start_time_utc = (
            edf_start_time.replace(tzinfo=timezone.utc)
            if edf_start_time.tzinfo is None
            else edf_start_time.astimezone(timezone.utc)
        )
        sleep_gui._toffset = (
            start_time_utc.hour * 3600
            + start_time_utc.minute * 60
            + start_time_utc.second
            + start_time_utc.microsecond / 1_000_000
        )
    configure_baseline_parameters(sleep_gui)
    configure_drag_annotations(sleep_gui)
    configure_yasa_detections(sleep_gui, hypnogram_path is not None)
    configure_detection_csv_export(sleep_gui)
    configure_detection_signal_annotations(sleep_gui)
    sleep_gui.show()
    if owns_app:
        sys.exit(app.exec_())


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description = __doc__)
    parser.add_argument("edf", nargs = "?", help = "EDF recording; omit to choose it in a file dialog")
    parser.add_argument("--hypnogram", help = "optional CSV hypnogram")
    parser.add_argument("--epoch-duration", type = float, default = 30, help = "hypnogram epoch duration in seconds (default: 30)")
    parser.add_argument("--csv-to-edf-offset-hours", type = float, default = 1, help = "timestamp correction (default: 1)")
    return parser


def main(argv: Sequence[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    edf_path = args.edf or select_file(
        "Choose an EEG recording file (EDF, BDF, BrainVision, etc.)",
        "EEG recordings (*.edf *.bdf *.gdf *.vhdr *.eeg *.cnt *.set *.egi *.rec *.trc);;All files (*)",
    )
    if not edf_path:
        print("No EDF selected.")
        return

    hypnogram_path = args.hypnogram
    if hypnogram_path is None:
        hypnogram_path = select_file(
            "Choose an existing hypnogram (CSV or TXT); Cancel to continue without one",
            "Hypnograms (*.csv *.txt);;CSV files (*.csv);;Text files (*.txt);;All files (*)",
        )

    output_directory = select_output_directory(Path(edf_path).expanduser().parent)
    if output_directory is None:
        print("No output folder selected; application not launched.")
        return

    launch(
        edf_path,
        hypnogram_path,
        args.epoch_duration,
        args.csv_to_edf_offset_hours,
        output_directory,
    )


if __name__ == "__main__":
    main()
