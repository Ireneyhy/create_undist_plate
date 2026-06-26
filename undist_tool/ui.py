from __future__ import annotations

import sys
import traceback
from pathlib import Path

try:
    from PySide6 import QtCore, QtGui, QtWidgets
except ImportError:
    try:
        from PySide2 import QtCore, QtGui, QtWidgets
    except ImportError as exc:
        raise ImportError("Install PySide6 or PySide2 to run the UI.") from exc

try:
    import qdarktheme
except ImportError:
    qdarktheme = None

from .config import default_config_path, load_config, ocio_config_path
from .flowpt_client import ShotgunFunctionFlowPTClient
from .job_builder import JobBuilder
from .models import PlateData
from .nuke_runner import NukeRunner
from .path_utils import has_plate_files
from .validator import Validator


OUTPUTS = ("exr", "jpg", "thumbnail", "txt")
PLATE_COLORSPACES = ("ACES2065-1", "ACEScg")


def _format_exception(exc: BaseException) -> str:
    return "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))


def _friendly_exception_message(exc: BaseException) -> str:
    message = str(exc).strip()
    if message:
        return message
    return exc.__class__.__name__


class ShotLoadWorker(QtCore.QObject):
    log = QtCore.Signal(str)
    loaded = QtCore.Signal(object)
    failed = QtCore.Signal(str)

    def __init__(self, config_path: str):
        super().__init__()
        self.config_path = config_path

    @QtCore.Slot()
    def run(self) -> None:
        try:
            config = load_config(Path(self.config_path))
            client = ShotgunFunctionFlowPTClient(config=config)
            sequences = client.list_sequences()
            shots = client.list_shots()
            self.loaded.emit({"sequences": sequences, "shots": shots})
        except BaseException as exc:
            self.log.emit(_format_exception(exc))
            self.failed.emit(_friendly_exception_message(exc))


class ReelLoadWorker(QtCore.QObject):
    log = QtCore.Signal(str)
    loaded = QtCore.Signal(object)
    failed = QtCore.Signal(str)

    def __init__(self, config_path: str, shot: object):
        super().__init__()
        self.config_path = config_path
        self.shot = shot

    @QtCore.Slot()
    def run(self) -> None:
        try:
            config = load_config(Path(self.config_path))
            client = ShotgunFunctionFlowPTClient(config=config)
            reels = client.get_reels_for_shot(self.shot)
            self.loaded.emit(
                {
                    "reels": reels,
                    "plate_field": client.plate_path_field,
                    "stmap_field": client.stmap_field,
                }
            )
        except BaseException as exc:
            self.log.emit(_format_exception(exc))
            self.failed.emit(_friendly_exception_message(exc))


class SingleJobWorker(QtCore.QObject):
    log = QtCore.Signal(str)
    finished = QtCore.Signal(bool, str)

    def __init__(
        self,
        config_path: str,
        shot: str,
        reel: str,
        colorspace: str,
        outputs: list[str],
        render_target: str,
    ):
        super().__init__()
        self.config_path = config_path
        self.shot = shot
        self.reel = reel
        self.colorspace = colorspace
        self.outputs = outputs
        self.render_target = render_target

    @QtCore.Slot()
    def run(self) -> None:
        try:
            self.log.emit(f"設定を読み込み中: {self.config_path}")
            config = load_config(Path(self.config_path))
            config["plate_colorspace"] = self.colorspace

            self.log.emit(f"プレート情報を取得中: {self.shot}")
            client = ShotgunFunctionFlowPTClient(config=config)
            plate_data = client.get_plate_data(self.shot, self.reel or None)
            self._log_plate_data(plate_data)

            validator = Validator(config)
            validation = validator.validate(plate_data, outputs=self.outputs)
            if validation.messages:
                for message in validation.messages:
                    self.log.emit(f"{message.level}: {message.message}")
            else:
                self.log.emit("検証: OK")

            if validation.has_errors:
                self.finished.emit(False, "検証に失敗しました。")
                return

            builder = JobBuilder(config)
            job = builder.build(
                plate_data,
                version=None,
                outputs=self.outputs,
            )
            job_json = builder.write_job(job)
            self.log.emit(f"ジョブJSONを書き出しました: {job_json}")
            for label, path in job.output_paths.items():
                self.log.emit(f"{label.upper()}: {path}")
            self.log.emit(f"NK: {job.nuke_script_path}")

            runner = NukeRunner(config)
            if self.render_target == "deadline":
                self.log.emit("Submitting to Deadline...")
                result = runner.submit_to_deadline(job_json)
                self.log.emit("DEADLINE: " + " ".join(result.command))
                if result.output:
                    self.log.emit(result.output.rstrip())
                if result.returncode != 0:
                    self.finished.emit(False, f"Deadline送信に失敗しました。終了コード: {result.returncode}")
                    return
                suffix = f" Job ID: {result.job_id}" if result.job_id else ""
                self.finished.emit(True, "Submitted to Deadline." + suffix)
            else:
                self.log.emit("ローカルNukeレンダーを開始")
                result = runner.run(job_json)
                self.log.emit("COMMAND: " + " ".join(result.command))
                if result.returncode != 0:
                    self.finished.emit(False, f"Nukeが失敗しました。終了コード: {result.returncode}")
                    return
                self.finished.emit(True, "ローカルNukeレンダーが完了しました。")
        except Exception as exc:
            self.log.emit(traceback.format_exc())
            self.finished.emit(False, str(exc))

    def _log_plate_data(self, plate_data: PlateData) -> None:
        self.log.emit(f"プレート: {plate_data.plate_path}")
        self.log.emit(f"STMap: {plate_data.stmap_path}")
        self.log.emit(f"プレートカラースペース: {plate_data.colorspace}")
        if plate_data.frame_range:
            self.log.emit(
                f"フレーム範囲: {plate_data.frame_range.first}-{plate_data.frame_range.last}"
            )
        if plate_data.width and plate_data.height:
            self.log.emit(f"解像度: {plate_data.width}x{plate_data.height}")
        if plate_data.tc_in or plate_data.tc_out:
            self.log.emit(f"タイムコード: {plate_data.tc_in or ''}-{plate_data.tc_out or ''}")


class QueueJobWorker(QtCore.QObject):
    log = QtCore.Signal(str)
    finished = QtCore.Signal(bool, str)

    def __init__(
        self,
        config_path: str,
        queue_items: list[dict],
        colorspace: str,
        outputs: list[str],
    ):
        super().__init__()
        self.config_path = config_path
        self.queue_items = queue_items
        self.colorspace = colorspace
        self.outputs = outputs

    @QtCore.Slot()
    def run(self) -> None:
        try:
            config = load_config(Path(self.config_path))
            config["plate_colorspace"] = self.colorspace
            client = ShotgunFunctionFlowPTClient(config=config)
            validator = Validator(config)
            builder = JobBuilder(config)
            runner = NukeRunner(config)

            submitted = 0
            failures: list[str] = []
            for index, item in enumerate(self.queue_items, start=1):
                shot = str(item.get("shot") or "")
                reel = str(item.get("reel") or "")
                label = f"{shot} / {reel}"
                self.log.emit(f"[{index}/{len(self.queue_items)}] 取得中: {label}")
                try:
                    plate_data = client.get_plate_data(shot, reel or None)
                    validation = validator.validate(plate_data, outputs=self.outputs)
                    for message in validation.messages:
                        self.log.emit(f"{label}: {message.level}: {message.message}")
                    if validation.has_errors:
                        failures.append(f"{label}: 検証に失敗")
                        continue

                    job = builder.build(plate_data, version=None, outputs=self.outputs)
                    job_json = builder.write_job(job)
                    self.log.emit(f"{label}: ジョブJSONを書き出しました {job_json}")
                    result = runner.submit_to_deadline(job_json)
                    self.log.emit(f"{label}: DEADLINE {' '.join(result.command)}")
                    if result.output:
                        self.log.emit(result.output.rstrip())
                    if result.returncode != 0:
                        failures.append(f"{label}: Deadline送信に失敗しました。終了コード: {result.returncode}")
                        continue
                    submitted += 1
                    suffix = f" ({result.job_id})" if result.job_id else ""
                    self.log.emit(f"{label}: 送信しました{suffix}")
                except Exception as exc:
                    self.log.emit(traceback.format_exc())
                    failures.append(f"{label}: {exc}")

            if failures:
                self.finished.emit(False, f"Deadlineジョブ {submitted}/{len(self.queue_items)} 件を送信しました。失敗: {len(failures)} 件")
            else:
                self.finished.emit(True, f"Deadlineジョブを {submitted} 件送信しました。")
        except Exception as exc:
            self.log.emit(traceback.format_exc())
            self.finished.emit(False, str(exc))


class MainWindow(QtWidgets.QMainWindow):
    def __init__(self, default_config: str | None = None):
        super().__init__()
        self._thread: QtCore.QThread | None = None
        self._worker: QtCore.QObject | None = None
        self._startup_shot_thread: QtCore.QThread | None = None
        self._startup_shot_worker: ShotLoadWorker | None = None
        self._loading_shots = False
        self._loading_reels = False
        self._shots: list[dict] = []
        self._sequences: list[dict] = []
        self._reels: list[dict] = []
        self._main_client: ShotgunFunctionFlowPTClient | None = None
        self._main_client_config_path: str = ""
        self._reels_cache: dict[str, dict] = {}
        self._pending_selection: dict[str, str] | None = None
        self._deadline_queue: list[dict] = []
        self._active_render_target = ""
        self._plate_path_field = "sg_platefilepath"
        self._stmap_field = "_derived_stmap_source"

        self.setWindowTitle("Create Undist Plate")
        self.resize(980, 720)

        central = QtWidgets.QWidget()
        self.setCentralWidget(central)

        layout = QtWidgets.QVBoxLayout(central)
        layout.setContentsMargins(18, 18, 18, 18)
        layout.setSpacing(14)

        form_panel = QtWidgets.QFrame()
        form_panel.setObjectName("Panel")
        form_layout = QtWidgets.QVBoxLayout(form_panel)
        form_layout.setContentsMargins(16, 16, 16, 16)
        form_layout.setSpacing(12)
        layout.addWidget(form_panel)

        config_row = QtWidgets.QHBoxLayout()
        resolved_default_config = default_config or str(default_config_path())
        self.config_edit = QtWidgets.QLineEdit(resolved_default_config)
        self.config_edit.setPlaceholderText(str(default_config_path()))
        browse_button = QtWidgets.QPushButton("参照")
        browse_button.clicked.connect(self._browse_config)
        self.reload_button = QtWidgets.QPushButton("ShotGrid再読み込み")
        self.reload_button.clicked.connect(self._load_shots)
        config_row.addWidget(self._label("設定"), 0)
        config_row.addWidget(self.config_edit, 1)
        config_row.addWidget(browse_button, 0)
        config_row.addWidget(self.reload_button, 0)
        form_layout.addLayout(config_row)

        ocio_row = QtWidgets.QHBoxLayout()
        self.ocio_edit = QtWidgets.QLineEdit()
        self.ocio_edit.setReadOnly(True)
        self.ocio_edit.setObjectName("OcioPath")
        ocio_row.addWidget(self._label("OCIO"), 0)
        ocio_row.addWidget(self.ocio_edit, 1)
        form_layout.addLayout(ocio_row)
        self._refresh_ocio_display()

        input_grid = QtWidgets.QGridLayout()
        input_grid.setHorizontalSpacing(12)
        input_grid.setVerticalSpacing(10)
        self.shot_search_edit = QtWidgets.QLineEdit()
        self.shot_search_edit.setPlaceholderText("ショットを絞り込み")
        self.shot_search_edit.textChanged.connect(self._filter_shots)
        self.sequence_combo = QtWidgets.QComboBox()
        self.sequence_combo.setMaxVisibleItems(14)
        self.sequence_combo.currentIndexChanged.connect(self._sequence_selection_changed)
        self.shot_combo = QtWidgets.QComboBox()
        self.shot_combo.setMaxVisibleItems(18)
        self.shot_combo.currentIndexChanged.connect(self._shot_selection_changed)
        self._configure_combo_scroll(self.sequence_combo)
        self._configure_combo_scroll(self.shot_combo)
        self.reel_table = QtWidgets.QTableWidget(0, 3)
        self.reel_table.setHorizontalHeaderLabels(["リール", "プレート", "STMap"])
        self.reel_table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        self.reel_table.setSelectionMode(QtWidgets.QAbstractItemView.SingleSelection)
        self.reel_table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        self.reel_table.verticalHeader().setVisible(False)
        self.reel_table.itemSelectionChanged.connect(self._reel_selection_changed)
        self.colorspace_combo = QtWidgets.QComboBox()
        self.colorspace_combo.addItems(PLATE_COLORSPACES)
        self.sequence_combo.setMinimumWidth(360)
        self.sequence_combo.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Fixed)
        self.shot_combo.setMinimumWidth(360)
        self.shot_combo.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Fixed)
        self.shot_search_edit.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Fixed)
        input_grid.setColumnStretch(0, 0)
        input_grid.setColumnStretch(1, 1)
        input_grid.addWidget(self._label("検索"), 0, 0)
        input_grid.addWidget(self.shot_search_edit, 0, 1)
        input_grid.addWidget(self._label("Sequence"), 1, 0)
        input_grid.addWidget(self.sequence_combo, 1, 1)
        input_grid.addWidget(self._label("Shot"), 2, 0)
        input_grid.addWidget(self.shot_combo, 2, 1)
        input_grid.addWidget(self._label("Plate colorspace"), 3, 0)
        input_grid.addWidget(self.colorspace_combo, 3, 1)
        form_layout.addLayout(input_grid)

        self.reel_table.setMinimumHeight(128)
        self.reel_table.horizontalHeader().setStretchLastSection(True)
        self.reel_table.horizontalHeader().setSectionResizeMode(0, QtWidgets.QHeaderView.ResizeToContents)
        self.reel_table.horizontalHeader().setSectionResizeMode(1, QtWidgets.QHeaderView.Stretch)
        self.reel_table.horizontalHeader().setSectionResizeMode(2, QtWidgets.QHeaderView.Stretch)
        form_layout.addWidget(self.reel_table)

        queue_add_row = QtWidgets.QHBoxLayout()
        self.add_queue_button = QtWidgets.QPushButton("キューに入れる")
        self.add_queue_button.clicked.connect(self._add_selected_to_queue)
        queue_add_row.addStretch(1)
        queue_add_row.addWidget(self.add_queue_button)
        form_layout.addLayout(queue_add_row)

        self.queue_table = QtWidgets.QTableWidget(0, 3)
        self.queue_table.setHorizontalHeaderLabels(["ショット", "リール", "プレート"])
        self.queue_table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        self.queue_table.setSelectionMode(QtWidgets.QAbstractItemView.SingleSelection)
        self.queue_table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        self.queue_table.verticalHeader().setVisible(False)
        self.queue_table.itemSelectionChanged.connect(self._queue_selection_changed)
        self.queue_table.setMinimumHeight(190)
        self.queue_table.setMaximumHeight(260)
        self.queue_table.horizontalHeader().setSectionResizeMode(0, QtWidgets.QHeaderView.ResizeToContents)
        self.queue_table.horizontalHeader().setSectionResizeMode(1, QtWidgets.QHeaderView.ResizeToContents)
        self.queue_table.horizontalHeader().setSectionResizeMode(2, QtWidgets.QHeaderView.Stretch)
        form_layout.addWidget(self.queue_table)

        queue_edit_row = QtWidgets.QHBoxLayout()
        queue_edit_row.addStretch(1)
        self.remove_queue_button = QtWidgets.QPushButton("削除")
        self.remove_queue_button.clicked.connect(self._remove_selected_queue_item)
        self.clear_queue_button = QtWidgets.QPushButton("キューをクリア")
        self.clear_queue_button.clicked.connect(self._clear_deadline_queue)
        queue_edit_row.addWidget(self.remove_queue_button)
        queue_edit_row.addWidget(self.clear_queue_button)
        form_layout.addLayout(queue_edit_row)

        outputs_row = QtWidgets.QHBoxLayout()
        outputs_row.addWidget(self._label("出力"), 0)
        self.output_checks: dict[str, QtWidgets.QCheckBox] = {}
        for output in OUTPUTS:
            checkbox = QtWidgets.QCheckBox(output.upper() if output != "thumbnail" else "Thumbnail")
            checkbox.setChecked(True)
            checkbox.stateChanged.connect(self._refresh_output_preview)
            self.output_checks[output] = checkbox
            outputs_row.addWidget(checkbox, 0)
        outputs_row.addStretch(1)
        form_layout.addLayout(outputs_row)

        self.output_table = QtWidgets.QTableWidget(0, 2)
        self.output_table.setHorizontalHeaderLabels(["出力", "パス"])
        self.output_table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        self.output_table.setSelectionMode(QtWidgets.QAbstractItemView.SingleSelection)
        self.output_table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        self.output_table.verticalHeader().setVisible(False)
        self.output_table.setMinimumHeight(116)
        self.output_table.setMaximumHeight(160)
        self.output_table.horizontalHeader().setSectionResizeMode(0, QtWidgets.QHeaderView.ResizeToContents)
        self.output_table.horizontalHeader().setSectionResizeMode(1, QtWidgets.QHeaderView.Stretch)
        form_layout.addWidget(self.output_table)

        action_row = QtWidgets.QHBoxLayout()
        action_row.addStretch(1)
        self.deadline_button = QtWidgets.QPushButton("Submit to Deadline")
        self.deadline_button.clicked.connect(self._submit_to_deadline)
        self.local_render_button = QtWidgets.QPushButton("Render Locally (1 item)")
        self.local_render_button.clicked.connect(self._render_locally)
        action_row.addWidget(self.deadline_button)
        action_row.addWidget(self.local_render_button)
        form_layout.addLayout(action_row)

        self.status_label = QtWidgets.QLabel("準備完了")
        self.status_label.setObjectName("StatusLabel")
        layout.addWidget(self.status_label)

        self.log_edit = QtWidgets.QPlainTextEdit()
        self.log_edit.setReadOnly(True)
        self.log_edit.setLineWrapMode(self._plain_text_no_wrap())
        layout.addWidget(self.log_edit, 1)

        self._apply_dark_theme()
        QtCore.QTimer.singleShot(0, self._load_shots_on_startup)

    def _label(self, text: str) -> QtWidgets.QLabel:
        label = QtWidgets.QLabel(text)
        label.setObjectName("FieldLabel")
        return label

    def _refresh_ocio_display(self) -> None:
        """Show the OCIO config Nuke will inherit from the OCIO env var.

        It is read-only because colour management comes from the launcher
        environment, not this tool; flag when it is unset or missing on disk so a
        wrong/absent config is caught before a render rather than after."""
        path = ocio_config_path()
        if not path:
            self.ocio_edit.setText("未設定 (OCIO 環境変数なし)")
            self.ocio_edit.setToolTip("OCIO 環境変数が設定されていません。ランチャーの設定を確認してください。")
        elif not Path(path).exists():
            self.ocio_edit.setText(f"{Path(path).name}  (見つかりません)")
            self.ocio_edit.setToolTip(f"OCIO 環境変数のパスが存在しません: {path}")
        else:
            self.ocio_edit.setText(Path(path).name)
            self.ocio_edit.setToolTip(path)
        self.ocio_edit.setCursorPosition(0)

    def _plain_text_no_wrap(self):
        no_wrap = getattr(QtWidgets.QPlainTextEdit, "NoWrap", None)
        if no_wrap is not None:
            return no_wrap
        return QtWidgets.QPlainTextEdit.LineWrapMode.NoWrap

    def _scroll_bar_as_needed(self):
        value = getattr(QtCore.Qt, "ScrollBarAsNeeded", None)
        if value is not None:
            return value
        return QtCore.Qt.ScrollBarPolicy.ScrollBarAsNeeded

    def _configure_combo_scroll(self, combo: QtWidgets.QComboBox) -> None:
        combo.view().setVerticalScrollBarPolicy(self._scroll_bar_as_needed())

    def _browse_config(self) -> None:
        path, _selected_filter = QtWidgets.QFileDialog.getOpenFileName(
            self,
            "設定ファイルを選択",
            self.config_edit.text() or str(Path.cwd()),
            "YAML files (*.yaml *.yml);;All files (*)",
        )
        if path:
            self.config_edit.setText(path)
            self._load_shots()

    def _load_shots_on_startup(self) -> None:
        if self._startup_shot_thread is not None or self._loading_shots:
            return
        self._loading_shots = True
        if hasattr(self, "reload_button"):
            self.reload_button.setEnabled(False)
        self._pending_selection = self._capture_current_selection()
        self._reels_cache.clear()
        self._main_client = None
        self._main_client_config_path = ""
        self.status_label.setText("ShotGrid 再読み込み中...")
        self._startup_shot_thread = QtCore.QThread(self)
        self._startup_shot_worker = ShotLoadWorker(self.config_edit.text().strip() or str(default_config_path()))
        self._startup_shot_worker.moveToThread(self._startup_shot_thread)
        self._startup_shot_thread.started.connect(self._startup_shot_worker.run)
        self._startup_shot_worker.log.connect(self._append_log)
        self._startup_shot_worker.loaded.connect(self._shots_loaded)
        self._startup_shot_worker.failed.connect(self._shot_load_failed)
        self._startup_shot_worker.loaded.connect(self._startup_shot_thread.quit)
        self._startup_shot_worker.failed.connect(self._startup_shot_thread.quit)
        self._startup_shot_worker.loaded.connect(self._startup_shot_worker.deleteLater)
        self._startup_shot_worker.failed.connect(self._startup_shot_worker.deleteLater)
        self._startup_shot_thread.finished.connect(self._startup_shot_thread.deleteLater)
        self._startup_shot_thread.finished.connect(self._clear_startup_shot_thread)
        self._startup_shot_thread.start()

    def _load_shots(self) -> None:
        self._load_shots_on_startup()

    def _clear_startup_shot_thread(self) -> None:
        self._startup_shot_thread = None
        self._startup_shot_worker = None
        self._loading_shots = False
        if hasattr(self, "reload_button"):
            self.reload_button.setEnabled(True)

    @QtCore.Slot(object)
    def _shots_loaded(self, payload: object) -> None:
        if isinstance(payload, dict):
            self._sequences = list(payload.get("sequences") or [])
            self._shots = list(payload.get("shots") or [])
        else:
            self._sequences = []
            self._shots = list(payload)
        self._populate_sequences()
        self._filter_shots(self.shot_search_edit.text())
        self.status_label.setText(f"ショットを {len(self._shots)} 件読み込みました。")

    @QtCore.Slot(str)
    def _shot_load_failed(self, message: str) -> None:
        self._pending_selection = None
        self.status_label.setText("ShotGridのショット読み込みに失敗しました。")
        QtWidgets.QMessageBox.warning(self, "Create Undist Plate", message)

    def _populate_sequences(self) -> None:
        desired = (self._pending_selection or {}).get("sequence", "")
        selected = desired or self.sequence_combo.currentText()
        self.sequence_combo.blockSignals(True)
        self.sequence_combo.clear()
        self.sequence_combo.addItem("すべてのシーケンス", "")
        for sequence in self._sequences:
            code = self._sequence_code(sequence)
            if code:
                self.sequence_combo.addItem(code, sequence)
        if selected:
            index = self.sequence_combo.findText(selected)
            if index >= 0:
                self.sequence_combo.setCurrentIndex(index)
        elif self.sequence_combo.count() > 1:
            self.sequence_combo.setCurrentIndex(1)
        self.sequence_combo.blockSignals(False)

    def _sequence_selection_changed(self, _index: int) -> None:
        self._filter_shots(self.shot_search_edit.text())

    def _filter_shots(self, text: str) -> None:
        desired_shot = (self._pending_selection or {}).get("shot", "")
        selected = desired_shot or self.shot_combo.currentText()
        selected_sequence = self.sequence_combo.currentData()
        selected_sequence_code = self._sequence_code(selected_sequence) if isinstance(selected_sequence, dict) else ""
        query = text.strip().lower()
        self.shot_combo.blockSignals(True)
        self.shot_combo.clear()
        for shot in self._shots:
            code = str(shot.get("code") or "")
            sequence = self._shot_sequence(shot)
            if selected_sequence_code and sequence != selected_sequence_code:
                continue
            if not query or query in code.lower():
                self.shot_combo.addItem(code, shot)
        if selected:
            index = self.shot_combo.findText(selected)
            if index >= 0:
                self.shot_combo.setCurrentIndex(index)
        self.shot_combo.blockSignals(False)
        self._shot_selection_changed(self.shot_combo.currentIndex())

    def _shot_sequence(self, shot: dict) -> str:
        return str(shot.get("_sequence_code") or "")

    def _sequence_code(self, sequence: object) -> str:
        if isinstance(sequence, dict):
            return str(sequence.get("code") or sequence.get("name") or "")
        return str(sequence or "")

    def _shot_selection_changed(self, index: int) -> None:
        shot = self.shot_combo.currentText().strip()
        shot_data = self.shot_combo.currentData()
        if index < 0 or not shot:
            self._clear_reel_table()
            self._refresh_output_preview()
            return
        self._load_reels(shot_data if isinstance(shot_data, dict) else shot, shot)

    def _load_reels(self, shot: object, shot_label: str) -> None:
        if self._loading_reels:
            return

        cache_key = self._reel_cache_key(shot, shot_label)
        cached = self._reels_cache.get(cache_key) if cache_key else None
        if cached is not None:
            self._reels_loaded(cached)
            return

        self._loading_reels = True
        self.status_label.setText(f"{shot_label} のリールを読み込み中...")
        QtWidgets.QApplication.setOverrideCursor(QtCore.Qt.WaitCursor)
        self._clear_reel_table()
        self._reels = []
        try:
            client = self._get_main_client()
            payload = {
                "reels": client.get_reels_for_shot(shot),
                "plate_field": client.plate_path_field,
                "stmap_field": client.stmap_field,
            }
            if cache_key:
                self._reels_cache[cache_key] = payload
            self._reels_loaded(payload)
        except BaseException as exc:
            self._append_log(_format_exception(exc))
            self._reel_load_failed(_friendly_exception_message(exc))
        finally:
            QtWidgets.QApplication.restoreOverrideCursor()
            self._loading_reels = False

    def _reel_cache_key(self, shot: object, shot_label: str) -> str:
        if isinstance(shot, dict):
            shot_id = shot.get("id")
            if shot_id:
                return f"id:{shot_id}"
            code = shot.get("code")
            if code:
                return f"code:{code}"
        return f"code:{shot_label}" if shot_label else ""

    def _get_main_client(self) -> ShotgunFunctionFlowPTClient:
        config_path = self.config_edit.text().strip() or str(default_config_path())
        if self._main_client is None or self._main_client_config_path != config_path:
            config = load_config(Path(config_path))
            self._main_client = ShotgunFunctionFlowPTClient(config=config)
            self._main_client_config_path = config_path
            self._reels_cache.clear()
        return self._main_client

    @QtCore.Slot(object)
    def _reels_loaded(self, payload: object) -> None:
        if isinstance(payload, dict):
            self._reels = list(payload.get("reels") or [])
            self._plate_path_field = str(payload.get("plate_field") or self._plate_path_field)
            self._stmap_field = str(payload.get("stmap_field") or self._stmap_field)
        else:
            self._reels = list(payload)
        self.reel_table.blockSignals(True)
        self._clear_reel_table()
        self.reel_table.setRowCount(len(self._reels))
        for row, reel in enumerate(self._reels):
            code = str(reel.get("code") or "")
            for column in range(3):
                if column == 0:
                    display = code
                    tooltip = code
                    state = "ok"
                else:
                    kind = "plate" if column == 1 else "stmap"
                    display, tooltip, state = self._reel_path_display(reel, kind)
                item = QtWidgets.QTableWidgetItem(display)
                item.setToolTip(tooltip)
                item.setData(QtCore.Qt.UserRole, reel)
                self._style_path_state_item(item, state)
                self.reel_table.setItem(row, column, item)
        self.reel_table.blockSignals(False)
        target_row = 0
        desired_reel = (self._pending_selection or {}).get("reel", "")
        if desired_reel:
            for row, reel in enumerate(self._reels):
                if str(reel.get("code") or "") == desired_reel:
                    target_row = row
                    break
        self._pending_selection = None
        if self._reels:
            self.reel_table.selectRow(target_row)
        else:
            self._reel_selection_changed()
        self.status_label.setText(f"リールを {len(self._reels)} 件読み込みました。")
        self._refresh_output_preview()
        self._update_action_buttons()

    @QtCore.Slot(str)
    def _reel_load_failed(self, message: str) -> None:
        self._pending_selection = None
        self.status_label.setText("ShotGridのリール読み込みに失敗しました。")
        QtWidgets.QMessageBox.warning(self, "Create Undist Plate", message)

    def _capture_current_selection(self) -> dict[str, str]:
        sequence = self.sequence_combo.currentText().strip() if hasattr(self, "sequence_combo") else ""
        shot = self.shot_combo.currentText().strip() if hasattr(self, "shot_combo") else ""
        reel = ""
        if hasattr(self, "reel_table"):
            selected = self._selected_reel()
            if isinstance(selected, dict):
                reel = str(selected.get("code") or "")
        return {"sequence": sequence, "shot": shot, "reel": reel}

    def _clear_reel_table(self) -> None:
        self.reel_table.clearContents()
        self.reel_table.setRowCount(0)
        self._refresh_output_preview()
        self._update_action_buttons()

    def _reel_path_value(self, reel: dict, resolved_key: str, source_field: str) -> str:
        value = reel.get(resolved_key) or ""
        return str(value) if value else ""

    def _reel_source_value(self, reel: dict, source_field: str) -> str:
        value = reel.get(source_field)
        if isinstance(value, dict):
            for key in (
                "local_path",
                "local_path_linux",
                "local_path_windows",
                "local_path_mac",
                "content",
                "url",
                "name",
            ):
                if value.get(key):
                    return str(value[key]).strip()
            return ""
        return str(value).strip() if value is not None else ""

    def _reel_path_state(self, reel: dict, kind: str) -> tuple[str, str, str]:
        if kind == "plate":
            source = self._reel_source_value(reel, self._plate_path_field)
            resolved = self._reel_path_value(reel, "_resolved_plate_path", self._plate_path_field)
            exists = has_plate_files(resolved) if resolved else False
            label = "プレート"
        else:
            source = self._reel_source_value(reel, self._stmap_field)
            resolved = self._reel_path_value(reel, "_resolved_stmap_path", self._stmap_field)
            exists = Path(resolved).exists() if resolved else False
            label = "STMap"

        if not source:
            return source, resolved, "missing_shotgrid"
        if not resolved or not exists:
            return source, resolved, "missing_path"
        return source, resolved, "ok"

    def _reel_path_display(self, reel: dict, kind: str) -> tuple[str, str, str]:
        source, resolved, state = self._reel_path_state(reel, kind)
        label = "プレート" if kind == "plate" else "STMap"
        if state == "missing_shotgrid":
            return "SG未設定", f"{label}のShotGrid値が未設定です。", state
        if state == "missing_path":
            tooltip = resolved or source
            return "ファイル未検出", f"{label}ファイルが見つかりません: {tooltip}", state
        return Path(resolved).name, resolved, state

    def _table_display_value(self, value: str, is_path: bool) -> str:
        if not value:
            return "未設定" if is_path else ""
        return Path(value).name if is_path else value

    def _selected_reel(self) -> dict | None:
        row = self.reel_table.currentRow()
        if row < 0:
            return None
        item = self.reel_table.item(row, 0)
        reel = item.data(QtCore.Qt.UserRole) if item else None
        return reel if isinstance(reel, dict) else None

    def _reel_selection_changed(self) -> None:
        if hasattr(self, "queue_table") and self.reel_table.hasFocus():
            self.queue_table.clearSelection()
        self._refresh_output_preview()
        self._update_action_buttons()

    def _selected_reel_path_issue(self) -> str:
        reel_data = self._selected_reel()
        if not isinstance(reel_data, dict):
            return "リールを選択してください。"
        for kind, label in (("plate", "プレート"), ("stmap", "STMap")):
            _source, _resolved, state = self._reel_path_state(reel_data, kind)
            if state == "missing_shotgrid":
                return f"{label}のShotGrid値が未設定です。"
            if state == "missing_path":
                return f"{label}ファイルが見つかりません。"
        return ""

    def _selected_reel_has_required_paths(self) -> bool:
        return self._selected_reel_path_issue() == ""

    def _selected_outputs(self) -> list[str]:
        return [
            output for output, checkbox in self.output_checks.items() if checkbox.isChecked()
        ]

    def _refresh_output_preview(self) -> None:
        if not hasattr(self, "output_table"):
            return

        self.output_table.clearContents()
        self.output_table.clearSpans()
        self.output_table.setRowCount(0)

        outputs = self._selected_outputs() if hasattr(self, "output_checks") else []
        if not outputs:
            self._set_output_preview_message("出力が選択されていません。")
            return

        plate_data = self._selected_output_preview_plate_data()
        if plate_data is None:
            if self.output_table.rowCount() == 0:
                self._set_output_preview_message("出力先を表示するにはキュー行、またはショットとリールを選択してください。")
            return

        try:
            config = load_config(Path(self.config_edit.text().strip() or str(default_config_path())))
            job = JobBuilder(config).build(plate_data, version=None, outputs=outputs)
        except Exception as exc:
            self._set_output_preview_message(f"出力先プレビューを表示できません: {exc}")
            return

        self.output_table.setRowCount(len(job.output_paths))
        for row, (label, path) in enumerate(job.output_paths.items()):
            label_item = QtWidgets.QTableWidgetItem(label.upper())
            path_item = QtWidgets.QTableWidgetItem(path)
            path_item.setToolTip(path)
            self.output_table.setItem(row, 0, label_item)
            self.output_table.setItem(row, 1, path_item)

    def _selected_output_preview_plate_data(self) -> PlateData | None:
        queue_item = self._selected_queue_item() if hasattr(self, "queue_table") else None
        if queue_item is not None:
            shot = str(queue_item.get("shot") or "")
            reel = str(queue_item.get("reel") or "")
            plate_path = str(queue_item.get("plate") or "")
            stmap_path = str(queue_item.get("stmap") or "")
            if shot and reel and plate_path and stmap_path:
                return PlateData(
                    shot=shot,
                    reel=reel,
                    plate_path=plate_path,
                    stmap_path=stmap_path,
                    colorspace=self.colorspace_combo.currentText(),
                )
            return None

        shot = self.shot_combo.currentText().strip() if hasattr(self, "shot_combo") else ""
        reel_data = self._selected_reel() if hasattr(self, "reel_table") else None
        if not shot or not isinstance(reel_data, dict):
            return None

        issue = self._selected_reel_path_issue()
        if issue:
            self._set_output_preview_message(f"{issue} 出力先を表示できません。")
            return None

        return PlateData(
            shot=shot,
            reel=str(reel_data.get("code") or ""),
            plate_path=self._reel_path_value(reel_data, "_resolved_plate_path", self._plate_path_field),
            stmap_path=self._reel_path_value(reel_data, "_resolved_stmap_path", self._stmap_field),
            colorspace=self.colorspace_combo.currentText(),
        )

    def _set_output_preview_message(self, message: str) -> None:
        self.output_table.setRowCount(1)
        item = QtWidgets.QTableWidgetItem(message)
        item.setToolTip(message)
        self.output_table.setItem(0, 0, item)
        self.output_table.setSpan(0, 0, 1, 2)

    def _queue_key(self, shot: str, reel: str) -> tuple[str, str]:
        return shot, reel

    def _add_selected_to_queue(self) -> None:
        shot = self.shot_combo.currentText().strip()
        reel_data = self._selected_reel()
        reel = str(reel_data.get("code") or "") if isinstance(reel_data, dict) else ""
        if not shot or not reel:
            self.status_label.setText("キューに入れる前にショットとリールを選択してください。")
            return
        issue = self._selected_reel_path_issue()
        if issue:
            self.status_label.setText(f"キューに追加できません: {issue}")
            return
        key = self._queue_key(shot, reel)
        if any(self._queue_key(item["shot"], item["reel"]) == key for item in self._deadline_queue):
            self.status_label.setText("選択したリールはすでにキューに入っています。")
            return
        plate = self._reel_path_value(reel_data, "_resolved_plate_path", self._plate_path_field) if isinstance(reel_data, dict) else ""
        stmap = self._reel_path_value(reel_data, "_resolved_stmap_path", self._stmap_field) if isinstance(reel_data, dict) else ""
        self._deadline_queue.append({"shot": shot, "reel": reel, "plate": plate, "stmap": stmap})
        self._refresh_queue_table()
        self.queue_table.selectRow(len(self._deadline_queue) - 1)
        self.status_label.setText(f"{shot} / {reel} をキューに追加しました。")
        self._update_action_buttons()

    def _remove_selected_queue_item(self) -> None:
        row = self.queue_table.currentRow()
        if row < 0 or row >= len(self._deadline_queue):
            return
        removed = self._deadline_queue.pop(row)
        self._refresh_queue_table()
        if self._deadline_queue:
            self.queue_table.selectRow(min(row, len(self._deadline_queue) - 1))
        self._refresh_output_preview()
        self.status_label.setText(f"{removed['shot']} / {removed['reel']} を削除しました。")
        self._update_action_buttons()

    def _clear_deadline_queue(self) -> None:
        self._deadline_queue = []
        self._refresh_queue_table()
        self._refresh_output_preview()
        self.status_label.setText("Deadlineキューをクリアしました。")
        self._update_action_buttons()

    def _queue_selection_changed(self) -> None:
        self._refresh_output_preview()

    def _selected_queue_item(self) -> dict | None:
        selection_model = self.queue_table.selectionModel()
        if selection_model is None or not selection_model.hasSelection():
            return None
        row = self.queue_table.currentRow()
        if row < 0 or row >= len(self._deadline_queue):
            return None
        return self._deadline_queue[row]

    def _refresh_queue_table(self) -> None:
        self.queue_table.clearContents()
        self.queue_table.setRowCount(len(self._deadline_queue))
        for row, item_data in enumerate(self._deadline_queue):
            values = (
                str(item_data.get("shot") or ""),
                str(item_data.get("reel") or ""),
                Path(str(item_data.get("plate") or "")).name if item_data.get("plate") else "",
            )
            for column, value in enumerate(values):
                table_item = QtWidgets.QTableWidgetItem(value)
                table_item.setToolTip(str(item_data.get("plate") or value))
                self._style_missing_item(table_item, is_missing=(column == 2 and not value))
                self.queue_table.setItem(row, column, table_item)

    def _style_missing_item(self, item: QtWidgets.QTableWidgetItem, is_missing: bool) -> None:
        if not is_missing:
            return
        item.setForeground(QtGui.QBrush(QtGui.QColor("#ffb86c")))
        item.setBackground(QtGui.QBrush(QtGui.QColor("#3a2420")))

    def _style_path_state_item(self, item: QtWidgets.QTableWidgetItem, state: str) -> None:
        if state == "missing_shotgrid":
            item.setForeground(QtGui.QBrush(QtGui.QColor("#ffb86c")))
            item.setBackground(QtGui.QBrush(QtGui.QColor("#3a2420")))
        elif state == "missing_path":
            item.setForeground(QtGui.QBrush(QtGui.QColor("#ff6b6b")))
            item.setBackground(QtGui.QBrush(QtGui.QColor("#3a1d24")))

    def _update_action_buttons(self) -> None:
        if hasattr(self, "add_queue_button"):
            self.add_queue_button.setEnabled(self._selected_reel_has_required_paths())
        if hasattr(self, "local_render_button"):
            self.local_render_button.setEnabled(len(self._deadline_queue) <= 1)

    def _submit_to_deadline(self) -> None:
        self._start_build("deadline")

    def _render_locally(self) -> None:
        self._start_build("local")

    def _start_build(self, render_target: str) -> None:
        using_deadline_queue = render_target == "deadline" and bool(self._deadline_queue)
        shot = self.shot_combo.currentText().strip()
        if not shot and not using_deadline_queue:
            self.status_label.setText("ショットを選択してください。")
            self.shot_combo.setFocus()
            return
        reel_data = self._selected_reel()
        reel = str(reel_data.get("code") or "") if isinstance(reel_data, dict) else ""
        if not reel and not using_deadline_queue:
            self.status_label.setText("リール / プレートを選択してください。")
            self.reel_table.setFocus()
            return

        outputs = [
            output for output, checkbox in self.output_checks.items() if checkbox.isChecked()
        ]
        if not outputs:
            self.status_label.setText("少なくとも1つの出力を選択してください。")
            return

        self._active_render_target = render_target
        self.log_edit.clear()
        self.status_label.setText("処理中...")
        self.deadline_button.setEnabled(False)
        self.local_render_button.setEnabled(False)
        self.add_queue_button.setEnabled(False)
        self.remove_queue_button.setEnabled(False)
        self.clear_queue_button.setEnabled(False)

        self._thread = QtCore.QThread(self)
        if using_deadline_queue:
            self._worker = QueueJobWorker(
                config_path=self.config_edit.text().strip() or str(default_config_path()),
                queue_items=list(self._deadline_queue),
                colorspace=self.colorspace_combo.currentText(),
                outputs=outputs,
            )
        else:
            self._worker = SingleJobWorker(
                config_path=self.config_edit.text().strip() or str(default_config_path()),
                shot=shot,
                reel=reel,
                colorspace=self.colorspace_combo.currentText(),
                outputs=outputs,
                render_target=render_target,
            )
        self._worker.moveToThread(self._thread)
        self._thread.started.connect(self._worker.run)
        self._worker.log.connect(self._append_log)
        self._worker.finished.connect(self._thread.quit)
        self._worker.finished.connect(self._finish_build)
        self._worker.finished.connect(self._worker.deleteLater)
        self._thread.finished.connect(self._thread.deleteLater)
        self._thread.finished.connect(self._clear_build_thread)
        self._thread.start()

    @QtCore.Slot(str)
    def _append_log(self, message: str) -> None:
        self.log_edit.appendPlainText(message)

    @QtCore.Slot(bool, str)
    def _finish_build(self, success: bool, message: str) -> None:
        self.status_label.setText(message)
        self.deadline_button.setEnabled(True)
        self.local_render_button.setEnabled(len(self._deadline_queue) <= 1)
        self.add_queue_button.setEnabled(True)
        self.remove_queue_button.setEnabled(True)
        self.clear_queue_button.setEnabled(True)

        if success and self._active_render_target == "deadline" and self._deadline_queue:
            self._clear_deadline_queue()
        self._active_render_target = ""

        if not success:
            QtWidgets.QMessageBox.warning(self, "Create Undist Plate", message)

    def _clear_build_thread(self) -> None:
        self._thread = None
        self._worker = None

    def _apply_dark_theme(self) -> None:
        if qdarktheme is None:
            raise ImportError(
                "qdarktheme is required for the UI theme. Install with: pip install pyqtdarktheme"
            )
        qdarktheme.setup_theme("dark")
        self.setStyleSheet(
            """
            QFrame#Panel {
                border-radius: 8px;
            }
            QLabel#FieldLabel {
                min-width: 62px;
            }
            QLabel#StatusLabel {
                padding-left: 2px;
            }
            QPushButton {
                min-width: 86px;
            }
            """
        )


def run_ui(default_config: str | None = None) -> int:
    app = QtWidgets.QApplication.instance()
    owns_app = app is None
    if app is None:
        app = QtWidgets.QApplication(sys.argv)

    window = MainWindow(default_config=default_config)
    window.show()
    app._undist_tool_window = window

    if owns_app:
        exec_method = app.exec_ if hasattr(app, "exec_") else app.exec
        return int(exec_method())
    return 0
