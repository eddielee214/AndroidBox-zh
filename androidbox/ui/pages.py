import json
import os
import re
import subprocess
import time

from PySide6.QtCore import QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QKeySequence, QPainter, QPainterPath, QPen, QPixmap
from shiboken6 import isValid
from PySide6.QtWidgets import (QAbstractSpinBox, QComboBox, QDoubleSpinBox, QFrame, QGridLayout, QHBoxLayout,
                               QKeySequenceEdit, QLabel, QLineEdit, QMenu, QPlainTextEdit, QScrollArea, QSizePolicy,
                               QStackedWidget, QToolButton, QVBoxLayout, QWidget)

from .. import VERSION, claude, diagnostics, gamelist, helper, installer, instances, keymap, macros, native, paths, profiles, system, vision
from .controller import plural, volume_text
from .inspector import Inspector
from .phone import PhoneView
from .tasks import background
from . import remote, theme
from .theme import COLORS, ICONS
from .tools import ToolRail
from .widgets import (Modal, Toggle, avatar, button, card, column, confirm, divider, glyph_css, label, recolor,
                      row, styled)

MODIFIER_KEY = "Win" if native.WINDOWS else "Super"
LINUX_SHORTCUTS = "" if native.WINDOWS else (
    " 桌面可能会先请你允许 在没有快捷键监听接口的桌面上 需要把你加入 input 组")
STATES = {"on": "运行中", "booting": "正在启动…", "stopping": "正在关机…", "crashed": "意外停止"}


class Bar(QWidget):
    def __init__(self, height=6, busy=False):
        super().__init__()
        self.setFixedHeight(height)
        self.fraction = 0.0
        self.busy = busy
        self.timer = QTimer(self, interval=16, timeout=self.update)
        if busy:
            self.timer.start()

    def set_fraction(self, fraction):
        self.fraction = min(max(fraction, 0.0), 1.0)
        self.update()

    def showEvent(self, event):
        if self.busy:
            self.timer.start()

    def hideEvent(self, event):
        # Its page can go out of view while it is still marked busy, and nothing is left to animate then
        self.timer.stop()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        radius = self.height() / 2
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(COLORS["raised"]))
        painter.drawRoundedRect(QRectF(self.rect()), radius, radius)
        painter.setBrush(QColor(COLORS["accent"]))
        if self.busy:
            clip = QPainterPath()
            clip.addRoundedRect(QRectF(self.rect()), radius, radius)
            painter.setClipPath(clip)
            cycle = (time.monotonic() % 1.4) / 1.4
            width = self.width() * 0.35
            painter.drawRoundedRect(QRectF(-width + cycle * (self.width() + width), 0, width, self.height()),
                                    radius, radius)
        elif self.fraction > 0:
            painter.drawRoundedRect(QRectF(0, 0, max(self.height(), self.width() * self.fraction), self.height()),
                                    radius, radius)


class Progress(Modal):
    def __init__(self, parent, title, text):
        super().__init__(parent, title, text)
        self.status = self.add(label("", "Small"))
        self.bar = self.add(Bar(8))
        self.finished = False
        self.open()

    def update_progress(self, text, fraction):
        self.status.setText(text)
        self.bar.set_fraction(fraction)

    def done(self, title, text):
        self.finished = True
        self.close_modal()
        modal = Modal(self.parentWidget(), title, text)
        modal.action("OK")
        modal.open()

    def keyPressEvent(self, event):
        if self.finished:
            super().keyPressEvent(event)

    def mousePressEvent(self, event):
        if self.finished:
            super().mousePressEvent(event)


class Page(QScrollArea):
    def __init__(self, width=860):
        super().__init__()
        self.setWidgetResizable(True)
        holder = QWidget()
        holder.setObjectName("Page")
        outer = QHBoxLayout(holder)
        outer.setContentsMargins(24, 24, 24, 32)
        self.content = QWidget()
        self.content.setMaximumWidth(width)
        self.body = QVBoxLayout(self.content)
        self.body.setContentsMargins(0, 0, 0, 0)
        self.body.setSpacing(16)
        self.body.setAlignment(Qt.AlignmentFlag.AlignTop)
        # In the middle, so a wide window has room on both sides, not an empty half on the right
        outer.addStretch(1)
        outer.addWidget(self.content, 100)
        outer.addStretch(1)
        self.setWidget(holder)

    def clear(self):
        while self.body.count():
            item = self.body.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

    def add(self, *widgets):
        for widget in widgets:
            self.body.addWidget(widget)

    def intro(self, title, text):
        self.add(label(title, "Heading"), label(text, "Muted", wrap=True))


def setting(title, text, control):
    words = column(label(title, "Subheading"), label(text, "Small", wrap=True), spacing=2)
    line = QWidget()
    layout = QHBoxLayout(line)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(24)
    layout.addWidget(words, 1)
    layout.addWidget(control, 0, Qt.AlignmentFlag.AlignVCenter)
    line.setProperty("search", f"{title} {text}".lower())
    line.setProperty("title", title)
    return line


def pair(title, text):
    line = QWidget()
    layout = QHBoxLayout(line)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(16)
    heading = label(title, "Subheading")
    heading.setFixedWidth(130)
    layout.addWidget(heading, 0, Qt.AlignmentFlag.AlignTop)
    layout.addWidget(label(text, "Muted", wrap=True), 1)
    return line


class ScrollSafeComboBox(QComboBox):
    """Ignores the mouse wheel unless its list is open, so scrolling a settings page doesn't change it."""

    def wheelEvent(self, event):
        if self.view().isVisible():
            super().wheelEvent(event)
        else:
            event.ignore()  # passes it on to the page, which scrolls instead


def choice(options, current):
    combo = ScrollSafeComboBox()
    for text, value in options:
        combo.addItem(text, value)
    combo.setCurrentIndex(max(0, combo.findData(current)))
    combo.setMinimumWidth(220)
    combo.setCursor(Qt.CursorShape.PointingHandCursor)
    return combo


def show_text(parent, title, text):
    modal = Modal(parent, title, width=640)
    page = QPlainTextEdit(text)
    page.setReadOnly(True)
    page.setMinimumHeight(380)
    styled(page, lambda widget: widget.setStyleSheet(
        f"background: {COLORS['input']}; border: none; border-radius: 8px; padding: 8px;"))
    modal.add(page)
    modal.action("关闭")
    return modal.open()


def menu_button(actions):
    more = QToolButton()
    more.setText(ICONS["more"])
    more.setFixedSize(34, 34)
    more.setCursor(Qt.CursorShape.PointingHandCursor)
    more.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
    styled(more, lambda widget: widget.setStyleSheet(f"""
        QToolButton {{ border: none; border-radius: 8px; background: {COLORS["raised"]}; color: {COLORS["text"]};
                       {glyph_css(14)} }}
        QToolButton:hover {{ background: {COLORS["raised_hover"]}; }}
        QToolButton::menu-indicator {{ image: none; width: 0; }}
    """))
    menu = QMenu(more)
    for text, action in actions:
        if text is None:
            menu.addSeparator()
        else:
            menu.addAction(text, action)
    more.setMenu(menu)
    return more


class StateView(QWidget):
    def __init__(self, host):
        super().__init__()
        self.host = host
        self.reasons = {}
        layout = QVBoxLayout(self)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.setSpacing(10)
        self.badge = avatar(ICONS["screen"], "surface", 88, glyph=True)
        self.title = label("", "Heading")
        self.text = label("", "Muted", wrap=True)
        self.text.setFixedWidth(420)
        self.text.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.bar = Bar(busy=True)
        self.bar.setFixedWidth(280)
        self.actions = QHBoxLayout()
        self.actions.setSpacing(10)
        for widget in (self.badge, self.title, self.text, self.bar):
            layout.addWidget(widget, alignment=Qt.AlignmentFlag.AlignHCenter)
        layout.addSpacing(8)
        layout.addLayout(self.actions)
        self.tip = label("", "Small", wrap=True)
        self.tip.setFixedWidth(420)
        self.tip.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addSpacing(14)
        layout.addWidget(self.tip, alignment=Qt.AlignmentFlag.AlignHCenter)

    def crash_reason(self, instance):
        """What the emulator's log says went wrong, read once per change to the log rather than on every repaint"""
        try:
            stamp = instance.log.stat().st_mtime_ns
        except OSError:
            return None
        if self.reasons.get(instance.id, (None,))[0] != stamp:
            self.reasons[instance.id] = (stamp, diagnostics.startup_reason(instance))
        return self.reasons[instance.id][1]

    def show_state(self, controller, popped=False):
        while self.actions.count():
            self.actions.takeAt(0).widget().deleteLater()
        state = controller.state
        if popped:
            title, text = "在独立窗口中打开", f"{controller.instance.name} 正在独立窗口中显示"
        elif state == "booting":
            title, text = "正在启动 Android…", "需要几秒钟 第一次启动最多要一分钟"
        elif state == "stopping":
            title, text = "正在关机…", "Android 正在保存状态 下次能快速恢复"
        elif state == "crashed" and controller.boot_failed:
            title, text = "Android 没能完成启动", ("几分钟后它还在启动 所以 Androidbox 把它停止了 请保存诊断信息并附在 GitHub 的 issue 里 方便排查")
            reason = self.crash_reason(controller.instance)
            if reason:
                text = f"{reason[0]}. {reason[1]}"
        elif state == "crashed":
            title, text = "Android 意外停止了", "日志里可能有原因 重新启动通常就好了"
            reason = self.crash_reason(controller.instance)
            if reason:
                text = f"{reason[0]}. {reason[1]}"
        elif state == "on":
            title, text = "正在连接…", "Android 已在运行 正在连接画面"
        else:
            title, text = "Android 已关闭", "启动后即可使用你的应用和游戏 把 APK 文件拖到这里即可安装"
        self.title.setText(title)
        self.text.setText(text)
        # A different tip each day, only where there is room for one
        self.tip.setText(f"小提示 {TIPS[time.localtime().tm_yday % len(TIPS)]}" if state in ("off", "crashed")
                         and not popped else "")
        busy = state in ("booting", "stopping", "on") and not popped
        self.bar.setVisible(busy)
        if busy:
            self.bar.timer.start()
        else:
            self.bar.timer.stop()
        recolor(self.badge, "danger" if state == "crashed" and not popped else "surface")
        if popped:
            self.actions.addWidget(button("找回窗口", self.host.toggle_popout, size="large"))
        elif state in ("off", "crashed"):
            self.actions.addWidget(button("启动 Android", controller.start, size="large"))
        if state == "crashed" and not popped:
            self.actions.addWidget(button("打开日志", controller.open_log, kind="secondary", size="large"))
            self.actions.addWidget(button("保存诊断信息", lambda: self.host.collect_diagnostics(controller),
                                          kind="secondary", size="large"))


# Below this the phone needs the room more than the panel does
INSPECTOR_MIN_WIDTH = 980


class ScreenPage(QWidget):
    def __init__(self, host):
        super().__init__()
        self.host = host
        self.stack = QStackedWidget()
        self.state = StateView(host)
        self.phone = PhoneView(host)
        self.stack.addWidget(self.state)
        self.stack.addWidget(self.phone)
        # Beside the screen in a pop-out window, which is narrow, and floating under it everywhere else
        self.tools = ToolRail(host, horizontal=not host.popped)
        self.inspector = Inspector(host)
        self.inspector.hide()
        self.edge_to_edge = False
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self.holder = QWidget()
        self.holder.setObjectName("Page")
        self.holder_layout = QVBoxLayout(self.holder)
        self.holder_layout.setContentsMargins(16, 16, 16, 16)
        self.holder_layout.addWidget(self.stack, 1)
        if self.tools.horizontal:
            dock = QHBoxLayout()
            dock.setContentsMargins(0, 12, 0, 0)
            dock.addStretch(1)
            dock.addWidget(self.tools)
            dock.addStretch(1)
            self.holder_layout.addLayout(dock)
        layout.addWidget(self.holder, 1)
        layout.addWidget(self.inspector)
        if not self.tools.horizontal:
            layout.addWidget(self.tools)
        self.phone.editing_changed.connect(lambda _: host.refresh_tools())

    def refresh_inspector(self, controller):
        # Beside the running screen, when asked for, and out of the way in full screen
        show = bool(controller and controller.on and self.host.prefs["inspector"] and not self.edge_to_edge
                    and self.stack.currentWidget() is self.phone and self.width() >= INSPECTOR_MIN_WIDTH)
        self.inspector.setVisible(show)
        if show:
            self.inspector.refresh(controller)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.refresh_inspector(self.host.active())

    def set_edge_to_edge(self, flag):
        self.edge_to_edge = flag
        self.refresh_inspector(self.host.active())
        self.holder_layout.setContentsMargins(0, 0, 0, 0) if flag else \
            self.holder_layout.setContentsMargins(16, 16, 16, 16)

    def refresh(self, controller, popped=False):
        if controller.on and not popped:
            if self.stack.currentWidget() is not self.phone:
                self.stack.setCurrentWidget(self.phone)
                self.phone.setFocus()
        else:
            self.stack.setCurrentWidget(self.state)
            self.state.show_state(controller, popped)
        self.tools.refresh(controller, self.host.prefs, self.phone.editing)
        self.refresh_inspector(controller)


class ControlsPage(Page):
    def __init__(self, host):
        super().__init__()
        self.host = host

    def refresh(self, controller):
        self.clear()
        prefs = self.host.prefs
        self.intro("游戏键位", "用键盘 鼠标或手柄来玩 在画面上放置按键 Androidbox 会替你点击那些位置 每个游戏各自保存一套布局")
        package = controller.package if controller.on else None
        controls = keymap.load(package) if package else []
        current = label(package or "启动 Android 并打开一个游戏 才能设置它的键位",
                        "Subheading" if package else "Muted", wrap=True)
        edit = button("在画面上编辑", self.host.edit_controls)
        edit.setEnabled(bool(package))
        clear = button("清空", lambda: self.clear_controls(package), kind="secondary")
        clear.setEnabled(bool(controls))
        load = button("导入…", lambda: self.host.import_controls(package), kind="secondary")
        load.setEnabled(bool(package))
        share = button("导出…", lambda: self.host.export_controls(package), kind="secondary")
        share.setEnabled(bool(controls))
        starters = button("预置布局", kind="secondary")
        starters.setEnabled(bool(package))
        starter_menu = QMenu(starters)
        listed = gamelist.entry(package) if package and self.host.prefs["game_list"] else None
        if listed and listed.get("controls"):
            starter_menu.addAction(f"来自游戏列表  ·  {plural(len(listed['controls']), '个按键')}",
                                   lambda: self.host.use_game_setup(None, package))
            starter_menu.addSeparator()
        for name, (what, _) in keymap.TEMPLATES.items():
            starter_menu.addAction(f"{name}  ·  {what}", lambda n=name: self.host.apply_template(package, n))
        starters.setMenu(starter_menu)
        hint = [label(f"游戏列表里有 {listed['name']} 的布局 可以在 预置布局 里使用", "Muted",
                      wrap=True)] if listed and listed.get("controls") else []
        self.add(card(label("当前应用", "Section"), current, *hint, row(edit, clear, None, starters, load, share)))

        enabled = Toggle(prefs["game_controls"])
        enabled.toggled.connect(lambda on: self.host.set_pref("game_controls", on))
        hints = Toggle(prefs["show_hints"])
        hints.toggled.connect(lambda on: self.host.set_pref("show_hints", on))
        self.add(card(setting("启用游戏键位", "关掉后 在设置了键位的游戏里也能正常打字",
                              enabled), divider(),
                      setting("显示按键提示", "在游戏画面上显示你的按键", hints)))

        if controls:
            rows = [label("这个游戏", "Section")]
            rows += [pair(control.label(), control.describe()) for control in controls]
            self.add(card(*rows, spacing=8))

        kinds = [("点击", "编辑时点一下画面 再按一个键或手柄按钮"),
                 ("摇杆", "用 WASD 十字键或左摇杆移动 选中后依次按四个键即可改键"),
                 ("瞄准", "射击模式 按它的键锁定鼠标 移动鼠标即可转动视角"),
                 ("环视", "和瞄准一样 但只在按住它的键时生效"),
                 ("开火和开镜", "瞄准时 鼠标左键和右键分别点击这两处"),
                 ("技能", "MOBA 施法 按住键 用鼠标指方向 松开即释放"),
                 ("连点", "按住键快速连续点击同一位置"),
                 ("长按", "按一下按住某个位置 再按一下松开 适合冲刺和自动跑"),
                 ("滑动", "一个键沿你画的箭头完成一次拖动"),
                 ("重力感应", "用按键倾斜设备 像转方向盘 适合赛车游戏 左摇杆也能倾斜"),
                 ("宏", "一个键播放你录制的宏 再按一次停止"),
                 ("缩放", "按住 Ctrl 滚动滚轮即可双指缩放 无需设置")]
        rows = [label("可添加的按键", "Section")]
        rows += [pair(name, what) for name, what in kinds]
        self.add(card(*rows, spacing=8))

        tips = ["左键点击 拖动即滑动 滚轮即滚动",
                "右键是返回 中键是主页",
                "手柄也能操作 Android A 是确认 B 是返回 Start 是主页",
                "把 APK 或 XAPK 文件拖到画面上即可安装"]
        self.add(card(label("鼠标 键盘和手柄", "Section"),
                      *[label(f"•  {tip}", "Muted") for tip in tips], spacing=6))

    def clear_controls(self, package):
        def clear():
            keymap.save(package, [])
            self.host.controls_changed()

        confirm(self.host.dialog_parent(), "清除游戏键位吗", f"这会删除为 {package} 放置的所有键位 如果以后可能还要用 请先导出", "清空", clear, danger=True)


class MacrosPage(Page):
    def __init__(self, host):
        super().__init__()
        self.host = host

    def refresh(self, controller):
        self.clear()
        self.intro("宏", "把点击 滑动和按键录制一次 之后想重放多少次都行 宏属于你的档案 会跟着档案到每个实例和每台电脑")
        if controller.recording_macro:
            record = button("停止录制", self.host.toggle_macro, kind="danger")
        else:
            record = button("录制宏", self.host.record_macro)
        self.add(row(record, None))
        saved = macros.load()
        if not saved:
            self.add(card(label("还没有宏 录一个 它就会出现在这里", "Muted")))
            return
        rows = [label("已保存", "Section")]
        for number, macro in enumerate(saved):
            if number:
                rows.append(divider())
            rows.append(self.macro_row(controller, macro))
        self.add(card(*rows, spacing=10))

    def macro_row(self, controller, macro):
        name = macro["name"]
        title = QLineEdit(name)
        title.setMaxLength(40)
        title.setFixedWidth(200)
        def rename():
            text = title.text().strip()
            if text and text != name:
                controller.update_macro(name, name=text)

        title.editingFinished.connect(rename)
        display = macro.get("display")
        size = f" · {display[0]}×{display[1]}" if display else ""
        stats = label(f"{macro['duration']:.1f} 秒 · {len(macro['events'])} 个动作{size}", "Small")
        if controller.playing == name:
            actions = [button("停止", controller.stop_macro, kind="danger")]
        else:
            actions = [button("播放", lambda: self.play(controller, macro))]
        group = controller.instance.group
        if group and len(self.host.in_group(group)) > 1:
            others = [c for c in self.host.in_group(group) if c is not controller and c.playing == name]
            if others:
                actions.append(button(f"在 {group} 上停止", lambda: self.host.stop_macro_on_group(group, name),
                                      kind="danger"))
            else:
                actions.append(button(f"在 {group} 上播放", lambda: self.host.play_macro_on_group(group, macro),
                                      kind="secondary"))
        actions.append(button("编辑步骤", lambda: MacroEditor(self.host.dialog_parent(), controller, name).open(),
                              kind="secondary"))
        actions.append(button("删除", lambda: self.delete(controller, name), kind="secondary"))
        speed = choice([(f"{value:g}×", value) for value in macros.SPEEDS], macro.get("speed", 1.0))
        speed.setMinimumWidth(90)
        speed.currentIndexChanged.connect(lambda: controller.update_macro(name, speed=speed.currentData()))
        repeat = choice([(text, count) for count, text in macros.LOOPS], macro.get("loops", 1))
        repeat.setMinimumWidth(150)
        repeat.currentIndexChanged.connect(lambda: controller.update_macro(name, loops=repeat.currentData()))
        wait = choice([(f"{gap:g} s" if gap else "不等待", gap) for gap in macros.GAPS], macro.get("gap", 0.3))
        wait.setMinimumWidth(110)
        wait.currentIndexChanged.connect(lambda: controller.update_macro(name, gap=wait.currentData()))
        hotkey = QKeySequenceEdit(QKeySequence(macro.get("hotkey", "")))
        hotkey.setMaximumSequenceLength(1)
        hotkey.setClearButtonEnabled(True)
        hotkey.setFixedWidth(150)
        hotkey.editingFinished.connect(lambda: self.set_hotkey(controller, name, hotkey.keySequence().toString()))
        anywhere = Toggle(macro.get("global", False))
        anywhere.toggled.connect(lambda on: self.set_anywhere(controller, name, on))
        how = row(label("速度", "Small"), speed, label("重复", "Small"), repeat, label("间隔", "Small"),
                  wait, None, spacing=10)
        keys = row(label("快捷键", "Small"), hotkey, label("在任何程序中生效", "Small"), anywhere, None, spacing=10)
        hint = label(f"在画面上按快捷键即可播放或停止 要在任何程序里都能用 请打开 在任何程序中生效 并让快捷键包含 Ctrl Alt Shift 或 {MODIFIER_KEY} 比如 Ctrl+1", "Small", wrap=True)
        return column(row(column(title, stats, spacing=4), None, *actions), how, keys, hint, spacing=8)

    def set_hotkey(self, controller, name, text):
        controller.update_macro(name, hotkey=text)
        self.host.update_hotkeys()

    def set_anywhere(self, controller, name, on):
        controller.update_macro(name, **{"global": on})
        self.host.update_hotkeys(announce=True)

    def play(self, controller, macro):
        controller.play_macro(macro)
        self.host.show_page("screen")

    def delete(self, controller, name):
        def delete():
            macros.delete(name)
            controller.macros_changed.emit()

        confirm(self.host.dialog_parent(), f"删除 {name}", "这个宏和它的步骤会被删除 此操作无法撤销", "Delete", delete, danger=True)


TIPS = [
    "按 Ctrl+K 可以搜索所有页面 设置 操作和存档",
    "打困难关卡前先给实例存个档 几秒钟就能回到这一刻",
    "保持游戏运行 游戏关闭或闪退时 Androidbox 会重新打开它",
    "把 APK XAPK 或 APKS 文件拖到这个窗口即可安装",
    "可以在独立窗口中打开实例 也可以在 全部实例 里把几个并排平铺",
    "用 Ctrl+Shift+M 录制宏 再给它设一个在任何程序里都能用的快捷键",
    "把实例的网络限速到 3G 或 EDGE 看看应用在信号差时表现如何",
    "每个游戏都有自己的键位 也可以单独设置帧率",
]

# Shorter names for the jump chips, so the whole row fits
CHIP_NAMES = {"存档": "存档", "故障排查": "排查", "危险操作": "危险"}


class SettingsPage(Page):
    def __init__(self, host):
        super().__init__()
        self.host = host
        self.sections = []
        # The page is rebuilt whenever anything changes, such as muting or the instance starting. What was typed
        # in the search box and how far down the page was stay put, until another instance's settings are shown
        self.query = ""
        self.shown_for = None
        self.box = None

    def add_finder(self):
        # A search box that narrows the settings as you type, and a chip per section that jumps to it
        self.sections = []
        for index in range(self.body.count()):
            frame = self.body.itemAt(index).widget()
            heading = frame.findChild(QLabel, "Section") if frame and frame.objectName() == "Card" else None
            if heading:
                self.sections.append((heading.text(), frame))
        box = QLineEdit(self.query)
        box.setPlaceholderText("搜索设置")
        box.setClearButtonEnabled(True)
        box.textChanged.connect(self.filter)
        self.box = box
        chips = [button(CHIP_NAMES.get(name, name), lambda _=False, frame=frame: self.ensureWidgetVisible(frame, 0, 16),
                        kind="chip") for name, frame in self.sections]
        self.chips = column(box, row(*chips, None, spacing=6), spacing=10)
        self.body.insertWidget(2, self.chips)

    def search(self, text):
        if self.box is not None:
            self.box.setText(text)
        # Queued after refresh's own scroll restore, so a search always starts at the top
        QTimer.singleShot(0, lambda: self.verticalScrollBar().setValue(0))

    def titles(self):
        return [widget.property("title") for _, frame in self.sections
                for widget in frame.findChildren(QWidget) if widget.property("title")]

    def filter(self, text):
        self.query = text
        words = text.lower().split()
        for name, frame in self.sections:
            lines = [widget for widget in frame.findChildren(QWidget) if widget.property("search")]
            title = name.lower()
            shown = 0
            for line in lines:
                visible = all(word in title or word in line.property("search") for word in words)
                line.setVisible(visible)
                shown += visible
            for divider_line in frame.findChildren(QFrame, "Divider"):
                divider_line.setVisible(not words)
            # Sections made of one bare control, like Name, have no searchable lines and match by title
            frame.setVisible(not words or shown > 0 or (not lines and all(word in title for word in words)))

    def refresh(self, controller):
        instance = controller.instance
        same = self.shown_for == instance.id
        scrolled = self.verticalScrollBar().value() if same else 0
        typing = same and self.box is not None and self.box.hasFocus()
        if not same:
            self.query = ""
        self.shown_for = instance.id
        self.box = None
        self.build(controller)
        if self.box is not None and self.query:
            self.filter(self.query)
            if typing:
                self.box.setFocus()
        # After the rebuilt page has its new height, or the scroll bar can't go back down that far yet
        QTimer.singleShot(0, lambda: self.verticalScrollBar().setValue(scrolled))

    def camera_choice(self, controller, field):
        name = getattr(controller.instance, field)
        combo = choice([("自动", ""), *([(name, name)] if name else [])], name)
        combo.currentIndexChanged.connect(lambda: self.host.set_hardware(controller, **{field: combo.currentData()}))
        return combo

    def fill_cameras(self, instance, front, back, found):
        for combo, name in ((front, instance.front_camera), (back, instance.back_camera)):
            if not isValid(combo):
                continue
            combo.blockSignals(True)
            combo.clear()
            combo.addItem("自动", "")
            for camera in found:
                combo.addItem(camera, camera)
            if name and name not in found:
                combo.addItem(f"{name}  ·  未找到", name)
            combo.setCurrentIndex(max(0, combo.findData(name)))
            combo.blockSignals(False)

    def build(self, controller):
        self.clear()
        host = self.host
        instance = controller.instance
        self.intro("设置", f"{instance.name} 的设置 运行的是 {instance.android} 硬件改动在下次启动时生效")

        name = QLineEdit(instance.name)
        name.setMaxLength(32)
        name.editingFinished.connect(lambda: host.rename(controller, name.text()))
        self.add(card(label("名称", "Section"), name))
        if instance.real:
            self.phone_settings(controller)
            return

        cores = choice([(f"{count} 核", count) for count in system.core_options(instance.cores)], instance.cores)
        memory = choice([(f"{size // 1024} GB" if size % 1024 == 0 else f"{size / 1024:.1f} GB", size)
                         for size in system.memory_options(instance.ram)], instance.ram)
        shown = [(f"{instances.display_name(preset)}  ·  {width}×{height}", preset)
                 for preset, (width, height, _) in instances.RESOLUTIONS.items()]
        if instance.resolution == "Custom":
            shown.append((f"自定义  ·  {instance.width}×{instance.height}  ·  {instance.density} dpi", "Custom"))
        display = choice([*shown, ("自定义…", "custom")], instance.resolution)
        rate = choice([(f"{fps} FPS", fps) for fps in instances.FRAME_RATES], instance.fps)
        graphics = choice([(name, key) for key, name in instances.GPU_MODES.items()], instance.gpu_mode)
        disk = choice([(f"{size} GB", size) for size in sorted({*instances.DISK_SIZES, instance.disk})], instance.disk)
        limits = sorted({*instances.CPU_LIMITS, instance.cpu_limit} - {0})
        limit = choice([("不限时", 0), *((f"这台电脑的 {percent}%", percent) for percent in limits)],
                       instance.cpu_limit)
        limit.currentIndexChanged.connect(lambda: controller.set_cpu_limit(limit.currentData()))
        cores.currentIndexChanged.connect(lambda: host.set_hardware(controller, cores=cores.currentData()))
        memory.currentIndexChanged.connect(lambda: host.set_hardware(controller, ram=memory.currentData()))
        display.currentIndexChanged.connect(lambda: host.pick_display(controller, display.currentData()))
        rate.currentIndexChanged.connect(lambda: host.set_hardware(controller, fps=rate.currentData()))
        graphics.currentIndexChanged.connect(lambda: host.set_hardware(controller, gpu=graphics.currentData()))
        disk.currentIndexChanged.connect(lambda: host.set_storage(controller, disk.currentData()))
        restart = []
        if controller.state in ("on", "booting"):
            restart = [divider(), row(label("重启 Android 以使用新的硬件设置", "Muted"), None,
                                      button("重启", controller.restart, kind="secondary"))]
        notes = [label(note, "Muted", wrap=True) for note in instances.hardware_warnings(
            instance, host.instances, system.host_memory(), system.free_gigabytes(instance.folder))]
        self.add(card(label("性能", "Section"), *notes,
                      setting("处理器", "核心越多 大型游戏越流畅", cores), divider(),
                      setting("处理器上限", "这个实例最多可以用掉多少电脑处理器 这样几个实例一起运行时也能给其他程序留出余量 立即生效", limit), divider(),
                      setting("内存", "4 GB 适合大多数应用和游戏", memory), divider(),
                      setting("显示", "平板为横屏 大多数游戏更适合", display), divider(),
                      setting("帧率", "在支持的游戏里越高越流畅 但更耗电",
                              rate), divider(),
                      setting("图形", "用显卡最快 如果 Android 启动时崩溃 依次试试 自动 和 软件", graphics), divider(),
                      setting("存储空间", "用来装应用和游戏 大型游戏需要 64 GB 或更多 修改会清除这个实例的应用和数据", disk), *restart))

        eco = Toggle(instance.eco)
        eco.toggled.connect(controller.set_eco)
        muted = Toggle(instance.muted)
        muted.toggled.connect(controller.set_muted)
        autostart = Toggle(instance.autostart)
        autostart.toggled.connect(controller.set_autostart)
        quick_boot = Toggle(instance.quick_boot)
        quick_boot.toggled.connect(controller.set_quick_boot)
        webcam = Toggle(instance.camera)
        webcam.toggled.connect(lambda on: host.set_hardware(controller, camera=on))
        front, back = (self.camera_choice(controller, side) for side in ("front_camera", "back_camera"))
        for combo in (front, back):
            combo.setEnabled(instance.camera)
            webcam.toggled.connect(combo.setEnabled)
        host.run(instances.camera_names, lambda found: self.fill_cameras(instance, front, back, found))
        ads = Toggle(instance.block_ads)
        ads.toggled.connect(controller.set_block_ads)
        browser = button("设置", lambda: host.set_up_browser(controller), kind="secondary")
        proxy = QLineEdit(instance.proxy)
        proxy.setPlaceholderText("主机:端口 或 socks5://主机:端口")
        proxy.setMaximumWidth(260)
        proxy.editingFinished.connect(lambda: host.set_hardware(controller, proxy=proxy.text().strip()))
        proxy_test = button("测试", lambda: host.test_proxy(proxy.text().strip()), kind="secondary")
        proxy_box = row(proxy, proxy_test)
        phone = QLineEdit(instance.phone_number)
        phone.setPlaceholderText("+351 123 456 789")
        phone.setMaximumWidth(260)
        phone.editingFinished.connect(lambda: host.set_hardware(controller, phone_number=phone.text().strip()))
        network = choice([(label_, key) for key, (label_, _, _) in instances.NETWORK_PROFILES.items()],
                         instance.network)
        network.currentIndexChanged.connect(lambda: controller.set_network(network.currentData()))
        self.add(card(label("附加功能", "Section"),
                      setting("节能模式", "绘制更少的帧并降低 Android 的 CPU 优先级 适合在后台挂机的游戏", eco), divider(),
                      setting("静音", f"静音这个实例的媒体和通知声音 让后台的游戏保持安静 {volume_text(controller.volume)}"
                              if controller.on and controller.volume else
                              "静音这个实例的媒体和通知声音 让后台的游戏保持安静", muted), divider(),
                      setting("随 Androidbox 启动", f"Androidbox 打开时就启动这个实例 包括由 {system.SIGN_IN_NAME} 启动时", autostart), divider(),
                      setting("快速启动", "Android 停止时保存当前状态 下次从那里继续 几秒就能启动 关闭后每次都是完整开机 关闭时也不保存 启动慢一些 但不会累积上次留下的东西 下次启动 Android 时生效",
                              quick_boot), divider(),
                      setting("摄像头", "让 Android 应用使用电脑的摄像头 下次启动 Android 时生效", webcam), divider(),
                      setting("前置摄像头", "Android 的前置摄像头用电脑上的哪个摄像头", front), divider(),
                      setting("后置摄像头", "大多数应用打开的是这个 如果选中的摄像头没有画面 比如还没开启虚拟摄像头的 OBS Android 会显示测试画面或纯灰色 不会换成别的摄像头", back), divider(),
                      setting("拦截广告", "拦截应用和游戏里的广告网络 和内容来自同一服务器的广告(比如 YouTube 的)无法去除", ads),
                      divider(),
                      setting("无广告浏览器", "安装 Firefox 和 uBlock Origin 在所有网站(包括 YouTube)上拦截广告", browser), divider(),
                      setting("网络代理", "让这个实例的全部流量走代理 HTTP 填 主机:端口 或 用户名:密码@主机:端口 SOCKS5 填 socks5://用户名:密码@主机:端口 适合给每个实例分配不同的 IP 留空表示不使用 下次启动 Android 时生效",
                              proxy_box), divider(),
                      setting("电话号码", "这个实例的 SIM 卡报告的号码 给需要真实号码的应用用 只填数字 可以带 + SIM 卡的国家和运营商跟随号码的国家代码 仅限 Androidbox 认识的国家 +1 保留美国的 留空则用模拟器自带的号码 下次启动 Android 时生效",
                              phone), divider(),
                      setting("网络状况", "把这个实例的网速限制到手机网络的水平 看看应用或游戏表现如何 立即生效",
                              network)))

        self.add(self.helper_card(controller))
        keep = QLineEdit(instance.keep_running)
        keep.setPlaceholderText("com.example.game")
        keep.setMaximumWidth(260)
        keep.editingFinished.connect(lambda: host.set_automation(controller, keep_running=keep.text().strip()))
        times = {}
        for key in ("start_at", "stop_at"):
            field = QLineEdit(getattr(instance, key))
            field.setPlaceholderText("08:30")
            field.setMaximumWidth(120)
            field.editingFinished.connect(lambda key=key, field=field: host.set_time(controller, key, field.text()))
            times[key] = field
        group = QLineEdit(instance.group)
        group.setPlaceholderText("Farm")
        group.setMaxLength(32)
        group.setMaximumWidth(200)
        group.editingFinished.connect(lambda: host.set_group(controller, group.text()))
        self.add(card(label("自动化", "Section"),
                      setting("分组", "同一分组的实例一起启动和停止 可以在 全部实例 里操作 也可以用 androidbox start --group 留空表示不分组", group),
                      divider(),
                      setting("保持游戏运行", "游戏关闭或闪退时自动重新打开 适合挂机和刷资源的游戏 填它的包名(在 应用 页能看到) 留空表示关闭", keep), divider(),
                      setting("每天定时启动", "Androidbox 在这个时间启动实例 24 小时制 比如 08:30 Androidbox 需要开着 最小化到托盘也行 留空表示不启动", times["start_at"]), divider(),
                      setting("每天定时停止", "在这个时间关闭实例 留空表示不关闭",
                              times["stop_at"])))

        saved = controller.emulator.snapshots()
        states = choice([(name, name) for name in saved] or [("还没有存档", "")], saved[0] if saved else "")
        states.setEnabled(bool(saved))
        load = button("读取", lambda: host.load_snapshot(controller, states.currentData()), kind="secondary")
        load.setEnabled(bool(saved))
        remove = button("删除", lambda: host.delete_snapshot(controller, states.currentData()), kind="secondary")
        remove.setEnabled(bool(saved))
        take = button("存档…", lambda: host.save_snapshot(controller), kind="secondary")
        self.add(card(label("存档", "Section"),
                      setting("保存当前状态", "把实例原样保存下来 包括应用 数据和画面 之后可以回到这一刻 需要 Android 正在运行", take), divider(),
                      setting("回到某个存档", "读取之前保存的存档 之后做的所有操作都会丢失", row(states, load, remove))))

        preset = button("保存…", lambda: host.save_preset(controller), kind="secondary")
        backup = button("备份", lambda: host.back_up(controller), kind="secondary")
        self.add(card(label("保留", "Section"),
                      setting("另存为预设", "把这个实例的处理器 内存 显示 帧率和附加功能保存到你的档案里 在任何使用这个档案的电脑上新建实例都能用同样的配置", preset), divider(),
                      setting("备份这个实例", "把它的应用 数据和设置保存成一个文件 可以在 全部实例 里恢复", backup)))

        redownload = button("重新下载", lambda: host.redownload_image(controller), kind="secondary")
        diagnose = button("保存…", lambda: host.collect_diagnostics(controller), kind="secondary")
        reboot = button("重启", controller.restart, kind="secondary")
        reboot.setEnabled(controller.state == "on")
        self.add(card(label("故障排查", "Section"),
                      setting("重启 Android", "完整重启 就像手机关机再开机 会跳过快速启动 所以 Android 从头干净启动 而不是接着上次的状态 需要 Android 正在运行", reboot), divider(),
                      setting("诊断信息", "把 Android 日志 这个实例的设置以及一份问题摘要(比如 ARM 转译器崩溃)打包成一个 zip 方便附在 bug 报告里", diagnose), divider(),
                      setting(f"{instance.android} image", "从 Google 重新下载这个实例的 Android 系统镜像 Android 提示未通过 Play 保护机制认证 或者看起来坏了时值得一试",
                              redownload)))

        reset = button("恢复出厂设置", lambda: confirm(
            host.dialog_parent(), "恢复出厂设置", f"清除 {instance.name} 上的所有应用和数据 此操作无法撤销", "全部清除", controller.factory_reset, danger=True), kind="danger")
        delete = button("删除实例", lambda: host.delete_instance(controller), kind="danger")
        self.add(card(label("危险操作", "Section"),
                      setting("恢复出厂设置", "清除所有应用和数据 像一台新手机", reset), divider(),
                      setting("删除实例", "移除这个实例及其中的一切", delete)))
        self.add_finder()


    def helper_card(self, controller):
        """The optional helper app: typing text Android's shell can't, and Android's notifications on this PC"""
        host = self.host
        instance = controller.instance
        intro = ("一个小应用 让 Androidbox 能输入波斯文 表情符号和其他非拉丁文字 并在这台电脑上显示这个实例的 Android 通知 它不能联网")
        if not helper.supported(instance.api):
            return card(label("Androidbox 助手", "Section"),
                        label(f"{intro} 它需要 Android 4.3 或更新版本 所以 {instance.android} 不提供",
                              "Muted", wrap=True))
        installed = controller.helper_installed
        if not controller.on:
            status = "启动 Android 后才能安装或移除助手"
        elif installed is None:
            status = "正在检查…"
        else:
            status = "已安装" if installed else "未安装"
        shown = label(status, "Muted")
        action = button("移除" if installed else "安装", lambda: None, kind="secondary")
        action.setEnabled(controller.on and installed is not None)
        notify = Toggle(bool(instance.helper_notifications) and bool(installed))
        notify.setEnabled(controller.on and bool(installed))

        def finished(ok, message):
            if message:
                host.toast(message, "good" if ok else "bad")
            host.update_tray()
            self.refresh(controller)

        def installing(ok, message):
            finished(ok, message or ("Androidbox 助手已安装" if ok else "助手没有装上"))

        def removed(ok):
            finished(ok, "Androidbox 助手已移除" if ok else "助手无法移除")

        def toggled(on):
            def done(ok, message):
                if not ok:
                    notify.blockSignals(True)
                    notify.setChecked(False)
                    notify.blockSignals(False)
                finished(ok, message)
            controller.set_helper_notifications(on, done)

        def pressed():
            action.setEnabled(False)
            shown.setText("正在处理…")
            if installed:
                controller.remove_helper(removed)
            else:
                controller.install_helper(installing)

        action.clicked.connect(pressed)
        notify.toggled.connect(toggled)
        return card(label("Androidbox 助手", "Section"), label(intro, "Muted", wrap=True), divider(),
                    setting("助手应用", "在这个实例上安装或移除助手",
                            row(shown, action, spacing=10)), divider(),
                    setting("在这台电脑上显示 Android 通知", "这个实例开着时 Android 自己的通知会显示为桌面通知 静音和常驻通知会被跳过", notify))

    def phone_settings(self, controller):
        # A real phone keeps its own hardware, network, storage and system settings, so only what Androidbox
        # adds on top of it is here
        host = self.host
        instance = controller.instance
        autostart = Toggle(instance.autostart)
        autostart.toggled.connect(controller.set_autostart)
        wireless = ":" in instance.device
        self.add(card(label("你的手机", "Section"),
                      label(f"通过 {'Wi-Fi' if wireless else 'USB'} 连接 设备名 {instance.device} 屏幕是 {instance.width}×{instance.height} 启动这个实例就会在这里显示手机 停止只是不再显示 手机仍然开着", "Muted", wrap=True),
                      divider(),
                      setting("随 Androidbox 启动", "Androidbox 打开时就显示这台手机 前提是已经连接", autostart)))
        separate = Toggle(instance.separate_screen)
        separate.toggled.connect(controller.set_separate_screen)
        self.add(card(label("独立屏幕", "Section"),
                      setting("在独立屏幕上运行游戏", "Androidbox 把游戏放在它自己的第二块屏幕上显示 这样玩的时候手机还能干别的 打开这个开关时正在前台的应用会移过去 其他应用从底部的任务栏打开 两边都会有声音",
                              separate), divider(),
                      label("截图 录屏和键位会跟随独立屏幕 Claude Code 的 Androidbox 工具看到的仍然是手机自己的屏幕", "Muted", wrap=True)))
        self.add(self.helper_card(controller))
        keep = QLineEdit(instance.keep_running)
        keep.setPlaceholderText("com.example.game")
        keep.setMaximumWidth(260)
        keep.editingFinished.connect(lambda: host.set_automation(controller, keep_running=keep.text().strip()))
        self.add(card(label("自动化", "Section"),
                      setting("保持游戏运行", "游戏关闭或闪退时自动在手机上重新打开 填它的包名(在 应用 页能看到) 留空表示关闭", keep)))
        diagnose = button("保存…", lambda: host.collect_diagnostics(controller), kind="secondary")
        self.add(card(label("故障排查", "Section"),
                      label("如果画面一直是黑的 请解锁手机 并确认它仍然允许这台电脑进行 USB 调试",
                            "Muted", wrap=True), divider(),
                      setting("诊断信息", "把手机的日志和一份简要说明保存成一个 zip 提交问题时可以附上", diagnose)))
        delete = button("移除手机", lambda: host.delete_instance(controller), kind="danger")
        self.add(card(label("移除", "Section"),
                      setting("移除这台手机", "从 Androidbox 的列表里去掉 手机上的任何东西都不会动", delete)))
        self.add_finder()


class InstancesPage(Page):
    def __init__(self, host):
        super().__init__(width=900)
        self.host = host
        self.live = []

    def update_live(self):
        # Fresh pictures and meters, without rebuilding the cards under the mouse
        for controller, thumb, stats in self.live:
            try:
                if controller.thumb:
                    thumb.setPixmap(controller.thumb.scaled(thumb.size(), Qt.AspectRatioMode.KeepAspectRatio,
                                                            Qt.TransformationMode.SmoothTransformation))
                elif thumb.pixmap():
                    thumb.clear()
                    thumb.setText(controller.instance.initials)
                usage = controller.usage
                stats.setText(f"{usage[0]:.0f}% CPU  ·  {usage[1]:.1f} GB" if usage else "")
            except RuntimeError:
                # The card was rebuilt while this one was waiting to be updated
                continue

    def cards(self):
        """Everything the cards and their buttons are made from that a controller can change"""
        return tuple((controller.state, repr(controller.instance)) for controller in self.host.controllers.values())

    def catch_up(self):
        if self.cards() != self.shown:
            self.refresh()

    def refresh(self):
        self.clear()
        host = self.host
        self.shown = self.cards()
        self.intro("实例", "同时运行多个 Android 每个都有自己的应用 账号和设置")
        running = any(c.state not in ("off", "crashed") for c in host.controllers.values())
        stop_all = button("全部停止", host.stop_all, kind="secondary")
        stop_all.setEnabled(running)
        start_all = button("全部启动", host.start_all, kind="secondary")
        start_all.setEnabled(any(c.state in ("off", "crashed") for c in host.controllers.values()))
        tile = button("并排显示", host.arrange, kind="secondary")
        tile.setEnabled(any(c.on for c in host.controllers.values()))
        groups = []
        if host.groups():
            groups = [button("分组", kind="secondary")]
            menu = QMenu(groups[0])
            for number, group in enumerate(host.groups()):
                if number:
                    menu.addSeparator()
                menu.addAction(f"启动 {group}", lambda g=group: host.start_group(g))
                menu.addAction(f"停止 {group}", lambda g=group: host.stop_group(g))
            groups[0].setMenu(menu)
        self.add(row(button("新建实例", host.new_instance, kind="secondary" if host.controllers else None),
                     button("连接你的手机", host.connect_phone, kind="secondary"),
                     button("恢复备份", host.restore_backup, kind="secondary"), tile, start_all, stop_all,
                     *groups, None))
        tiles = []
        self.live = []
        for controller in host.controllers.values():
            instance = controller.instance
            color = COLORS["green"] if controller.state == "on" else COLORS["faint"]
            thumb = QLabel(instance.initials)
            thumb.setAlignment(Qt.AlignmentFlag.AlignCenter)
            thumb.setFixedSize(66, max(66, round(66 * instance.height / instance.width)))
            styled(thumb, lambda widget: widget.setStyleSheet(
                f"background: {COLORS['input']}; border-radius: 8px; color: {COLORS['faint']}; font-size: 18pt;"))
            stats = label("", "Small")
            self.live.append((controller, thumb, stats))
            words = column(label(instance.name, "Subheading"),
                           label(f"<span style='color:{color}'>●</span>  {STATES.get(controller.state, '已关闭')}",
                                 "Muted"),
                           label(f"{instance.android}  ·  {instance.width}×{instance.height}" if instance.real
                                 else f"{instance.android}  ·  {instances.display_name(instance.resolution)}", "Small"),
                           label(f"通过 {'Wi-Fi' if ':' in instance.device else 'USB'} 连接  ·  {instance.device}"
                                 if instance.real else
                                 f"{instance.cores} 核  ·  {instance.ram // 1024} GB  ·  {instance.fps} FPS",
                                 "Small"), stats, spacing=2)
            if controller.state in ("off", "crashed"):
                power = button("启动", controller.start)
            else:
                power = button("停止", controller.stop, kind="secondary")
                power.setEnabled(controller.state != "stopping")
            more = menu_button([
                ("在独立窗口中打开", lambda c=controller: host.pop_out(c)),
                ("创建桌面快捷方式", lambda c=controller: host.shortcut_for(c)),
                ("克隆", lambda c=controller: host.clone_instance(c)),
                ("备份", lambda c=controller: host.back_up(c)),
                (None, None),
                ("删除", lambda c=controller: host.delete_instance(c)),
            ])
            actions = row(power, button("打开", lambda c=controller: host.select(c.instance.id), kind="secondary"),
                          None, more, spacing=8)
            tiles.append(card(row(thumb, column(words, None, actions, spacing=10), spacing=14), spacing=0))
        if tiles:
            grid = QWidget()
            layout = QGridLayout(grid)
            layout.setContentsMargins(0, 0, 0, 0)
            layout.setSpacing(12)
            for index, tile_card in enumerate(tiles):
                layout.addWidget(tile_card, index // 2, index % 2)
            layout.setColumnStretch(0, 1)
            layout.setColumnStretch(1, 1)
            self.add(label(f"你的实例 · {len(tiles)}", "Section"), grid)
            self.update_live()
        else:
            self.add(card(label("创建第一个实例", "Heading"),
                          label("实例就是一台独立的 Android 有自己的应用 账号和设置",
                                "Muted", wrap=True),
                          row(button("新建实例", host.new_instance), None)))

        sync = Toggle(host.prefs["sync_input"])
        sync.toggled.connect(lambda on: host.set_pref("sync_input", on))
        fps = Toggle(host.prefs["show_fps"])
        fps.toggled.connect(lambda on: host.set_pref("show_fps", on))
        compact = Toggle(host.prefs["compact_tools"])
        compact.toggled.connect(lambda on: host.set_pref("compact_tools", on))
        look = choice(theme.NAMES, host.prefs["theme"])
        look.currentIndexChanged.connect(lambda _, box=look: host.set_theme(box.currentData(), box))
        updates = Toggle(host.prefs["check_updates"])
        updates.toggled.connect(lambda on: host.set_pref("check_updates", on))
        automatic = Toggle(host.prefs["auto_update"] and system.can_update())
        automatic.setEnabled(system.can_update())
        automatic.toggled.connect(lambda on: host.set_pref("auto_update", on))
        check_now = button("立即检查", host.check_now, kind="secondary")
        shared_list = Toggle(host.prefs["game_list"])
        drafts = Toggle(host.prefs["game_list_drafts"])
        drafts.setEnabled(host.prefs["game_list"])
        shared_list.toggled.connect(lambda on: (host.set_pref("game_list", on), drafts.setEnabled(on)))
        drafts.toggled.connect(lambda on: host.set_pref("game_list_drafts", on))
        access = Toggle(host.prefs["claude_access"])
        access.toggled.connect(lambda on: host.set_pref("claude_access", on))
        self.add(card(label("全局", "Section"),
                      setting("同步输入", "把你在当前实例上的点击和按键同步到其他所有正在运行的实例 它们的显示设置相同时效果最好", sync),
                      divider(),
                      setting("显示帧率和资源占用", "在画面角落显示每秒帧数 以及模拟器占用的处理器和内存", fps),
                      divider(),
                      setting("紧凑工具栏", "让画面下方那排工具按钮变小",
                              compact), divider(),
                      setting("主题", "默认是 经典 故障风 与 wolklaw.dev 一致 靛蓝 薄荷绿 直角 还有时不时撕裂一下的洋红和青色分离效果 立即生效", look), divider(),
                      setting("检查更新", f"当前是 Androidbox {VERSION}(汉化版) Androidbox 启动时以及运行期间每隔几小时会去 GitHub 检查是否有新版本 " + ("" if system.can_update() else
                                                   " 这里只是提示 这个副本不能自己替换自己 在 SparkOS 上 新版本随系统更新一起到来"),
                              updates), divider(),
                      setting("自动下载更新", "在后台下载新版本并用 GitHub 的校验值核对 安装前 Androidbox 会先问你要不要重启 不会自己重启 " + ("" if system.can_update() else
                                                                ("只有安装版才能这样做" if native.WINDOWS else
                                                                 " 只有用 install.sh 安装 且不在只读系统文件夹里的副本才能这样做")),
                              automatic), divider(),
                      setting("立即检查更新", "马上去 GitHub 检查", check_now), divider(),
                      setting("游戏列表", "每天从 GitHub 读取一次共享的游戏兼容性列表 显示在 应用 页 并在你第一次打开某个游戏时推荐它的配置 不会上传任何东西", shared_list), divider(),
                      setting("边玩边起草游戏列表条目", "默认关闭 打开后只在这台电脑上记录你装的每个游戏在前台玩了多久 以及 Android 有没有因为闪退关掉它 一个游戏列表里没有的游戏玩了大约 10 分钟后 Androidbox 会给出填好的条目 让你检查后在 GitHub 上提交 你不提交就什么都不会发送", drafts),
                      divider(),
                      setting("允许 Claude Code 控制 Android", "让这台电脑上的 Claude Code 在正在运行的实例上点击 输入 截图和安装应用来测试 可以作为 MCP 服务器 也可以通过 Androidbox 文件夹里的辅助脚本", access), divider(),
                      setting("远程游玩", "在同一网络里另一台设备的浏览器上显示正在运行的实例 可以点击 按键和打字 暂时没有声音 它用的是普通 HTTP 所以同一网络里拿到链接的任何人都能控制你的实例 用完请关掉", remote.controls(host))))

        tray = Toggle(host.prefs["close_to_tray"])
        tray.toggled.connect(lambda on: host.set_pref("close_to_tray", on))
        windows = Toggle(system.starts_with_windows())
        windows.toggled.connect(host.set_start_with_windows)
        boss = QKeySequenceEdit(QKeySequence(host.prefs["boss_key"]))
        boss.setMaximumSequenceLength(1)
        boss.setClearButtonEnabled(True)
        boss.setFixedWidth(170)
        boss.editingFinished.connect(lambda: host.set_boss_key(boss.keySequence().toString()))
        move = button("移动…", host.move_files, kind="secondary")
        default_storage = host.prefs["default_storage_path"]
        choose_storage = button("选择…", host.choose_default_storage, kind="secondary")
        default_storage_default = button("Default", host.clear_default_storage, kind="secondary")
        self.add(card(label("这台电脑", "Section"),
                      setting("在托盘中保持运行", "关闭窗口时隐藏 Androidbox Android 继续运行 挂机游戏不中断 从托盘图标退出", tray), divider(),
                      setting("开机自启" if native.WINDOWS else "登录时启动",
                              "登录系统时在托盘中打开 Androidbox 并启动设置为 随 Androidbox 启动 的实例", windows), divider(),
                      setting("老板键", f"一个在任何程序里都能用的快捷键 它会隐藏所有 Androidbox 窗口并让 Android 静音 再按一次就恢复 需要 Ctrl Alt Shift 或 {MODIFIER_KEY} 加一个键" + LINUX_SHORTCUTS, boss),
                      divider(),
                      setting("Androidbox 文件存放位置", f"{paths.HOME}\nAndroid 镜像 实例和档案 如果这个磁盘空间不够 可以挪到别的盘", move), divider(),
                      setting("新实例的默认位置",
                              (default_storage or "和 Androidbox 本身同一个文件夹") +
                              "\n新建实例时如果不另选位置 文件就放这里 适合把大型游戏放到系统盘以外",
                              row(choose_storage, default_storage_default)), divider(),
                      setting("下载镜像源",
                              (f"已添加 {len(host.prefs['mirrors'])} 个" if host.prefs["mirrors"] else "仅 Google") +
                              "\nGoogle 服务器慢或被墙时 从其他来源下载 Android 镜像和工具 下载内容仍会核对校验值",
                              button("编辑…", lambda: host.edit_mirrors(self.refresh), kind="secondary"))))

        shortcuts = [("F11", "全屏"), ("Ctrl+Shift+S", "截图"), ("Ctrl+Shift+R", "录屏"),
                     ("Ctrl+Shift+K", "开关游戏键位"), ("Ctrl+Shift+E", "编辑游戏键位"),
                     ("Ctrl+Shift+M", "录制宏"), ("Ctrl+Shift+O", "旋转"),
                     ("Ctrl+Shift+W", "在独立窗口中打开"), ("Ctrl+K", "搜索全部"),
                     ("Ctrl+I", "显示或隐藏检查器"), ("Esc", "Android 中返回")]
        lines = [row(label(keys, "Subheading"), label(what, "Muted"), None, spacing=16) for keys, what in shortcuts]
        for line in lines:
            line.layout().itemAt(0).widget().setFixedWidth(140)
        self.add(card(label("键盘快捷键", "Section"), *lines, spacing=6))


class ProfilePage(Page):
    def __init__(self, host):
        super().__init__()
        self.host = host

    def refresh(self):
        self.clear()
        host = self.host
        self.intro("档案", "档案把你的游戏键位 宏 预设和偏好设置放在一起 切换档案即可一次全部换掉 也可以在多台电脑间同步")
        self.add(row(button("新建档案", host.new_profile),
                     button("导入档案", host.import_profile, kind="secondary"), None))
        current = profiles.active()
        rows = []
        for name in profiles.names():
            layouts, saved, presets = profiles.summary(name)
            detail = f"{plural(layouts, '个游戏布局')}  ·  {plural(saved, '个宏')}  ·  {plural(presets, '个预设')}"
            words = column(label(name, "Subheading"), label(detail, "Small"), spacing=2)
            if name == current:
                status = label("当前使用", "Small")
                styled(status, lambda widget: widget.setStyleSheet(f"color: {COLORS['green']};"))
            else:
                status = button("切换", lambda n=name: host.switch_profile(n), kind="secondary")
            more = menu_button([
                ("重命名", lambda n=name: host.rename_profile(n)),
                ("复制一份", lambda n=name: host.duplicate_profile(n)),
                ("导出", lambda n=name: host.export_profile(n)),
                (None, None),
                ("删除", lambda n=name: host.delete_profile(n)),
            ])
            rows.append(row(avatar(instances.initials(name), "accent" if name == current else "raised"),
                            words, None, status, more, spacing=10))
        self.add(card(label(f"你的档案 · {len(rows)}", "Section"), *rows, spacing=12))
        self.add(self.sync_card())
        self.add(self.presets_card(current))

    def sync_card(self):
        host = self.host
        folder = profiles.sync_folder()
        intro = label("选一个由 OneDrive Dropbox Google Drive 或 Syncthing 同步的文件夹 Androidbox 把档案存在那里 使用同一文件夹的电脑就能共享 Androidbox 自己不会上传任何东西 实例和其中的应用仍留在各自的电脑上", "Muted", wrap=True)
        if not folder:
            return card(label("多台电脑间同步", "Section"), intro,
                        row(button("选择文件夹", host.choose_sync_folder, kind="secondary"), None))
        lines = [label("多台电脑间同步", "Section"), intro, pair("文件夹", folder)]
        if profiles.sync_missing():
            warning = label("那个文件夹现在不可用 Androidbox 暂时使用这台电脑上的副本 等它恢复后再切回去", "Small", wrap=True)
            styled(warning, lambda widget: widget.setStyleSheet(f"color: {COLORS['yellow']};"))
            lines.append(warning)
        lines.append(row(button("更换文件夹", host.choose_sync_folder, kind="secondary"),
                         button("停止同步", host.stop_syncing, kind="secondary"), None))
        return card(*lines)

    def presets_card(self, current):
        saved = profiles.presets()
        lines = [label(f"{current} 中的预设", "Section")]
        if not saved:
            lines.append(label("还没有预设 打开某个实例的设置 选择 另存为预设 新建实例时就会看到它们", "Muted", wrap=True))
        for number, values in enumerate(saved):
            if number:
                lines.append(divider())
            example = instances.from_dict(values, id="preset", slot=0)
            words = column(label(values["name"], "Subheading"),
                           label(f"{example.android}  ·  {instances.display_name(example.resolution)}  ·  {example.cores} 核  ·  "
                                 f"{example.ram // 1024} GB  ·  {example.fps} FPS", "Small"), spacing=2)
            lines.append(row(words, None, button("删除", lambda n=values["name"]: self.host.delete_preset(n),
                                                 kind="secondary")))
        return card(*lines)


class MacroEditor(Modal):
    """The steps of one macro, with the wait before each and a way to drop the ones you don't want"""

    def __init__(self, parent, controller, name):
        super().__init__(parent, f"编辑 {name}",
                         "每一步是一次点击 滑动 长按 按键或智能步骤 可以修改等待时长 或删掉它 智能步骤会等待画面 或者根据画面内容决定下一步",
                         width=700)
        self.controller = controller
        self.name = name
        self.reading_screen = False
        self.add(row(button("在开头添加智能步骤", lambda: self.add_wait(-1), kind="secondary"), None))
        holder = QWidget()
        self.rows = QVBoxLayout(holder)
        self.rows.setContentsMargins(0, 0, 8, 0)
        self.rows.setSpacing(6)
        self.rows.setAlignment(Qt.AlignmentFlag.AlignTop)
        scroll = QScrollArea()
        scroll.setWidget(holder)
        scroll.setWidgetResizable(True)
        scroll.setFixedHeight(380)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        # Otherwise the dialog stretches to fill the window around it
        scroll.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.add(scroll)
        self.action("完成")
        self.render()

    def macro(self):
        return json.loads(macros.file(self.name).read_text())

    def render(self):
        while self.rows.count():
            self.rows.takeAt(0).widget().deleteLater()
        found = macros.actions(self.macro())
        if not found:
            self.rows.addWidget(label("这个宏已经没有步骤了", "Muted"))
        for number, action in enumerate(found):
            wait = QDoubleSpinBox()
            wait.setRange(0.0, 600.0)
            wait.setDecimals(2)
            wait.setSingleStep(0.1)
            wait.setSuffix(" s")
            wait.setValue(action["wait"])
            wait.setFixedWidth(96)
            wait.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.NoButtons)
            wait.editingFinished.connect(lambda n=number, box=wait: self.change_wait(n, box))
            step = label(f"{number + 1}", "Small")
            step.setFixedWidth(26)
            extra = []
            if "step" in action:
                if "reference" in action["step"] or "picture" in action["step"]:
                    status = label("", "Small")
                    extra = [status, button("立即检查", lambda _=False, a=action, s=status: self.check(a, s),
                                            kind="secondary")]
                if action["step"].get("wait") not in ("end", "repeat"):
                    extra.append(button("设置", lambda _=False, n=number, a=action: self.settings(n, a),
                                        kind="secondary"))
            else:
                extra = [button("在后面添加", lambda _=False, n=number: self.add_wait(n), kind="secondary")]
            self.rows.addWidget(row(step, label(action["label"], wrap=True), None, label("等待", "Small"), wait,
                                    *extra,
                                    button("移除", lambda _=False, n=number: self.remove(n), kind="secondary"),
                                    spacing=10))

    def save(self, macro):
        macros.write(macro)
        self.controller.macros_changed.emit()
        self.render()

    def change_wait(self, number, box):
        macro = self.macro()
        if abs(macros.actions(macro)[number]["wait"] - box.value()) > 0.004:
            self.save(macros.set_wait(macro, number, box.value()))

    def remove(self, number):
        self.save(macros.remove_action(self.macro(), number))

    def display(self):
        instance = self.controller.instance
        return self.macro().get("display") or [instance.width, instance.height]

    def ready(self):
        bridge, instance = self.controller.bridge, self.controller.instance
        if not bridge:
            self.controller.notify.emit("启动 Android 后才能添加或检查等待步骤", "text")
            return None
        if list(self.display()) != [instance.width, instance.height]:
            self.controller.notify.emit("这个宏录制时的显示尺寸和这个实例不同",
                                        "bad")
            return None
        return bridge

    def settings(self, number, action):
        StepSettings(self.parent(), action["step"],
                     lambda changes: self.save(macros.update_step(self.macro(), number, **changes))).open()

    def add_wait(self, after):
        bridge = self.ready()
        if not bridge or self.reading_screen:
            return
        # A phone's screenshot comes over adb, which can take seconds on Wi-Fi: not on the window's thread
        self.reading_screen = True
        background(bridge.screenshot, lambda png: self.wait_step(bridge, after, png),
                   lambda _: self.wait_step(bridge, after, b""))

    def wait_step(self, bridge, after, png):
        self.reading_screen = False
        try:
            if not self.isVisible():
                return
        except RuntimeError:
            # The editor was closed while the screen was on its way
            return
        pixmap = QPixmap()
        pixmap.loadFromData(png)
        if pixmap.isNull():
            self.controller.notify.emit("无法读取画面", "bad")
            return
        WaitStepDialog(self.parent(), bridge, self.display(), pixmap,
                       lambda steps, count: self.save(macros.add_steps(self.macro(), after, steps, count))).open()

    def check(self, action, status):
        bridge = self.ready()
        if not bridge:
            return
        if "picture" in action["step"]:
            status.setText("找到了" if macros.locate(bridge, self.display(), action["step"])
                           else "当前画面上没有")
            return
        gap = macros.distance(bridge, self.display(), action["step"])
        if gap is None:
            status.setText("无法读取画面")
        elif gap <= action["step"].get("tolerance", 0.08):
            status.setText("现在匹配")
        else:
            status.setText(f"不匹配(相差 {gap * 100:.0f}%)")


class StepSettings(Modal):
    """Changes how strict a smart step is and how long it tries. What it looks at stays as it was marked"""

    def __init__(self, parent, step, on_save):
        super().__init__(parent, "步骤设置", describe_for_settings(step), width=520)
        self.step = step
        self.on_save = on_save
        kind = step.get("wait")
        self.fields = {}
        if kind in macros.AREA_KINDS or kind == "find":
            self.fields["tolerance"] = choice([(f"{text}匹配", value) for value, text in vision.TOLERANCES],
                                              self.closest(step.get("tolerance", 0.08)))
        if kind == "still":
            self.fields["hold"] = choice([(f"静止 {value:g} 秒", value) for value in macros.HOLDS],
                                         step.get("hold", 1.0))
        if kind in ("area", "still", "find"):
            self.fields["timeout"] = choice([(text, value) for value, text in macros.TIMEOUTS],
                                            step.get("timeout", 30))
        if kind == "until":
            self.fields["max"] = choice([(f"最多 {value} 次", value) for value in macros.REPEATS],
                                        step.get("max", 50))
        if kind != "if":
            self.fields["then"] = choice([("停止宏", "stop"), ("继续执行", "go")],
                                         step.get("then", "stop"))
        for name, widget in self.fields.items():
            self.add(widget)
        self.cancel()
        self.action("保存", self.save)

    @staticmethod
    def closest(value):
        return min((tolerance for tolerance, _ in vision.TOLERANCES), key=lambda option: abs(option - value))

    def save(self):
        self.on_save({name: widget.currentData() for name, widget in self.fields.items()})
        return True


def describe_for_settings(step):
    return macros.describe_step(step) + " 要识别别的东西 请删掉这一步再重新添加"


class AreaPicker(QWidget):
    """A screenshot to drag a rectangle across. The area is kept as fractions of the screen"""

    def __init__(self, pixmap):
        super().__init__()
        self.pixmap = pixmap
        self.region = None
        self.anchor = None
        self.setFixedSize(640, 330)
        self.setCursor(Qt.CursorShape.CrossCursor)

    def image_rect(self):
        scaled = self.pixmap.size().scaled(self.size(), Qt.AspectRatioMode.KeepAspectRatio)
        return QRectF((self.width() - scaled.width()) / 2, (self.height() - scaled.height()) / 2,
                      scaled.width(), scaled.height())

    def fraction(self, point):
        rect = self.image_rect()
        return (min(max((point.x() - rect.left()) / rect.width(), 0.0), 1.0),
                min(max((point.y() - rect.top()) / rect.height(), 0.0), 1.0))

    def chosen(self):
        return self.region if self.region and self.region[2] >= 0.02 and self.region[3] >= 0.02 else None

    def mousePressEvent(self, event):
        self.anchor = self.fraction(event.position())
        self.region = (*self.anchor, 0.0, 0.0)
        self.update()

    def mouseMoveEvent(self, event):
        if self.anchor:
            x, y = self.fraction(event.position())
            self.region = (min(x, self.anchor[0]), min(y, self.anchor[1]),
                           abs(x - self.anchor[0]), abs(y - self.anchor[1]))
            self.update()

    def mouseReleaseEvent(self, event):
        self.anchor = None

    def paintEvent(self, event):
        painter = QPainter(self)
        rect = self.image_rect()
        painter.drawPixmap(rect.toRect(), self.pixmap)
        if self.region:
            left, top, span_x, span_y = self.region
            box = QRectF(rect.left() + left * rect.width(), rect.top() + top * rect.height(),
                         span_x * rect.width(), span_y * rect.height())
            accent = QColor(COLORS["accent"])
            painter.setPen(QPen(accent, 2))
            fill = QColor(accent)
            fill.setAlpha(60)
            painter.setBrush(fill)
            painter.drawRect(box)


class WaitStepDialog(Modal):
    AREA_HINT = ("框选一个只在合适时机出现的东西 比如某个按钮或标题 这是现在的画面")

    def __init__(self, parent, bridge, display, pixmap, on_add):
        super().__init__(parent, "添加智能步骤", "让宏等待游戏 或者根据画面内容决定下一步", width=700)
        self.bridge = bridge
        self.display = display
        self.on_add = on_add
        self.kind = choice([("等到框选区域变成现在这个样子", "area"),
                            ("等到画面不再变化(加载画面)", "still"),
                            ("如果框选区域是现在这个样子 就执行接下来的步骤", "if"),
                            ("重复接下来的步骤 直到框选区域变成现在这个样子", "until"),
                            ("无论框选的图片出现在哪里都点击它", "find")], "area")
        self.kind.currentIndexChanged.connect(self.kind_changed)
        self.picker = AreaPicker(pixmap)
        self.hint = label(self.AREA_HINT, "Small", wrap=True)
        self.tolerance = choice([(f"{text}匹配", value) for value, text in vision.TOLERANCES], 0.08)
        self.hold = choice([(f"静止 {value:g} 秒", value) for value in macros.HOLDS], 1.0)
        self.timeout = choice([(text, value) for value, text in macros.TIMEOUTS], 30)
        self.repeats = choice([(f"最多 {value} 次", value) for value in macros.REPEATS], 50)
        self.count = choice([(f"接下来的 {value} 步", value) for value in range(1, 11)], 1)
        self.then = choice([("停止宏", "stop"), ("继续执行", "go")], "stop")
        self.give_up = label("超时放弃", "Small")
        self.covers = label("覆盖范围", "Small")
        self.add(self.kind)
        self.add(self.picker)
        self.add(self.hint)
        self.add(row(label("匹配", "Small"), self.tolerance, self.hold, self.covers, self.count, None, spacing=10))
        self.add(row(self.give_up, self.timeout, self.repeats, label("然后", "Small"), self.then, None, spacing=10))
        self.cancel()
        self.action("添加步骤", self.add_step)
        self.kind_changed()

    def kind_changed(self):
        kind = self.kind.currentData()
        area = kind in macros.AREA_KINDS or kind == "find"
        for widget in (self.picker, self.hint, self.tolerance):
            widget.setVisible(area)
        self.hint.setText("在按钮或图标周围框一个小框 宏会在整个画面上寻找它 并点击它的中心" if kind == "find" else self.AREA_HINT)
        self.hold.setVisible(kind == "still")
        self.timeout.setVisible(kind in ("area", "still", "find"))
        self.give_up.setVisible(kind in ("area", "still", "find"))
        self.repeats.setVisible(kind == "until")
        self.covers.setVisible(kind in ("if", "until"))
        self.count.setVisible(kind in ("if", "until"))
        self.then.setVisible(kind != "if")

    def add_step(self):
        kind = self.kind.currentData()
        timeout, then = self.timeout.currentData(), self.then.currentData()
        if kind == "still":
            self.on_add([macros.new_step("still", timeout=timeout, hold=self.hold.currentData(), then=then)], 1)
            return True
        region = self.picker.chosen()
        if not region:
            self.hint.setText("先框选画面上要识别的部分")
            return False
        region = vision.clean_region(region)
        if kind == "find":
            picture = macros.mark_picture(self.bridge, self.display, region)
            if picture is None:
                self.hint.setText("无法读取画面 请重试")
                return False
            if max(picture["w"], picture["h"]) > vision.MAX_PICTURE:
                self.hint.setText("这个框太大 没法搜索 只框住按钮或图标 框小一点")
                return False
            if vision.flat(vision.decode(picture["pixels"])):
                self.hint.setText("这块画面几乎是纯色 几乎哪里都能匹配上 请把图标的边缘或图案也框进去")
                return False
            self.on_add([macros.new_step("find", region, picture=picture, tolerance=self.tolerance.currentData(),
                                         timeout=timeout, then=then, display=self.display)], 1)
            return True
        seen = macros.look(self.bridge, self.display, {"wait": "area", "region": region})
        if seen is None:
            self.hint.setText("无法读取画面 请重试")
            return False
        step = macros.new_step(kind, region, vision.encode(seen), self.tolerance.currentData(), timeout, then=then,
                               repeats=self.repeats.currentData())
        steps = {"area": [step], "if": [step, macros.new_step("end")],
                 "until": [macros.new_step("repeat"), step]}[kind]
        self.on_add(steps, self.count.currentData())
        return True


GAME_FRAME_RATES = (30, 60, 90, 120, 144, 240)
GENERIC_WORDS = {"android", "app", "apps", "game", "games", "mobile", "gp", "google", "free", "lite", "prod", "release"}


def app_name(package):
    # Android keeps an app's real name inside its package, so this guesses one from the package's own name
    parts = [part for part in package.split(".") if part]
    fallback = parts[-1] if parts else package
    word = next((part for part in reversed(parts) if part.lower() not in GENERIC_WORDS), fallback)
    return re.sub(r"[_-]+", " ", word).strip().title() or package


MEMORY_EVERY = 8000


def memory_text(kilobytes):
    megabytes = kilobytes / 1024
    return f"{megabytes / 1024:.1f} GB" if megabytes >= 1024 else f"{megabytes:.0f} MB"


# Rows of the Apps page built before it first shows, and in each turn after that
FIRST_ROWS, NEXT_ROWS = 12, 8


def filter_rows(box, apply):
    """Runs apply, which shows and hides the rows in box, with one new layout at the end instead of one per row"""
    box.layout().setEnabled(False)
    apply()
    box.layout().setEnabled(True)
    box.layout().invalidate()


class LibraryPage(Page):
    def __init__(self, host):
        super().__init__()
        self.host = host
        self.query = ""
        self.checking_list = False
        # Memory per running app, asked of Android only while this page is in view. One call covers every app
        self.used = {}
        self.used_for = None
        self.measuring = False
        self.lines = {}
        self.shown = None
        self.drawn = None
        # Counts builds, so rows still waiting to be added are dropped once the page is built again
        self.generation = 0
        self.meter = QTimer(self, interval=MEMORY_EVERY, timeout=self.measure)

    def showEvent(self, event):
        self.meter.start()
        self.measure()

    def hideEvent(self, event):
        self.meter.stop()

    def measure(self):
        controller = self.host.active()
        if self.measuring or not controller or not controller.on or not controller.running \
                or self.host.page != "library" or not self.isVisible():
            return
        self.measuring = True

        def done(found):
            self.measuring = False
            if self.host.active() is controller:
                self.used, self.used_for = found, controller
                self.show_memory(controller)

        self.host.run(controller.emulator.memory, done, lambda _: setattr(self, "measuring", False))

    def show_memory(self, controller):
        for package, (line, base) in self.lines.items():
            kilobytes = self.used.get(package) if self.used_for is controller else None
            running = package in controller.running
            try:
                line.setText(f"{base}  ·  {memory_text(kilobytes)}" if running and kilobytes else base)
            except RuntimeError:
                pass

    @staticmethod
    def contents(controller):
        """What a controller puts on this page, or None while it is still looking, so that is tried again"""
        if controller.on and controller.apps is None:
            return None
        return (controller, controller.on, tuple(controller.apps or ()), frozenset(controller.running),
                controller.instance.name, getattr(controller.instance, "api", None))

    def catch_up(self, controller):
        if self.shown is None or self.contents(controller) != self.shown:
            self.refresh(controller)

    def inputs(self, controller):
        """Everything the page is made from, to tell whether coming back to it needs it built again"""
        folder = profiles.keymaps()
        return (self.contents(controller), self.host.prefs["game_list"], self.host.prefs.get("theme"),
                id(gamelist.games()), repr(profiles.games()), str(folder),
                sorted(os.listdir(folder)) if folder.is_dir() else [])

    def visit(self, controller):
        """For coming to the page: building a long list of apps takes long enough to be felt, so it is kept"""
        if self.shown is None or self.inputs(controller) != self.drawn:
            self.refresh(controller)
        elif controller.on and self.host.prefs["game_list"]:
            self.check_list(controller)

    def refresh(self, controller):
        # Read before the old rows go: where the page is scrolled to
        scrolled = self.verticalScrollBar().value()
        self.generation += 1
        generation = self.generation
        self.clear()
        self.lines = {}
        self.drawn = self.inputs(controller)
        self.shown = self.contents(controller)
        host = self.host
        self.intro("应用和游戏", f"{controller.instance.name} 上安装的内容 可以打开应用 给游戏单独设置帧率 或在桌面上创建快捷方式")
        if not controller.on:
            self.add(card(label("启动 Android 才能看到已安装的内容", "Muted"),
                          row(button("启动 Android", controller.start), None)))
            return
        if controller.apps is None:
            self.add(card(label("正在查看已安装的内容…", "Muted")))
            def look():
                found = controller.emulator.apps()
                return found, controller.emulator.running_apps(found)

            host.run(look, lambda result: self.loaded(controller, *result), lambda _: None)
            return
        use_list = host.prefs["game_list"]
        if use_list:
            self.check_list(controller)
        refresh = button("刷新", lambda: self.reload(controller), kind="secondary")
        browse = button("游戏列表", lambda: host.show_page("gamelist"), kind="secondary")
        browse.setVisible(use_list)
        search = QLineEdit(self.query)
        search.setPlaceholderText("搜索应用")
        search.setClearButtonEnabled(True)
        search.setMinimumWidth(220)
        stop_all = button("全部停止", lambda: host.stop_all_apps(controller), kind="secondary")
        stop_all.setVisible(bool(controller.running))
        install = button("安装 APK…", lambda: host.pick_apps(controller), kind="secondary")
        self.add(row(search, None, stop_all, browse, install, refresh))
        found = []
        # Running apps first, then by name
        order = sorted(controller.apps, key=lambda p: (p not in controller.running, app_name(p).lower()))
        total = len(order)

        def make(package):
            name = app_name(package)
            own = profiles.game(package).get("fps", 0)
            rates = [("帧率 与实例相同", 0), *[(f"{fps} FPS", fps) for fps in GAME_FRAME_RATES]]
            rate = choice(rates, own)
            rate.setMinimumWidth(210)
            rate.currentIndexChanged.connect(lambda _, p=package, box=rate: host.set_game_fps(controller, p,
                                                                                               box.currentData()))
            alive = package in controller.running
            setup = "  ·  已设置键位" if keymap.profile(package).exists() else ""
            listed = gamelist.entry(package) if use_list else None
            name = listed["name"] if listed else name
            base = package + setup + ("  ·  运行中" if alive else "")
            detail = label(base, "Small")
            self.lines[package] = (detail, base)
            lines = [label(name, "Subheading"), detail]
            if listed:
                lines.append(self.list_line(controller, listed))
            words = column(*lines, spacing=2)
            from_list = [("使用游戏列表中的配置", lambda p=package: host.use_game_setup(controller, p))] \
                if listed and (listed.get("fps") or listed.get("controls")) else []
            notes = [("游戏列表备注", lambda found=listed: self.show_notes(found))] \
                if listed and listed.get("notes") else []
            more = menu_button([
                ("强制停止", lambda p=package: host.stop_app(controller, p)),
                ("创建桌面快捷方式", lambda p=package: host.shortcut_for(controller, p)),
                (None, None),
                *from_list, *notes,
                *([("分享到游戏列表…", lambda p=package, n=name: host.share_to_game_list(controller.instance.api, p, n)),
                   (None, None)] if use_list else []),
                ("清除数据", lambda p=package: host.clear_app_data(controller, p)),
                ("卸载", lambda p=package: host.uninstall_app(controller, p)),
            ])
            actions = [button("停止", lambda _=False, p=package: host.stop_app(controller, p), kind="secondary")] \
                if alive else []
            line = row(avatar(instances.initials(name), "raised"), words, None, rate, *actions,
                       button("打开", lambda _=False, p=package: self.open_app(controller, p)), more, spacing=10)
            found.append((f"{name} {package}".lower(), line))
            return line

        if order:
            heading = label("", "Section")
            nothing = label("没有匹配的应用", "Muted")

            # A page that was scrolled down is built whole, or it would jump back up while the rows arrive
            first = total if scrolled else min(total, FIRST_ROWS)
            box = card(heading, nothing, *[make(package) for package in order[:first]], spacing=12)

            def narrow(text):
                self.query = text
                words = text.lower().split()
                shown = 0

                def apply():
                    nonlocal shown
                    for haystack, line in found:
                        match = all(word in haystack for word in words)
                        line.setVisible(match)
                        shown += match
                    nothing.setVisible(not shown and len(found) == total)

                filter_rows(box, apply)
                heading.setText(f"已安装 · {total}" if not words or shown == total
                                else f"已安装 · {total} 个中的 {shown} 个")

            def add_more(start):
                if generation != self.generation or start >= total:
                    return
                for package in order[start:start + NEXT_ROWS]:
                    box.layout().addWidget(make(package))
                narrow(self.query)
                self.show_memory(controller)
                QTimer.singleShot(0, lambda: add_more(start + NEXT_ROWS))

            search.textChanged.connect(narrow)
            narrow(self.query)
            self.add(box)
            self.show_memory(controller)
            QTimer.singleShot(0, lambda: add_more(first))
        else:
            self.add(card(label("还没有安装任何东西 可以从 Google Play 获取应用 或者把 APK 文件拖到画面上",
                                "Muted", wrap=True)))

    def list_line(self, controller, listed):
        line = label(f"游戏列表 {gamelist.summary(listed, controller.instance.api)}", "Small")
        tone = {"yes": "green", "partly": "yellow", "no": "red"}[listed["works"]]
        styled(line, lambda widget: widget.setStyleSheet(f"color: {COLORS[tone]};"))
        tip = [listed["notes"]] if listed.get("notes") else []
        if listed.get("instance"):
            tip.append(f"建议的实例 {gamelist.instance_summary(listed)} 可以在 游戏列表 页创建")
        if tip:
            line.setToolTip("\n\n".join(tip))
        return line

    def show_notes(self, listed):
        modal = Modal(self.host.dialog_parent(), listed["name"], listed["notes"])
        modal.action("关闭")
        modal.open()

    def check_list(self, controller):
        # The list changes rarely, so it is downloaded at most once a day, in the background
        if self.checking_list or not gamelist.stale():
            return
        self.checking_list = True
        before = gamelist.games()

        def done(found):
            self.checking_list = False
            if found != before and self.host.page == "library" and self.host.active() is controller:
                self.refresh(controller)

        self.host.run(gamelist.refresh, done, lambda _: setattr(self, "checking_list", False))

    def loaded(self, controller, found, running):
        controller.apps = found
        controller.running = running
        if self.host.page == "library" and self.host.active() is controller:
            self.refresh(controller)

    def reload(self, controller):
        controller.apps = None
        self.refresh(controller)

    def open_app(self, controller, package):
        controller.launch(package)
        self.host.show_page("screen")


LIST_FILTERS = (("全部游戏", ""), ("可以运行", "yes"), ("部分可用", "partly"), ("无法运行", "no"),
                ("已在本机安装", "installed"), ("有配置", "setup"))


def when(seconds_ago):
    if seconds_ago < 90:
        return "刚刚"
    if seconds_ago < 90 * 60:
        return f"{round(seconds_ago / 60)} 分钟前"
    if seconds_ago < 36 * 60 * 60:
        return f"{round(seconds_ago / 3600)} 小时前"
    return f"{round(seconds_ago / 86400)} 天前"


class GameListPage(Page):
    """Every game on the shared list, not only the installed ones, with what to do about each"""

    def __init__(self, host):
        super().__init__()
        self.host = host
        self.query = ""
        self.only = ""
        self.fetching = False

    def refresh(self, controller=None):
        self.clear()
        host = self.host
        controller = host.active()
        self.intro("游戏列表", "由测试过的玩家提供的游戏在 Androidbox 上的运行情况 可以用某个游戏的配置直接获得它的帧率和键位 也可以添加你测试过的游戏")
        if not host.prefs["game_list"]:
            self.add(card(label("游戏列表已关闭 Androidbox 不会从 GitHub 读取它", "Muted",
                                wrap=True),
                          row(button("打开", lambda: (host.set_pref("game_list", True), self.fetch())), None)))
            return
        games = gamelist.games()
        checked = gamelist.checked()
        if self.fetching:
            status = "正在从 GitHub 读取列表…"
        elif checked:
            status = f"{plural(len(games), '个游戏')}  ·  更新于{when(time.time() - checked)}"
        else:
            status = "还没有从 GitHub 读取过"
        fetch = button("立即检查", self.fetch, kind="secondary")
        fetch.setEnabled(not self.fetching)
        contribute = button("添加游戏", lambda: host.open_link(gamelist.CONTRIBUTE), kind="secondary")
        self.add(row(label(status, "Muted"), None, contribute, fetch))
        if not games:
            if not checked and not self.fetching:
                self.fetch()
            self.add(card(label("暂时没有内容 第一次打开时会从 GitHub 下载列表 并保存下来供离线时使用", "Muted", wrap=True)))
            return

        self.drafts()
        installed = set(controller.apps or []) if controller and controller.on else set()
        if controller and controller.on and controller.apps is None:
            host.run(controller.emulator.apps, lambda found: self.apps_loaded(controller, found), lambda _: None)
        search = QLineEdit(self.query)
        search.setPlaceholderText("搜索游戏")
        search.setClearButtonEnabled(True)
        search.setMinimumWidth(220)
        only = choice(LIST_FILTERS, self.only)
        only.setMinimumWidth(180)
        self.add(row(search, only, None))

        heading = label("", "Section")
        nothing = label("没有匹配的游戏", "Muted")
        rows = []
        for entry in sorted(games.values(), key=lambda found: found["name"].lower()):
            line = self.game_row(controller, entry, entry["package"] in installed)
            haystack = f"{entry['name']} {entry['package']}".lower()
            tags = {entry["works"]} | ({"installed"} if entry["package"] in installed else set()) | \
                ({"setup"} if entry.get("fps") or entry.get("controls") else set())
            rows.append((haystack, tags, line))

        def narrow(*_):
            self.query = search.text()
            self.only = only.currentData()
            words = self.query.lower().split()
            shown = 0
            for haystack, tags, line in rows:
                match = all(word in haystack for word in words) and (not self.only or self.only in tags)
                line.setVisible(match)
                shown += match
            heading.setText(f"游戏 · {len(rows)}" if shown == len(rows) else f"游戏 · {len(rows)} 个中的 {shown} 个")
            nothing.setVisible(not shown)

        # The rows go into the card before they are filtered: showing one with no parent makes a window of it
        box = card(heading, nothing, *[line for _, _, line in rows], spacing=14)

        def filtered(*_):
            filter_rows(box, narrow)

        search.textChanged.connect(filtered)
        only.currentIndexChanged.connect(filtered)
        filtered()
        self.add(box)

    def drafts(self):
        # Games you played enough for an entry, while drafting is on, until you send, save or dismiss each one
        if not self.host.prefs["game_list_drafts"]:
            return
        waiting = gamelist.to_report()
        if not waiting:
            return
        rows = []
        for record in waiting:
            package, api = record["package"], record["api"]
            listed = gamelist.entry(package)
            name = listed["name"] if listed else app_name(package)
            crashes = record.get("crashes", 0)
            seen = f"在 {gamelist.android_name(api)} 上玩了 {gamelist.duration(record.get('seconds', 0))}  ·  " \
                + ("没有发现闪退" if not crashes else "闪退 1 次" if crashes == 1 else f"闪退 {crashes} 次")
            words = column(label(name, "Subheading"), label(package, "Small"), label(seen, "Small"), spacing=2)
            dismiss = button("忽略", lambda _=False, p=package, a=api: self.dismiss_draft(p, a), kind="secondary")
            draft = button("起草…", lambda _=False, p=package, a=api, n=name, r=record:
                           self.host.share_to_game_list(a, p, n, r))
            line = row(avatar(instances.initials(name), "raised"), words, dismiss, draft, spacing=10)
            line.layout().setStretchFactor(words, 1)
            rows.append(line)
        self.add(card(label(f"在这里玩过但不在列表里 · {len(rows)}", "Section"),
                      label("Androidbox 会根据你玩的时候看到的情况起草一个条目 提交前请检查", "Muted", wrap=True), *rows, spacing=12))

    def dismiss_draft(self, package, api):
        gamelist.mark(package, api, "done")
        self.refresh()

    def game_row(self, controller, entry, here):
        host = self.host
        package = entry["package"]
        api = controller.instance.api if controller else None
        verdict = label(gamelist.summary(entry, api), "Small")
        tone = {"yes": "green", "partly": "yellow", "no": "red"}[entry["works"]]
        styled(verdict, lambda widget: widget.setStyleSheet(f"color: {COLORS[tone]};"))
        lines = [label(entry["name"], "Subheading"),
                 label(package + ("  ·  已安装" if here else ""), "Small"), verdict]
        if entry.get("notes"):
            lines.append(label(entry["notes"], "Muted", wrap=True))
        suggested = gamelist.instance_summary(entry)
        if suggested:
            lines.append(label(f"建议的实例 {suggested}", "Small"))
        words = column(*lines, spacing=2)
        actions = []
        if suggested:
            actions.append(button("为它新建实例", lambda: host.create_for_game(package), kind="secondary"))
        if entry.get("fps") or entry.get("controls"):
            actions.append(button("使用配置", lambda: host.use_game_setup(controller, package), kind="secondary"))
        if controller and controller.on and here:
            actions.append(button("打开", lambda: (controller.launch(package), host.show_page("screen"))))
        elif controller and controller.on and installer.has_playstore(controller.instance.api) \
                and entry["works"] != "no":
            actions.append(button("Google Play", lambda: host.open_in_play(controller, package)))
        line = row(avatar(instances.initials(entry["name"]), "raised"), words, *actions, spacing=10)
        line.layout().setStretchFactor(words, 1)
        return line

    def apps_loaded(self, controller, found):
        controller.apps = found
        if self.host.page == "gamelist":
            self.refresh()

    def fetch(self):
        if self.fetching:
            return
        self.fetching = True

        def done(_):
            self.fetching = False
            if self.host.page == "gamelist":
                self.refresh()

        def failed(_):
            self.fetching = False
            self.host.toast("无法从 GitHub 读取游戏列表 已保留现有的副本", "bad")
            if self.host.page == "gamelist":
                self.refresh()

        self.host.run(lambda: gamelist.download(), done, failed)
        if self.host.page == "gamelist":
            self.refresh()


class SetupPage(QWidget):
    def __init__(self, host):
        super().__init__()
        self.setObjectName("Page")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.host = host
        self.packages = []
        self.licenses = {}
        layout = QVBoxLayout(self)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        box = QFrame()
        box.setObjectName("Card")
        box.setFixedWidth(480)
        layout.addWidget(box)
        inner = QVBoxLayout(box)
        inner.setContentsMargins(32, 32, 32, 28)
        inner.setSpacing(12)
        inner.addWidget(avatar(ICONS["screen"], "accent", 64, glyph=True),
                        alignment=Qt.AlignmentFlag.AlignHCenter)
        self.title = label("欢迎使用 Androidbox", "Heading")
        self.title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.text = label(f"Androidbox 会直接从 Google 下载官方 Android 模拟器和带 Google Play 的 {installer.IMAGE_NAME}", "Muted", wrap=True)
        self.text.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.detail = label("正在检查下载大小…", "Small")
        self.detail.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.bar = Bar(8)
        self.bar.hide()
        self.action = button("下载并安装", self.install, size="large")
        self.action.setEnabled(False)
        self.legal = button("Android SDK 许可协议", self.show_license, kind="link")
        self.legal.hide()
        self.mirrors = button("下载慢或被墙 使用镜像源", lambda: self.host.edit_mirrors(self.retry),
                              kind="link")
        for widget in (self.title, self.text, self.detail, self.bar):
            inner.addWidget(widget)
        inner.addSpacing(8)
        inner.addWidget(self.action)
        inner.addWidget(self.legal, alignment=Qt.AlignmentFlag.AlignHCenter)
        inner.addWidget(self.mirrors, alignment=Qt.AlignmentFlag.AlignHCenter)

    def begin(self, error=None):
        self.bar.hide()
        self.action.setText("下载并安装")
        self.action.setEnabled(False)
        self.detail.setText(error or "正在检查下载大小…")
        styled(self.detail, lambda widget: widget.setStyleSheet(f"color: {COLORS['red']};" if error else ""))
        self.host.run(installer.resolve, self.ready, self.offline)

    def ready(self, result):
        self.packages, self.licenses = result
        missing = [package for package in self.packages if not package.installed]
        size = sum(package.size for package in missing) / 1e9
        if self.detail.styleSheet() == "":
            self.detail.setText(f"{size:.1f} GB 只需下载一次 继续即表示你接受下方的许可协议")
        self.action.setEnabled(True)
        self.legal.show()

    def offline(self, error):
        self.detail.setText("无法连接 Google 请检查网络连接")
        styled(self.detail, lambda widget: widget.setStyleSheet(f"color: {COLORS['red']};"))
        self.action.setText("重试")
        self.action.setEnabled(True)
        self.action.clicked.disconnect()
        self.action.clicked.connect(self.retry)

    def retry(self):
        self.action.clicked.disconnect()
        self.action.clicked.connect(self.install)
        self.begin()

    def show_license(self):
        show_text(self.host.dialog_parent(), "Android SDK 许可协议", "\n\n".join(self.licenses.values()))

    def install(self):
        missing = [package for package in self.packages if not package.installed]
        self.title.setText("正在安装 Android")
        self.action.hide()
        self.legal.hide()
        self.mirrors.hide()
        self.bar.show()
        styled(self.detail, lambda widget: widget.setStyleSheet(""))
        last = [0.0]

        def progress(package, done, total, stage):
            now = time.monotonic()
            if now - last[0] >= 0.1 or done >= total:
                last[0] = now
                self.host.later(lambda: self.show_progress(missing.index(package), len(missing), package.label,
                                                           done, total, stage))

        self.host.run(lambda: installer.install(missing, progress), self.installed, self.failed)

    def show_progress(self, index, count, name, done, total, stage):
        verb = {"download": "正在下载", "verify": "正在校验", "unpack": "正在解压"}[stage]
        amount = f"  ·  {done / 1e6:,.0f} / {total / 1e6:,.0f} MB" if stage == "download" else ""
        self.text.setText(f"{verb} {name}…")
        self.detail.setText(f"第 {index + 1} 步 共 {count} 步{amount}")
        self.bar.set_fraction(done / max(total, 1))

    def installed(self, _):
        self.host.setup_finished()

    def failed(self, error):
        self.title.setText("欢迎使用 Androidbox")
        self.action.show()
        self.mirrors.show()
        self.begin(f"安装中止 {error}")


class NoAccelerationPage(QWidget):
    def __init__(self, host):
        super().__init__()
        self.setObjectName("Page")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        layout = QVBoxLayout(self)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        box = card(avatar(ICONS["info"], "yellow", 64, glyph=True),
                   label("开启虚拟化", "Heading"),
                   label("Android 需要 Windows 虚拟机监控程序平台 请在 启用或关闭 Windows 功能 里打开它 重启电脑 再重新打开 Androidbox" if native.WINDOWS else
                         "Android 需要 KVM 请在 BIOS 中开启虚拟化(SVM 或 VT-x) 并确保当前用户能打开 /dev/kvm 把自己加入 kvm 组 重新登录 再重新打开 Androidbox", "Muted", wrap=True),
                   *([button("打开 Windows 功能", lambda: subprocess.Popen(["OptionalFeatures.exe"]),
                             size="large")] if native.WINDOWS else []),
                   button("再次检查", host.check_acceleration, kind="secondary", size="large"))
        box.setFixedWidth(460)
        layout.addWidget(box)
