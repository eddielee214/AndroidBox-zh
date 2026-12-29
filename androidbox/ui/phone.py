import math
import queue
import threading
import time
from dataclasses import astuple

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QCursor, QImage, QKeySequence, QPainter, QPainterPath, QPen, QPixmap, QPolygonF
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QMenu, QWidget

from .. import emulator, gamepad, helper, installer, keymap, macros
from ..proto import emulator_controller_pb2 as pb
from .theme import COLORS
from .widgets import button, styled, text_font

MOUSE_TOUCH = 0
SCROLL_TOUCH = 9
SCROLL_STEP = 0.12
SCROLL_LIMIT = 0.6
ECO_INTERVAL = 1 / 20
PAD_INTERVAL = 16
PAD_IDLE_INTERVAL = 100
TURBO_INTERVAL = 45
LOOK_SPEED = 14
PINCH_TOUCHES = (7, 8)
TILT_DEGREES = 25.0
TILT_STEP = 0.25
TILT_INTERVAL = 0.016
DIRECTION_NAMES = ["上", "左", "下", "右"]
# Controls whose reach is drawn as a ring, which can be resized by dragging its edge
SIZED = (*keymap.FOUR_KEYS, "skill")
# Keys that belong to the desktop and are never bound: Meta opens the start menu
UNBINDABLE = {"Meta", "Super", "Hyper"}

HINTS = {
    None: "点击放置按键 拖动可移动 右键删除 滚轮调整大小",
    "aim": "按下用来开关射击模式的键 滚动滚轮调整灵敏度",
    "look": "按下环视时要按住的键 滚动滚轮调整灵敏度",
    "turbo": "按下按住即连点的键",
    "toggle": "按下按一次按住 再按一次松开的键",
    "macro": "按下播放宏的键 再把标签移到你想要的位置",
    "swipe": "按下这次滑动对应的键 再拖动箭头尖端调整方向",
}

ANDROID_KEYS = {
    Qt.Key.Key_Return: "Enter", Qt.Key.Key_Enter: "Enter", Qt.Key.Key_Backspace: "Backspace",
    Qt.Key.Key_Tab: "Tab", Qt.Key.Key_Escape: "Escape", Qt.Key.Key_Delete: "Delete",
    Qt.Key.Key_Left: "ArrowLeft", Qt.Key.Key_Right: "ArrowRight", Qt.Key.Key_Up: "ArrowUp",
    Qt.Key.Key_Down: "ArrowDown", Qt.Key.Key_Home: "Home", Qt.Key.Key_End: "End",
    Qt.Key.Key_PageUp: "PageUp", Qt.Key.Key_PageDown: "PageDown", Qt.Key.Key_Space: " ",
}

# Held modifiers go to Android only around keys that have no character, like Shift+Arrow to select text.
# Typed characters are sent as the character itself, so the Windows layout (Shift, AltGr) is already applied
MODIFIER_KEYS = ((Qt.KeyboardModifier.ShiftModifier, "Shift"), (Qt.KeyboardModifier.ControlModifier, "Control"),
                 (Qt.KeyboardModifier.AltModifier, "Alt"))


def typed_text(event):
    """The character this key press types with the active keyboard layout, or "" when it is a shortcut or a named key"""
    text = event.text()
    modifiers = event.modifiers()
    # Windows reports AltGr as Ctrl+Alt, so only Ctrl without Alt is a shortcut
    shortcut = modifiers & Qt.KeyboardModifier.ControlModifier and not modifiers & Qt.KeyboardModifier.AltModifier
    if event.key() in ANDROID_KEYS or shortcut or not text or not text.isprintable():
        return ""
    return text

PAD_KEYS = {
    "Pad A": "Enter", "Pad B": "GoBack", "Pad Start": "GoHome", "Pad Back": "AppSwitch",
    "Pad Up": "ArrowUp", "Pad Down": "ArrowDown", "Pad Left": "ArrowLeft", "Pad Right": "ArrowRight",
}

KEYDOWN, KEYUP = pb.KeyboardEvent.keydown, pb.KeyboardEvent.keyup
# Real gamepad buttons (BUTTON_A and friends) for the legacy OUYA/GameStick image, as the scancodes its
# key layout is given (see emulator.PAD_SCANCODES); the modern images it otherwise runs don't take them,
# so there every pad button keeps acting like a remote (Pad A opens, Pad B goes back) instead
GAMEPAD_CODES = {name: scancode for name, (scancode, _) in emulator.PAD_SCANCODES.items()}

MOUSE_BUTTONS = {Qt.MouseButton.LeftButton: "Mouse Left", Qt.MouseButton.RightButton: "Mouse Right"}


def key_name(event):
    modifiers = {Qt.Key.Key_Shift: "Shift", Qt.Key.Key_Control: "Ctrl", Qt.Key.Key_Alt: "Alt"}
    return modifiers.get(event.key()) or QKeySequence(event.key()).toString()


class Scroller:
    def __init__(self, phone):
        self.phone = phone
        self.lock = threading.Lock()
        self.origin = (0.5, 0.5)
        self.pending = (0.0, 0.0)
        self.busy = False

    def push(self, u, v, du, dv):
        with self.lock:
            self.origin = (u, v)
            self.pending = (self.pending[0] + du, self.pending[1] + dv)
            if self.busy:
                return
            self.busy = True
        threading.Thread(target=self.drain, daemon=True).start()

    def drain(self):
        while True:
            with self.lock:
                du, dv = self.pending
                if not du and not dv:
                    self.busy = False
                    return
                take = (max(-SCROLL_LIMIT, min(SCROLL_LIMIT, du)), max(-SCROLL_LIMIT, min(SCROLL_LIMIT, dv)))
                self.pending = (du - take[0], dv - take[1])
                u, v = self.origin
            self.drag(u, v, *take)

    def drag(self, u, v, du, dv):
        u = min(max(u, 0.05 - min(du, 0)), 0.95 - max(du, 0))
        v = min(max(v, 0.05 - min(dv, 0)), 0.95 - max(dv, 0))
        steps = 8
        self.touch(u, v, True)
        for step in range(1, steps + 1):
            time.sleep(0.01)
            self.touch(u + du * step / steps, v + dv * step / steps, True)
        time.sleep(0.05)
        self.touch(u + du, v + dv, False)

    def touch(self, u, v, down):
        bridge = self.phone.bridge
        if bridge and self.phone.controller:
            bridge.touch((SCROLL_TOUCH, *self.phone.device_point(u, v), down))


class Tilter:
    """Tips the virtual device to follow the tilt keys, the way a phone leans in someone's hands"""

    def __init__(self, phone):
        self.phone = phone
        self.target = (0.0, 0.0)
        self.current = (0.0, 0.0)
        self.base = 0
        self.wake = threading.Event()
        self.ended = False
        threading.Thread(target=self.run, daemon=True).start()

    def end(self):
        self.ended = True
        self.wake.set()

    def aim(self, sideways, forward):
        target = (max(-1.5, min(1.5, sideways)), max(-1.5, min(1.5, forward)))
        if target != self.target:
            self.target = target
            self.wake.set()

    def run(self):
        while True:
            self.wake.wait()
            self.wake.clear()
            if self.ended:
                return
            while self.current != self.target:
                bridge = self.phone.bridge
                if not bridge:
                    self.current = self.target
                    break
                if self.current == (0.0, 0.0):
                    try:
                        self.base = bridge.rotation()
                    except Exception:
                        self.base = 0
                self.current = tuple(self.approach(now, goal) for now, goal in zip(self.current, self.target))
                try:
                    bridge.tilt(self.current[1] * TILT_DEGREES, -self.current[0] * TILT_DEGREES, self.base)
                except Exception:
                    self.current = self.target
                time.sleep(TILT_INTERVAL)

    @staticmethod
    def approach(now, goal):
        return goal if abs(goal - now) <= TILT_STEP else now + TILT_STEP * (1 if goal > now else -1)


class Gestures:
    def __init__(self, phone):
        self.phone = phone
        self.queue = queue.Queue()
        threading.Thread(target=self.run, daemon=True).start()

    def run(self):
        while True:
            path = self.queue.get()
            if path is None:
                return
            for touches, pause in path:
                self.send(touches)
                time.sleep(pause)

    def end(self):
        self.queue.put(None)

    def send(self, touches):
        bridge = self.phone.bridge
        if bridge and self.phone.controller:
            for identifier, u, v, down in touches:
                bridge.touch((identifier, *self.phone.device_point(u, v), down))

    def swipe(self, identifier, start, end):
        steps = 10
        path = [([(identifier, *start, True)], 0.012)]
        for step in range(1, steps + 1):
            point = (start[0] + (end[0] - start[0]) * step / steps, start[1] + (end[1] - start[1]) * step / steps)
            path.append(([(identifier, *point, True)], 0.012))
        path.append(([(identifier, *end, False)], 0.0))
        self.queue.put(path)

    def pinch(self, u, v, closer):
        steps = 10
        spread = [0.18 - 0.14 * step / steps if closer else 0.04 + 0.14 * step / steps for step in range(steps + 1)]
        path = [([(PINCH_TOUCHES[0], u - gap, v, True), (PINCH_TOUCHES[1], u + gap, v, True)], 0.012)
                for gap in spread]
        path.append(([(PINCH_TOUCHES[0], u - spread[-1], v, False), (PINCH_TOUCHES[1], u + spread[-1], v, False)], 0))
        self.queue.put(path)


class EditBar(QFrame):
    def __init__(self, phone):
        super().__init__(phone)
        styled(self, lambda bar: bar.setStyleSheet(f"EditBar {{ background: {COLORS['surface']}; border-radius: 10px; }}"))
        layout = QHBoxLayout(self)
        layout.setContentsMargins(14, 8, 8, 8)
        layout.setSpacing(6)
        self.hint = QLabel()
        styled(self.hint, lambda hint: hint.setStyleSheet(f"color: {COLORS['text']}; background: transparent;"))
        self.hint.setMinimumWidth(300)
        layout.addWidget(self.hint)
        add = button("添加按键", kind="secondary")
        menu = QMenu(add)
        for text, action in (("摇杆", phone.add_joystick), ("瞄准(射击模式)", phone.add_aim),
                             ("环视(按住瞄准)", phone.add_look), ("开火", phone.add_fire),
                             ("开镜", phone.add_scope), ("技能(MOBA 施法)", phone.add_skill),
                             ("连点", phone.add_turbo), ("长按(冲刺 自动跑)", phone.add_toggle),
                             ("滑动", phone.add_swipe), ("重力感应(倾斜设备)", phone.add_tilt)):
            menu.addAction(text, action)
        self.macro_menu = menu.addMenu("运行宏")
        self.macro_menu.aboutToShow.connect(lambda: self.fill_macros(phone))
        add.setMenu(menu)
        layout.addWidget(add)
        layout.addWidget(button("清空", phone.clear_controls, kind="secondary"))
        layout.addWidget(button("完成", phone.finish_editing))
        self.hide()

    def fill_macros(self, phone):
        self.macro_menu.clear()
        saved = macros.load()
        for macro in saved:
            self.macro_menu.addAction(macro["name"], lambda name=macro["name"]: phone.add_macro(name))
        if not saved:
            self.macro_menu.addAction("还没有宏 请先录制一个").setEnabled(False)


class PhoneView(QWidget):
    frame_ready = Signal()
    editing_changed = Signal(bool)

    def __init__(self, host):
        super().__init__()
        self.host = host
        self.controller = None
        self.bridge = None
        self.image = None
        self.buffer = None
        self.rotation = 0
        self.latest = None
        self.scheduled = False
        self.last_frame = 0.0
        self.mask = None
        self.mask_key = None
        self.overlay = None
        self.overlay_state = None
        self.frames = 0
        self.fps = 0
        self.touching = False
        self.held = {}
        self.engine = keymap.Engine()
        self.controls = []
        self.package = None
        self.editing = False
        self.selected = None
        self.dragging = False
        self.bind_step = 0
        self.shooting = False
        self.lock_point = None
        self.gamepads = gamepad.open_gamepads()
        self.pad_pressed = set()
        self.pad_left = (0.0, 0.0)
        self.pad_looking = False
        self.pad_events = queue.Queue()
        threading.Thread(target=self.send_pad_events, daemon=True).start()

        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAcceptDrops(True)
        self.setMouseTracking(True)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)
        self.frame_ready.connect(self.take_frame, Qt.ConnectionType.QueuedConnection)
        self.restream_timer = QTimer(self, singleShot=True, interval=120, timeout=self.restream)
        self.fps_timer = QTimer(self, interval=1000, timeout=self.count_fps)
        self.fps_timer.start()
        self.pad_timer = QTimer(self, interval=PAD_INTERVAL, timeout=self.poll_pad)
        self.turbo_timer = QTimer(self, interval=TURBO_INTERVAL, timeout=self.pulse)
        self.gestures = Gestures(self)
        self.tilter = Tilter(self)
        self.dragging_end = False
        self.resizing = False
        self.wheel_steps = 0.0
        self.edit_bar = EditBar(self)
        self.scroller = Scroller(self)

    def show_controller(self, controller):
        if self.controller:
            self.controller.attached.disconnect(self.restream)
            self.controller.app_changed.disconnect(self.load_controls)
            self.controller.changed.disconnect(self.sync_input_method)
            self.controller.app_changed.disconnect(self.sync_input_method)
        # Released first: once the stream is let go of there is nowhere to send the releases
        self.release_input()
        self.stop_stream()
        self.finish_editing()
        self.controller = controller
        self.image = None
        if controller:
            controller.attached.connect(self.restream)
            controller.app_changed.connect(self.load_controls)
            controller.changed.connect(self.sync_input_method)
            controller.app_changed.connect(self.sync_input_method)
        self.load_controls()
        self.sync_input_method()
        self.restream()

    def sync_input_method(self):
        """The PC's input method (Persian, Chinese, the emoji picker) is only listened to when the helper can type
        what it produces, and not over a game's own keys, where it would get between them"""
        on = bool(self.controller and self.controller.can_type_unicode() and not self.game_controls_active())
        self.setAttribute(Qt.WidgetAttribute.WA_InputMethodEnabled, on)

    def inputMethodEvent(self, event):
        text = event.commitString()
        if text and self.bridge and not self.editing:
            self.type_text(text)
        event.accept()

    def type_text(self, text):
        """Android's text command only types ASCII, so anything else goes through the helper when it's there"""
        # Letters typed while the helper is still working go behind it, or they'd land before the text ahead of them
        if self.controller.can_type_unicode() and (helper.needs_helper(text) or self.controller.typing_busy):
            self.controller.type_unicode(text)
        else:
            self.bridge.text(text)

    def restream(self):
        self.stop_stream()
        if not (self.controller and self.controller.bridge and self.isVisible()):
            return
        self.bridge = self.controller.bridge
        ratio = self.devicePixelRatioF()
        self.bridge.watch(max(1, int(self.width() * ratio)), max(1, int(self.height() * ratio)), self.receive,
                          self.wants_frame)

    def stop_stream(self):
        if self.bridge:
            self.bridge.unwatch()
        self.bridge = None

    def wants_frame(self):
        # Asked before a frame is copied: eco mode keeps about 20 a second and drops the rest unseen
        controller = self.controller
        return not (controller and controller.instance.eco and time.monotonic() - self.last_frame < ECO_INTERVAL)

    def receive(self, data, width, height, rotation, depth):
        self.last_frame = time.monotonic()
        self.latest = (data, width, height, rotation, depth)
        if not self.scheduled:
            self.scheduled = True
            self.frame_ready.emit()

    def take_frame(self):
        self.scheduled = False
        if not self.latest:
            return
        self.buffer, width, height, self.rotation, depth = self.latest
        pixel = QImage.Format.Format_RGBX8888 if depth == 4 else QImage.Format.Format_RGB888
        self.image = QImage(self.buffer, width, height, width * depth, pixel)
        self.image.setDevicePixelRatio(self.devicePixelRatioF())
        self.frames += 1
        self.update()

    def count_fps(self):
        self.fps, self.frames = self.frames, 0
        if self.host.prefs["show_fps"]:
            self.update()

    def frame_rect(self):
        if not self.image:
            return QRectF(self.rect())
        size = self.image.deviceIndependentSize()
        # Round to whole logical pixels: a fractional rect makes the antialiased edge of the
        # rounded clip (and the smooth-scaled image draw) blend with the background, leaving a
        # thin stray line around the frame, most visible with no margin around it in full screen
        x = round((self.width() - size.width()) / 2)
        y = round((self.height() - size.height()) / 2)
        return QRectF(x, y, round(size.width()), round(size.height()))

    def frame_size(self):
        frame = self.frame_rect()
        return frame.width(), frame.height()

    def showEvent(self, event):
        self.restream()
        self.pad_timer.start()

    def hideEvent(self, event):
        self.pad_timer.stop()
        self.release_input()
        self.stop_stream()

    def resizeEvent(self, event):
        self.restream_timer.start()
        self.place_edit_bar()

    def corner_mask(self, rect):
        """The four slivers outside the frame's rounded corners. Painting these in the background colour rounds
        the frame without a clip path, which would keep every frame off Qt's plain copy of the image"""
        key = rect.getRect()
        if self.mask_key != key:
            outside = QPainterPath()
            outside.addRect(rect)
            inside = QPainterPath()
            inside.addRoundedRect(rect, 10, 10)
            self.mask, self.mask_key = outside.subtracted(inside), key
        return self.mask

    def paintEvent(self, event):
        painter = QPainter(self)
        background = QColor(COLORS["main"])
        if not self.image:
            painter.fillRect(self.rect(), background)
            return
        rect = self.frame_rect()
        # Only the margins: the frame is about to cover the rest
        full = self.rect()
        for margin in (QRectF(0, 0, full.width(), rect.top()),
                       QRectF(0, rect.bottom(), full.width(), full.height() - rect.bottom()),
                       QRectF(0, rect.top(), rect.left(), rect.height()),
                       QRectF(rect.right(), rect.top(), full.width() - rect.right(), rect.height())):
            if margin.width() > 0 and margin.height() > 0:
                painter.fillRect(margin, background)
        # A frame the stream made at exactly this size is copied as it is; only a mismatch needs smoothing
        size = self.image.deviceIndependentSize()
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform,
                              round(size.width()) != rect.width() or round(size.height()) != rect.height())
        painter.drawImage(rect, self.image)
        if self.editing:
            painter.fillRect(rect, QColor(0, 0, 0, 90))
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.fillPath(self.corner_mask(rect), background)
        prefs = self.host.prefs
        if self.controls and (self.editing or prefs["show_hints"] and prefs["game_controls"]):
            self.paint_overlay(painter, rect)
        if prefs["show_fps"]:
            painter.setFont(text_font(12, strong=True))
            painter.setPen(QColor(COLORS["green"]))
            usage = self.controller.usage if self.controller else None
            text = f"{self.fps} FPS" + (f"  ·  CPU {usage[0]:.0f}%  ·  RAM {usage[1]:.1f} GB" if usage else "")
            painter.drawText(rect.adjusted(12, 0, 0, -10), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignBottom,
                             text)
        if self.controller and (self.controller.recording_video or self.controller.recording_macro):
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(COLORS["red"]))
            painter.drawEllipse(QPointF(rect.right() - 18, rect.top() + 18), 6, 6)

    def paint_overlay(self, painter, rect):
        """The control hints, drawn once into a picture and reused until a control, the selection or the size
        changes, instead of being drawn again for every frame"""
        state = (rect.getRect(), self.devicePixelRatioF(), self.editing, self.selected, self.bind_step,
                 [astuple(control) for control in self.controls])
        if self.overlay is None or state != self.overlay_state:
            ratio = self.devicePixelRatioF()
            picture = QPixmap(int(self.width() * ratio), int(self.height() * ratio))
            picture.setDevicePixelRatio(ratio)
            picture.fill(Qt.GlobalColor.transparent)
            layer = QPainter(picture)
            layer.setRenderHint(QPainter.RenderHint.Antialiasing)
            self.paint_controls(layer, rect)
            layer.end()
            self.overlay, self.overlay_state = picture, state
        painter.drawPixmap(0, 0, self.overlay)

    def paint_controls(self, painter, rect):
        painter.setFont(text_font(12, strong=True))
        span = min(rect.width(), rect.height())
        for index, control in enumerate(self.controls):
            center = QPointF(rect.left() + control.x * rect.width(), rect.top() + control.y * rect.height())
            selected = self.editing and index == self.selected
            color = QColor(COLORS["accent"]) if selected else QColor(255, 255, 255, 150)
            painter.setPen(QPen(color, 2 if selected else 1.2))
            if control.kind in keymap.FOUR_KEYS:
                radius = control.size * span
                painter.setBrush(QColor(0, 0, 0, 80))
                if control.kind == "tilt":
                    painter.setPen(QPen(color, 2 if selected else 1.2, Qt.PenStyle.DashLine))
                painter.drawEllipse(center, radius, radius)
                painter.setPen(QColor("#ffffff"))
                for step, (dx, dy) in enumerate(keymap.DIRECTIONS):
                    text = control.keys[step]
                    if not text:
                        continue
                    width = max(28, painter.fontMetrics().horizontalAdvance(text) + 8)
                    spot = QRectF(center.x() + dx * radius * 0.66 - width / 2, center.y() + dy * radius * 0.66 - 12,
                                  width, 24)
                    if selected and step == self.bind_step:
                        painter.setPen(QColor(COLORS["accent"]))
                    painter.drawText(spot, Qt.AlignmentFlag.AlignCenter, text)
                    painter.setPen(QColor("#ffffff"))
                continue
            if control.kind in ("aim", "look"):
                painter.setBrush(QColor(0, 0, 0, 90))
                if control.kind == "look":
                    painter.setPen(QPen(color, 2 if selected else 1.2, Qt.PenStyle.DashLine))
                painter.drawEllipse(center, 22, 22)
                painter.setPen(QPen(color, 2 if selected else 1.2))
                for dx, dy in keymap.DIRECTIONS:
                    painter.drawLine(QPointF(center.x() + dx * 8, center.y() + dy * 8),
                                     QPointF(center.x() + dx * 18, center.y() + dy * 18))
                painter.setPen(QColor("#ffffff"))
                painter.drawText(QRectF(center.x() - 40, center.y() + 24, 80, 20), Qt.AlignmentFlag.AlignCenter,
                                 control.label() or "?")
                continue
            if control.kind == "skill" and self.editing:
                reach = control.size * span
                dashed = QPen(color, 1.2, Qt.PenStyle.DashLine)
                painter.setPen(dashed)
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawEllipse(center, reach, reach)
                painter.setPen(QPen(color, 2 if selected else 1.2))
            if control.kind == "swipe":
                self.paint_arrow(painter, rect, control, color, selected)
            if control.kind in ("turbo", "toggle"):
                painter.setBrush(Qt.BrushStyle.NoBrush)
                if control.kind == "toggle":
                    painter.setPen(QPen(color, 2 if selected else 1.2, Qt.PenStyle.DashLine))
                painter.drawEllipse(center, 22, 22)
                painter.setPen(QPen(color, 2 if selected else 1.2))
            text = control.label() or "?"
            if control.kind == "macro":
                text = f"{text or '?'} \u25b6 {control.macro}"
            width = max(30, painter.fontMetrics().horizontalAdvance(text) + 16)
            chip = QRectF(center.x() - width / 2, center.y() - 15, width, 30)
            painter.setBrush(QColor(0, 0, 0, 150))
            round_chip = control.kind in ("skill", "macro")
            painter.drawRoundedRect(chip, 15 if round_chip else 8, 15 if round_chip else 8)
            painter.setPen(QColor("#ffffff"))
            painter.drawText(chip, Qt.AlignmentFlag.AlignCenter, text)

    def paint_arrow(self, painter, rect, control, color, selected):
        start = QPointF(rect.left() + control.x * rect.width(), rect.top() + control.y * rect.height())
        end_u, end_v = control.end()
        end = QPointF(rect.left() + end_u * rect.width(), rect.top() + end_v * rect.height())
        painter.setPen(QPen(color, 3 if selected else 2))
        painter.drawLine(start, end)
        direction = end - start
        length = max((direction.x() ** 2 + direction.y() ** 2) ** 0.5, 1)
        unit = QPointF(direction.x() / length, direction.y() / length)
        side = QPointF(-unit.y(), unit.x())
        painter.setBrush(color)
        painter.drawPolygon(QPolygonF([end, end - unit * 14 + side * 7, end - unit * 14 - side * 7]))
        if self.editing:
            painter.setBrush(QColor(0, 0, 0, 150))
            painter.drawEllipse(end, 9, 9)
        painter.setPen(QPen(color, 2 if selected else 1.2))

    def normalized(self, position):
        rect = self.frame_rect()
        u = (position.x() - rect.left()) / rect.width()
        v = (position.y() - rect.top()) / rect.height()
        return min(max(u, 0.0), 1.0), min(max(v, 0.0), 1.0)

    def inside(self, position):
        return self.image is not None and self.frame_rect().contains(position)

    def device_point(self, u, v):
        width, height = self.controller.instance.width, self.controller.instance.height
        if self.rotation == 1:
            return (1 - v) * width, u * height
        if self.rotation == 2:
            return (1 - u) * width, (1 - v) * height
        if self.rotation == 3:
            return v * width, (1 - u) * height
        return u * width, v * height

    def send_touches(self, touches):
        if not self.bridge:
            return
        for identifier, u, v, down in touches:
            self.bridge.touch((identifier, *self.device_point(u, v), down))

    def game_controls_active(self):
        return self.host.prefs["game_controls"] and bool(self.controls)

    def handle(self, name, down):
        if not (self.game_controls_active() and self.engine.handles(name)):
            return False
        aim = self.engine.aim_control()
        if aim and name == aim.key:
            if aim.kind == "look":
                if down != self.shooting:
                    self.toggle_shooting(quiet=True)
            elif down:
                self.toggle_shooting()
            return True
        if down:
            for control in self.engine.swipes(name):
                self.gestures.swipe(self.engine.identifier(control), (control.x, control.y), control.end())
        if down:
            for control in self.engine.macros(name):
                self.controller.run_macro_named(control.macro)
        self.send_touches(self.engine.press(name, down, *self.frame_size()))
        self.steer_tilt()
        turbo = any(control.kind == "turbo" and self.engine.identifier(control) in self.engine.pressed
                    for control in self.controls)
        if turbo and not self.turbo_timer.isActive():
            self.turbo_timer.start()
        elif not turbo:
            self.turbo_timer.stop()
        return True

    def pulse(self):
        self.send_touches(self.engine.pulse())

    def steer_tilt(self):
        if self.engine.tilt_control():
            self.tilter.aim(*self.engine.tilt())

    def toggle_shooting(self, quiet=False):
        if self.shooting:
            self.stop_shooting()
            return
        self.shooting = True
        self.lock_point = self.mapToGlobal(self.frame_rect().center().toPoint())
        self.grabMouse()
        self.setCursor(Qt.CursorShape.BlankCursor)
        QCursor.setPos(self.lock_point)
        if quiet:
            return
        self.host.toast(f"射击模式 移动鼠标瞄准 按 {self.engine.aim_control().key} 找回鼠标指针")

    def stop_shooting(self):
        if not self.shooting:
            return
        self.shooting = False
        self.releaseMouse()
        self.unsetCursor()
        self.send_touches(self.engine.stop_looking())

    def mousePressEvent(self, event):
        self.setFocus()
        if self.shooting:
            name = MOUSE_BUTTONS.get(event.button())
            if name:
                self.handle(name, True)
            return
        if self.bridge and self.image is None:
            self.controller.wake()
            return
        if not self.bridge or not self.inside(event.position()):
            return
        if self.editing:
            self.edit_press(event)
            return
        if event.button() == Qt.MouseButton.LeftButton:
            self.touching = True
            self.send_touches([(MOUSE_TOUCH, *self.normalized(event.position()), True)])
        elif event.button() == Qt.MouseButton.RightButton:
            self.bridge.key("GoBack")
        elif event.button() == Qt.MouseButton.MiddleButton:
            self.bridge.key("GoHome")

    def mouseMoveEvent(self, event):
        if self.editing:
            if not self.dragging:
                edge = any(self.edge_at(control, event.position()) for control in self.controls)
                self.setCursor(Qt.CursorShape.SizeFDiagCursor if edge else Qt.CursorShape.ArrowCursor)
            if self.dragging and self.selected is not None:
                control = self.controls[self.selected]
                if self.resizing:
                    center, _ = self.ring(control)
                    offset = event.position() - center
                    rect = self.frame_rect()
                    control.size = min(0.3, max(0.04, math.hypot(offset.x(), offset.y())
                                                / min(rect.width(), rect.height())))
                elif self.dragging_end:
                    control.x2, control.y2 = self.normalized(event.position())
                else:
                    control.x, control.y = self.normalized(event.position())
                self.update()
        elif self.shooting:
            delta = event.globalPosition().toPoint() - self.lock_point
            if delta.manhattanLength():
                self.send_touches(self.engine.look(delta.x(), delta.y(), *self.frame_size()))
                QCursor.setPos(self.lock_point)
        elif self.touching and self.bridge:
            self.send_touches([(MOUSE_TOUCH, *self.normalized(event.position()), True)])
        elif self.game_controls_active():
            self.send_touches(self.engine.point(*self.normalized(event.position()), *self.frame_size()))

    def mouseReleaseEvent(self, event):
        if self.editing:
            if self.dragging:
                self.dragging = False
                self.dragging_end = False
                self.resizing = False
                self.save_controls()
            return
        if self.shooting:
            name = MOUSE_BUTTONS.get(event.button())
            if name:
                self.handle(name, False)
            return
        if self.touching and event.button() == Qt.MouseButton.LeftButton and self.bridge:
            self.touching = False
            self.send_touches([(MOUSE_TOUCH, *self.normalized(event.position()), False)])

    def wheelEvent(self, event):
        if self.editing:
            if self.selected is not None:
                # Shift (and Alt on some desktops) turns the wheel sideways, so either direction counts
                delta = event.angleDelta()
                self.wheel_steps += (delta.y() or delta.x()) / 120
                steps = int(self.wheel_steps)
                if steps:
                    self.wheel_steps -= steps
                    self.resize_control(self.controls[self.selected], steps)
            return
        if not self.bridge:
            return
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier and event.angleDelta().y():
            self.gestures.pinch(*self.normalized(event.position()), closer=event.angleDelta().y() < 0)
            return
        frame = self.frame_rect()
        du = event.angleDelta().x() / 120 * SCROLL_STEP * frame.height() / frame.width()
        dv = event.angleDelta().y() / 120 * SCROLL_STEP
        self.scroller.push(*self.normalized(event.position()), du, dv)

    def keyPressEvent(self, event):
        if self.editing:
            self.edit_key(event)
            return
        if not self.bridge:
            return
        name = key_name(event)
        if event.isAutoRepeat() and self.game_controls_active() and self.engine.handles(name):
            return
        if self.handle(name, True):
            return
        if not event.isAutoRepeat() and self.controller.trigger_macro(QKeySequence(event.keyCombination()).toString()):
            return
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier and not event.isAutoRepeat() \
                and self.controller.clipboard_shortcut(QKeySequence(event.key()).toString()):
            return
        text = typed_text(event)
        if text:
            self.type_text(text)
            return
        key = ANDROID_KEYS.get(event.key())
        if key:
            modifiers = [name for flag, name in MODIFIER_KEYS if event.modifiers() & flag]
            for name in modifiers:
                self.bridge.key(name, KEYDOWN)
            self.held[event.key()] = [key, *reversed(modifiers)]
            self.bridge.key(key, KEYDOWN)

    def keyReleaseEvent(self, event):
        if self.editing or not self.bridge or event.isAutoRepeat():
            return
        if self.handle(key_name(event), False):
            return
        for key in self.held.pop(event.key(), ()):
            self.bridge.key(key, KEYUP)

    def poll_pad(self):
        state = self.gamepads.poll() if self.window().isActiveWindow() else None
        # 60 checks a second only while a controller is there to be read
        interval = PAD_INTERVAL if state else PAD_IDLE_INTERVAL
        if self.pad_timer.interval() != interval:
            self.pad_timer.setInterval(interval)
        pressed, left, right = state or (set(), (0.0, 0.0), (0.0, 0.0))
        for name in sorted(pressed - self.pad_pressed):
            self.pad_button(name, True)
        for name in sorted(self.pad_pressed - pressed):
            self.pad_button(name, False)
        self.pad_pressed = pressed
        if self.editing or not self.bridge or not self.game_controls_active():
            return
        width, height = self.frame_size()
        if left != self.pad_left:
            self.pad_left = left
            self.send_touches(self.engine.stick(*left, width, height))
            self.steer_tilt()
        if any(right) and self.engine.aim_control():
            self.pad_looking = True
            self.send_touches(self.engine.look(right[0] * LOOK_SPEED, right[1] * LOOK_SPEED, width, height))
        elif self.pad_looking and not self.shooting:
            self.pad_looking = False
            self.send_touches(self.engine.stop_looking())

    def pad_button(self, name, down):
        if self.editing:
            if down:
                self.bind(name)
            return
        if not self.bridge or self.handle(name, down):
            return
        if self.controller.instance.api == installer.LEGACY_API:
            code = GAMEPAD_CODES.get(name)
            if code is not None:
                self.pad_events.put((self.controller.emulator, code, down))
                return
        key = PAD_KEYS.get(name)
        if key:
            self.bridge.key(key, KEYDOWN if down else KEYUP)

    def send_pad_events(self):
        # One at a time and in order, off the UI thread: each goes through the emulator's console
        while True:
            event = self.pad_events.get()
            if event is None:
                return
            target, code, down = event
            target.raw_key(code, down)

    def retire(self):
        """For a view that goes away with its window: lets its helper threads finish, which also lets it be freed"""
        self.pad_events.put(None)
        self.gestures.end()
        self.tilter.end()

    def focusNextPrevChild(self, forward):
        return False

    def focusOutEvent(self, event):
        self.release_input()

    def release_input(self):
        self.stop_shooting()
        self.turbo_timer.stop()
        self.tilter.aim(0.0, 0.0)
        if not self.bridge:
            self.held.clear()
            self.engine.release_all()
            return
        self.send_touches(self.engine.release_all())
        for keys in self.held.values():
            for key in keys:
                self.bridge.key(key, KEYUP)
        self.held.clear()
        self.pad_left = (0.0, 0.0)
        self.pad_looking = False
        if self.touching:
            self.touching = False
            self.bridge.touch((MOUSE_TOUCH, 0, 0, False))

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event):
        files = [url.toLocalFile() for url in event.mimeData().urls() if url.isLocalFile()]
        if files and self.controller:
            self.controller.open_files(files)

    def load_controls(self):
        self.stop_shooting()
        self.package = self.controller.package if self.controller else None
        self.controls = keymap.load(self.package) if self.package else []
        # The new layout forgets what the old one held, so that is lifted now
        self.send_touches(self.engine.release_all())
        self.engine.use(self.controls)
        self.selected = None
        self.update()

    def save_controls(self):
        if self.package:
            keymap.save(self.package, self.controls)
        self.engine.use(self.controls)
        self.host.controls_changed()

    def start_editing(self):
        if not self.controller or not self.controller.on:
            self.host.toast("请先启动 Android 并打开一个游戏")
            return
        if not self.package:
            self.host.toast("请先打开要设置的游戏")
            return
        self.release_input()
        self.editing = True
        self.select(None)
        self.edit_bar.show()
        self.place_edit_bar()
        self.setFocus()
        self.editing_changed.emit(True)

    def finish_editing(self):
        if not self.editing:
            return
        self.editing = False
        self.controls[:] = [control for control in self.controls if control.complete()]
        self.save_controls()
        self.edit_bar.hide()
        self.unsetCursor()
        self.editing_changed.emit(False)
        self.update()

    def place_edit_bar(self):
        self.edit_bar.adjustSize()
        self.edit_bar.move(max(0, (self.width() - self.edit_bar.width()) // 2), 12)

    def select(self, index):
        self.selected = index
        self.bind_step = 0
        kind = self.controls[index].kind if index is not None else None
        if kind in keymap.FOUR_KEYS:
            hint = f"请按 {DIRECTION_NAMES[self.bind_step]} 对应的键 拖动边缘或滚动滚轮可以调整大小"
        else:
            hint = HINTS.get(kind, "为这个位置按一个键或手柄按钮")
        self.edit_bar.hint.setText(hint)
        self.place_edit_bar()
        self.update()

    def control_at(self, position):
        rect = self.frame_rect()
        span = min(rect.width(), rect.height())
        # The selected ring's edge comes first, so it can be grabbed even where another control overlaps
        if self.selected is not None and self.edge_at(self.controls[self.selected], position):
            return self.selected, False
        for index in reversed(range(len(self.controls))):
            control = self.controls[index]
            if self.edge_at(control, position):
                return index, False
            if control.kind == "swipe":
                end_u, end_v = control.end()
                tip = QPointF(rect.left() + end_u * rect.width(), rect.top() + end_v * rect.height())
                if (position - tip).manhattanLength() <= 18:
                    return index, True
            center = QPointF(rect.left() + control.x * rect.width(), rect.top() + control.y * rect.height())
            reach = control.size * span if control.kind in keymap.FOUR_KEYS else 24
            if (position - center).manhattanLength() <= reach * 1.3:
                return index, False
        return None, False

    def ring(self, control):
        rect = self.frame_rect()
        center = QPointF(rect.left() + control.x * rect.width(), rect.top() + control.y * rect.height())
        return center, control.size * min(rect.width(), rect.height())

    def edge_at(self, control, position):
        if control.kind not in SIZED:
            return False
        center, radius = self.ring(control)
        offset = position - center
        return abs(math.hypot(offset.x(), offset.y()) - radius) <= 8

    def edit_press(self, event):
        index, tip = self.control_at(event.position())
        self.dragging_end = tip
        self.resizing = index is not None and self.edge_at(self.controls[index], event.position())
        if event.button() == Qt.MouseButton.RightButton:
            if index is not None:
                del self.controls[index]
                self.select(None)
                self.save_controls()
            return
        if index is None:
            self.controls[:] = [control for control in self.controls if control.complete()]
            self.controls.append(keymap.Control("tap", *self.normalized(event.position())))
            index = len(self.controls) - 1
        self.select(index)
        self.dragging = True

    def edit_key(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self.finish_editing()
        elif event.key() in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace) and self.selected is not None:
            del self.controls[self.selected]
            self.select(None)
            self.save_controls()
        elif not event.isAutoRepeat():
            self.bind(key_name(event))

    def bind(self, name):
        if self.selected is None or name in UNBINDABLE:
            return
        control = self.controls[self.selected]
        if control.kind in keymap.FOUR_KEYS:
            control.keys[self.bind_step] = name
            self.bind_step = (self.bind_step + 1) % 4
            self.edit_bar.hint.setText(f"请按 {DIRECTION_NAMES[self.bind_step]} 对应的键 拖动边缘或滚动滚轮可以调整大小")
        else:
            control.key = name
        self.save_controls()
        self.update()

    def resize_control(self, control, steps):
        if control.kind in ("aim", "look", "tilt"):
            control.speed = round(min(4.0, max(0.2, control.speed + steps * 0.1)), 2)
            self.host.toast(f"{'重力感应' if control.kind == 'tilt' else '瞄准'}灵敏度 {control.speed:.1f}")
        else:
            control.size = min(0.3, max(0.04, control.size + steps * 0.01))
        self.save_controls()
        self.update()

    def add(self, control):
        self.controls.append(control)
        self.select(len(self.controls) - 1)
        self.save_controls()
        self.setFocus()

    def add_joystick(self):
        self.add(keymap.Control("joystick", 0.18, 0.72))

    def add_aim(self):
        self.add(keymap.Control("aim", 0.68, 0.42, key="F1"))

    def add_fire(self):
        self.add(keymap.Control("tap", 0.86, 0.72, key="Mouse Left"))

    def add_scope(self):
        self.add(keymap.Control("tap", 0.86, 0.52, key="Mouse Right"))

    def add_skill(self):
        self.add(keymap.Control("skill", 0.8, 0.62, size=0.1))

    def add_look(self):
        self.add(keymap.Control("look", 0.62, 0.38, key="Alt"))

    def add_turbo(self):
        self.add(keymap.Control("turbo", 0.74, 0.8))

    def add_swipe(self):
        self.add(keymap.Control("swipe", 0.5, 0.7, x2=0.5, y2=0.45))

    def add_toggle(self):
        self.add(keymap.Control("toggle", 0.2, 0.45))

    def add_tilt(self):
        self.add(keymap.Control("tilt", 0.14, 0.5, keys=["", "A", "", "D"], size=0.08))

    def add_macro(self, name):
        self.add(keymap.Control("macro", 0.5, 0.5, macro=name))

    def clear_controls(self):
        self.controls.clear()
        self.select(None)
        self.save_controls()
        self.setFocus()
