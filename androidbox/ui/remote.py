"""Remote play inside the app: connects androidbox/remote.py (the web server) to the running instances, and holds the
setting, its status line and the dialog with the link"""
import threading
import time

from PySide6.QtCore import QBuffer, QIODevice, QObject, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QGuiApplication, QImage, QPainter
from PySide6.QtWidgets import QSpinBox, QWidget

from .. import qr, remote, settings
from .controller import plural
from .tasks import on_main_thread
from .widgets import Modal, Toggle, button, label, row

# The most a browser is sent on its longest side, and how many pictures a second. A phone screen shown on a phone
# gains nothing from more
LONG_SIDE = 1280
FRAME_INTERVAL = 1 / 30
JPEG_QUALITY = 70
WARNING = "同一网络里拿到这个链接的任何人都能控制你的实例 用完请关掉"
# Touches from a browser use their own numbers, apart from the window's (0 and 9) and the keymap's (10 and up)
TOUCH_BASE = 3


def encode(data, width, height, depth):
    """One screen picture as a JPEG, scaled down if it is bigger than a browser needs. Runs on whichever thread the
    frame arrived on, never the window's"""
    image = QImage(data, width, height, width * depth,
                   QImage.Format.Format_RGB888 if depth == 3 else QImage.Format.Format_RGBX8888)
    if max(width, height) > LONG_SIDE:
        image = image.scaled(QSize(LONG_SIDE, LONG_SIDE), Qt.AspectRatioMode.KeepAspectRatio,
                             Qt.TransformationMode.SmoothTransformation)
    buffer = QBuffer()
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    image.save(buffer, "JPEG", JPEG_QUALITY)
    return bytes(buffer.data())


class Feed:
    """One instance's screen for browsers. It only listens to the instance while someone is watching, and it
    listens on a stream of its own, so the window's picture is never stopped or slowed by it"""

    def __init__(self, controller):
        self.controller = controller
        self.frames = remote.Frames()
        self.viewers = 0
        self.bridge = None
        self.stop = None
        # When the next picture is due, and one that arrived before then, sent when it is
        self.due = 0.0
        self.waiting = None
        self.timer = None
        self.sending = threading.Lock()
        self.held = set()

    def subscribe(self):
        bridge = self.controller.bridge
        if bridge is None:
            return
        instance = self.controller.instance
        shrink = min(1.0, LONG_SIDE / max(instance.width, instance.height))
        self.bridge = bridge
        self.stop = bridge.watch_extra(max(1, int(instance.width * shrink)), max(1, int(instance.height * shrink)),
                                       self.receive)

    def release(self):
        stop, self.stop, self.bridge = self.stop, None, None
        if stop:
            stop()
        with self.sending:
            self.waiting = None

    def receive(self, data, width, height, rotation, depth):
        with self.sending:
            self.waiting = (data, width, height, rotation, depth)
            early = self.due - time.monotonic()
            # A little early counts as on time: from a 60 frame screen every other one is a hair under 1/30 s on
            if early <= FRAME_INTERVAL / 4:
                self.publish()
            elif not self.timer:
                # Nothing may follow it once the screen is still, so it can't just be dropped
                self.timer = threading.Timer(early, self.catch_up)
                self.timer.daemon = True
                self.timer.start()

    def catch_up(self):
        with self.sending:
            self.timer = None
            if self.waiting:
                self.publish()

    def publish(self):
        data, width, height, rotation, depth = self.waiting
        self.waiting = None
        self.due = max(self.due + FRAME_INTERVAL, time.monotonic())
        self.frames.publish(encode(data, width, height, depth), rotation)


class Backend:
    """What the web server serves: the instances that are on, their screens, and where input goes"""

    def __init__(self, window):
        self.window = window
        self.feeds = {}
        self.lock = threading.Lock()
        self.timer = None

    def controller(self, instance_id):
        controller = self.window.controllers.get(instance_id)
        return controller if controller is not None and controller.on else None

    def instances(self):
        # Copied first: the window adds and removes instances on its own thread while this runs on another
        for _ in range(3):
            try:
                found = list(self.window.controllers.values())
                break
            except RuntimeError:
                found = []
        return [{"id": c.instance.id, "name": c.instance.name} for c in found if c.on]

    def watch(self, instance_id):
        controller = self.controller(instance_id)
        if controller is None:
            return None
        with self.lock:
            feed = self.feeds.get(instance_id)
            if feed is None:
                feed = self.feeds[instance_id] = Feed(controller)
                feed.subscribe()
            feed.viewers += 1
        on_main_thread(self.keep_watch)
        return feed.frames

    def unwatch(self, instance_id, frames):
        with self.lock:
            feed = self.feeds.get(instance_id)
            if feed is None or feed.frames is not frames:
                return
            feed.viewers -= 1
            if feed.viewers > 0:
                return
            del self.feeds[instance_id]
        feed.release()
        feed.frames.close()
        self.lift(feed)

    def lift(self, feed):
        # A browser that went away mid-touch must not leave a finger held on the screen
        bridge = feed.controller.bridge
        if bridge is not None and feed.held:
            bridge.touch(*[(TOUCH_BASE + slot, 0, 0, False) for slot in sorted(feed.held)])
        feed.held.clear()

    def keep_watch(self):
        # Runs on the window's thread. While anything is watched it looks, once a second, for an instance that
        # restarted (its stream has to be asked for again) or stopped (its viewers are let go)
        if self.timer is None:
            self.timer = QTimer(self.window, interval=1000, timeout=self.check)
        if not self.timer.isActive():
            self.timer.start()

    def check(self):
        with self.lock:
            feeds = list(self.feeds.items())
        if not feeds:
            self.timer.stop()
        for instance_id, feed in feeds:
            controller = self.controller(instance_id)
            if controller is None:
                feed.release()
                feed.frames.close()
            elif controller.bridge is not feed.bridge:
                feed.release()
                feed.subscribe()

    def send(self, instance_id, events):
        controller = self.controller(instance_id)
        if controller is None:
            return False
        with self.lock:
            feed = self.feeds.get(instance_id)
        for event in events:
            self.inject(controller, feed, event)
        return True

    def inject(self, controller, feed, event):
        bridge, kind = controller.bridge, event["t"]
        if bridge is None:
            return
        if kind == "key":
            bridge.key(remote.KEYS[event["name"]])
        elif kind == "text":
            bridge.text(event["text"])
        else:
            self.touch(bridge, controller.instance, feed, event)

    def touch(self, bridge, instance, feed, event):
        slot, down = event["id"], event["t"] != "上"
        held = feed.held if feed else set()
        if event["t"] == "move" and slot not in held:
            return
        rotation = feed.frames.rotation if feed else 0
        x, y = remote.device_point(event["x"], event["y"], rotation, instance.width, instance.height)
        held.add(slot) if down else held.discard(slot)
        bridge.touch((TOUCH_BASE + slot, x, y, down))

    def arrived(self, address):
        on_main_thread(lambda: self.window.remote.arrived(address))

    def close(self):
        with self.lock:
            feeds, self.feeds = list(self.feeds.values()), {}
        for feed in feeds:
            feed.release()
            feed.frames.close()
        if self.timer is not None:
            self.timer.stop()


class RemotePlay(QObject):
    """The remote play setting for the window: starts and stops the server with it, and keeps the key"""
    changed = Signal()

    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.backend = Backend(window)
        self.server = None
        self.problem = ""
        self.announced = 0.0
        self.timer = QTimer(self, interval=2000, timeout=self.changed.emit)
        if window.prefs["remote_play"]:
            # After the window is up, so an address that can't be had can be told to the person looking at it
            QTimer.singleShot(0, self.apply)

    @property
    def running(self):
        return self.server is not None and self.server.running

    def apply(self):
        """Makes the server match the setting. A port that is taken turns the setting back off and says so"""
        prefs = self.window.prefs
        self.stop()
        self.problem = ""
        if prefs["remote_play"]:
            self.start()
        self.changed.emit()

    def start(self):
        prefs = self.window.prefs
        if not prefs["remote_key"]:
            self.save("remote_key", remote.new_key())
        server = remote.Remote(self.backend, prefs["remote_key"], prefs["remote_port"])
        try:
            server.start()
        except OSError:
            self.save("remote_play", False)
            self.problem = f"端口 {prefs['remote_port']} 已被占用 或者 Androidbox 没有权限使用它 请在链接窗口里换一个端口 再重新打开 远程游玩"
            self.tell("远程游玩没有启动", self.problem)
            return
        self.server = server
        self.timer.start()

    def stop(self):
        self.timer.stop()
        self.backend.close()
        if self.server is not None:
            self.server.stop()
            self.server = None

    def save(self, key, value):
        self.window.prefs[key] = value
        settings.save(self.window.prefs, key)

    def tell(self, title, text):
        window = self.window
        if window.isVisible():
            modal = Modal(window.dialog_parent(), title, text)
            modal.action("OK")
            modal.open()
        else:
            window.toast(title)

    def new_link(self):
        """A new key. Anyone holding the old link, and any stream open with it, is cut off"""
        self.save("remote_key", remote.new_key())
        if self.server is not None:
            self.server.set_key(self.window.prefs["remote_key"])
        self.changed.emit()

    def set_port(self, port):
        if port == self.window.prefs["remote_port"]:
            return
        self.save("remote_port", port)
        if self.running:
            self.apply()

    def arrived(self, address):
        self.window.toast(f"远程游玩 {address} 已连接")
        self.changed.emit()

    def link(self):
        prefs = self.window.prefs
        port = self.server.port if self.running else prefs["remote_port"]
        return remote.link(remote.local_address(), port, prefs["remote_key"])

    def status(self):
        if self.problem:
            return self.problem
        if not self.running:
            return "已关闭"
        count = len(self.server.connected())
        return f"正在观看 {plural(count, '个浏览器')}" if count else "已开启 没有人在看"


class QrCode(QWidget):
    """A QR code drawn as squares: dark on white, with the quiet border scanners need"""

    def __init__(self, text, size=200):
        super().__init__()
        self.rows = qr.encode(text)
        self.setFixedSize(size, size)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor("white"))
        modules, border = len(self.rows), 4
        step = self.width() / (modules + 2 * border)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("black"))
        for y, line in enumerate(self.rows):
            for x, dark in enumerate(line):
                if dark:
                    painter.drawRect(QRectF((x + border) * step, (y + border) * step, step, step))


class LinkDialog(Modal):
    def __init__(self, parent, play):
        super().__init__(parent, "远程游玩", WARNING, width=460)
        self.play = play
        self.add(label("在同一网络里的手机或电脑上打开这个链接 它会显示正在运行的实例 可以点击 拖动 按键和打字 暂时没有声音", "Small", wrap=True))
        address = play.link()
        self.address = label(address, "Subheading", wrap=True)
        self.address.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.add(self.address)
        try:
            self.code = QrCode(address)
            self.add(row(None, self.code, None))
        except qr.TooLong:
            self.code = None
        self.add(row(button("复制链接", self.copy), button("新链接", self.renew, kind="secondary"), None))
        self.port = QSpinBox()
        self.port.setRange(1024, 65535)
        self.port.setValue(play.window.prefs["remote_port"])
        self.port.editingFinished.connect(lambda: play.set_port(self.port.value()))
        self.add(row(label("端口", "Small"), self.port, None))
        self.action("完成")

    def copy(self):
        QGuiApplication.clipboard().setText(self.address.text())
        self.play.window.toast("链接已复制", "good")

    def renew(self):
        # The old link stops working at once, so say that this is what happened
        self.play.new_link()
        self.play.window.toast("已生成新链接 旧链接不再有效")
        self.close_modal()
        show_link(self.play.window)


def show_link(window):
    if not window.remote.running:
        window.toast("请先打开 远程游玩")
        return
    LinkDialog(window.dialog_parent(), window.remote).open()


def controls(window):
    """The setting's controls for the Everywhere card: what is happening, the link, and the switch"""
    play = window.remote
    status = label(play.status(), "Small", wrap=True)
    status.setMaximumWidth(220)
    link = button("链接…", lambda: show_link(window), kind="secondary")
    toggle = Toggle(window.prefs["remote_play"])

    def switched(on):
        # Not when the switch was only moved to match a setting that changed by itself
        if on != window.prefs["remote_play"]:
            window.set_pref("remote_play", on)

    toggle.toggled.connect(switched)

    def refresh():
        try:
            status.setText(play.status())
        except RuntimeError:
            # The page this was made for is gone
            return
        link.setEnabled(play.running)
        # A start that failed turned the setting off by itself
        toggle.setChecked(window.prefs["remote_play"])

    play.changed.connect(refresh)
    # The page is rebuilt often: without this every old one stays listening until remote play next changes
    status.destroyed.connect(lambda: play.changed.disconnect(refresh))
    refresh()
    return row(status, link, toggle, spacing=12)
