import random

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QWidget

from . import theme


# Up, up, down, down, left, right, left, right, B, A
KONAMI = [Qt.Key.Key_Up, Qt.Key.Key_Up, Qt.Key.Key_Down, Qt.Key.Key_Down, Qt.Key.Key_Left, Qt.Key.Key_Right,
          Qt.Key.Key_Left, Qt.Key.Key_Right, Qt.Key.Key_B, Qt.Key.Key_A]

LOGO_CLICKS = 7
LOGO_QUIPS = [
    "Androidbox：绿色机器人含量提升 100%。",
    "你发现了这个 Logo。它什么也不干，并为此深感自豪。",
    "冷知识：这是一台假装成窗口的手机，而这个窗口又在假装成手机。",
    "点了七下。你的鼠标没坏，你的执着我们记下了。",
    "本应用制作过程中，没有任何广告受到伤害。",
]

# Typed into the Ctrl+K search: phrase, then what it says. A few of them do something as well, below
SECRETS = {
    "xyzzy": "什么也没发生。",
    "sudo": "想得美。从某种谁都不在乎的意义上说，你已经是 root 了。",
    "42": "答案就是它。那么，问题是什么来着？",
    "hello there": "肯诺比将军。我们启动 Android 吧？",
    "matrix": "没有勺子，只有模拟器。",
    "beep": "啵。",
    "rickroll": "Never gonna give you up. Never gonna let your instance down.",
    "do a barrel roll": "抓稳了。",
    "konami": "+30 条命。秘籍在这里管用，在你的游戏里可不行。",
    "confetti": "恭喜你，虽然也没什么好恭喜的。",
}
CONFETTI = {"konami", "confetti"}


class Confetti(QWidget):
    """Paper falling over the window for a few seconds. It ignores the mouse, so nothing underneath is blocked."""

    def __init__(self, parent, count=110, seconds=3.6):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground)
        self.setGeometry(parent.rect())
        width = max(parent.width(), 1)
        self.pieces = [{
            "x": random.uniform(0, width), "y": random.uniform(-parent.height() * 0.6, 0),
            "vx": random.uniform(-1.2, 1.2), "vy": random.uniform(2.5, 6.0), "size": random.uniform(6, 12),
            "turn": random.uniform(0, 360), "spin": random.uniform(-9, 9),
            "color": QColor(random.choice(theme.CONFETTI[theme.CURRENT]))} for _ in range(count)]
        self.timer = QTimer(self, interval=16, timeout=self.step)
        self.timer.start()
        QTimer.singleShot(int(seconds * 1000), self.finish)
        self.show()
        self.raise_()

    def step(self):
        for piece in self.pieces:
            piece["x"] += piece["vx"]
            piece["y"] += piece["vy"]
            piece["vx"] += random.uniform(-0.05, 0.05)
            piece["turn"] += piece["spin"]
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        for piece in self.pieces:
            if piece["y"] > self.height() + 20:
                continue
            painter.save()
            painter.translate(QPointF(piece["x"], piece["y"]))
            painter.rotate(piece["turn"])
            painter.setBrush(piece["color"])
            size = piece["size"]
            painter.drawRoundedRect(QRectF(-size / 2, -size / 4, size, size / 2), 1.5, 1.5)
            painter.restore()

    def finish(self):
        self.timer.stop()
        self.deleteLater()


def rain(window):
    Confetti(window)


def secret_key(text):
    key = " ".join(text.lower().split())
    return key if key in SECRETS else None
