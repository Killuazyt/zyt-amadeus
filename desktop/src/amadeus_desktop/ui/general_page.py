"""General P6 settings and destructive data-management entry points."""

from __future__ import annotations

from PySide6.QtCore import QSignalBlocker, Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)


class GeneralSettingsPage(QWidget):
    always_on_top_changed = Signal(bool)
    launch_at_login_changed = Signal(bool)
    open_data_requested = Signal()
    open_logs_requested = Signal()
    backup_requested = Signal()
    restore_requested = Signal()
    factory_reset_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        title = QLabel("常规")
        title.setProperty("uiRole", "pageTitle")

        self.launch_at_login = QCheckBox("登录 Windows 后启动 Amadeus")
        self.always_on_top = QCheckBox("桌宠、聊天和问候气泡始终置顶")
        behavior = QGroupBox("应用偏好")
        behavior_layout = QVBoxLayout(behavior)
        behavior_layout.addWidget(self.launch_at_login)
        behavior_layout.addWidget(self.always_on_top)

        language = QLabel("简体中文")
        language.setObjectName("languageValue")
        language_form = QFormLayout()
        language_form.addRow("界面语言", language)
        behavior_layout.addLayout(language_form)

        self.open_data_button = QPushButton("打开数据目录")
        self.open_logs_button = QPushButton("打开日志目录")
        self.data_path_value = QLabel()
        self.data_path_value.setObjectName("dataPathValue")
        self.data_path_value.setWordWrap(True)
        self.log_path_value = QLabel()
        self.log_path_value.setObjectName("logPathValue")
        self.log_path_value.setWordWrap(True)
        directories = QGroupBox("本机目录")
        directory_layout = QVBoxLayout(directories)
        for name, value, button in (
            ("数据目录", self.data_path_value, self.open_data_button),
            ("日志目录", self.log_path_value, self.open_logs_button),
        ):
            label = QLabel(name)
            label.setBuddy(button)
            title_and_path = QVBoxLayout()
            title_and_path.setSpacing(2)
            title_and_path.addWidget(label)
            value.setProperty("uiRole", "description")
            value.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            title_and_path.addWidget(value)
            row = QHBoxLayout()
            row.addLayout(title_and_path, 1)
            row.addWidget(button)
            directory_layout.addLayout(row)

        self.backup_button = QPushButton("创建备份…")
        self.backup_button.setProperty("variant", "primary")
        self.restore_button = QPushButton("从备份恢复…")
        self.factory_reset_button = QPushButton("清除全部本地数据…")
        self.factory_reset_button.setObjectName("factoryResetButton")
        self.factory_reset_button.setProperty("variant", "danger")
        data_buttons = QHBoxLayout()
        data_buttons.addWidget(self.backup_button)
        data_buttons.addWidget(self.restore_button)
        data_buttons.addStretch(1)
        data_buttons.addWidget(self.factory_reset_button)

        privacy = QLabel(
            "备份包含聊天、记忆、来源、索引元数据和设置快照，不包含 API 密钥、"
            "日志、模型缓存、导入宠物或原始角色资料。"
        )
        privacy.setWordWrap(True)
        privacy.setProperty("uiRole", "description")
        data_group = QGroupBox("备份与恢复")
        data_layout = QVBoxLayout(data_group)
        data_layout.addWidget(privacy)
        data_layout.addLayout(data_buttons)

        layout = QVBoxLayout(self)
        layout.addWidget(title)
        layout.addWidget(behavior)
        layout.addWidget(directories)
        layout.addWidget(data_group)
        layout.addStretch(1)

        self.always_on_top.toggled.connect(self.always_on_top_changed.emit)
        self.launch_at_login.toggled.connect(self.launch_at_login_changed.emit)
        self.open_data_button.clicked.connect(self.open_data_requested.emit)
        self.open_logs_button.clicked.connect(self.open_logs_requested.emit)
        self.backup_button.clicked.connect(self.backup_requested.emit)
        self.restore_button.clicked.connect(self.restore_requested.emit)
        self.factory_reset_button.clicked.connect(self.factory_reset_requested.emit)

    def apply_settings(self, *, always_on_top: bool, launch_at_login: bool) -> None:
        with QSignalBlocker(self.always_on_top):
            self.always_on_top.setChecked(bool(always_on_top))
        with QSignalBlocker(self.launch_at_login):
            self.launch_at_login.setChecked(bool(launch_at_login))

    def set_paths(self, *, data_path: str, log_path: str) -> None:
        self.data_path_value.setText(str(data_path))
        self.log_path_value.setText(str(log_path))

    def set_launch_at_login_result(self, enabled: bool, *, error: str | None = None) -> None:
        with QSignalBlocker(self.launch_at_login):
            self.launch_at_login.setChecked(bool(enabled))
        self.launch_at_login.setToolTip(error or "")
