import posixpath

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QAbstractItemView, QComboBox, QFileDialog, QListWidget, QListWidgetItem, QSizePolicy

from .tasks import background
from .widgets import Modal, label, row

ROOT = "/sdcard"
PLACES = [("内部存储", ROOT), ("图片", f"{ROOT}/Pictures"), ("截图", f"{ROOT}/Pictures/Screenshots"),
          ("相机照片", f"{ROOT}/DCIM"), ("下载", f"{ROOT}/Download"), ("影片", f"{ROOT}/Movies"),
          ("文档", f"{ROOT}/Documents")]
UP = ".."


class FileBrowser(Modal):
    """Looks through Android's shared storage and copies what you pick to a folder on the PC"""

    def __init__(self, parent, controller, notify):
        super().__init__(parent, "从 Android 导出文件",
                         "浏览 Android 的存储 把文件或整个文件夹复制到电脑", width=580)
        self.controller = controller
        self.notify = notify
        self.path = ROOT
        places = QComboBox()
        for name, folder in PLACES:
            places.addItem(name, folder)
        places.activated.connect(lambda _: self.go(places.currentData()))
        self.where = label(ROOT, "Small")
        self.names = QListWidget()
        self.names.setFixedHeight(300)
        self.names.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.names.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.names.itemDoubleClicked.connect(self.enter)
        self.add(row(places, None))
        self.add(self.where)
        self.add(self.names)
        self.add(label("双击文件夹打开 按住 Ctrl 或 Shift 可多选文件 什么都不选时 保存 会复制当前所在的整个文件夹", "Small", wrap=True))
        self.cancel("关闭")
        self.action("保存到电脑…", self.save)
        self.go(ROOT)

    def go(self, folder):
        background(lambda: self.controller.emulator.listing(folder), lambda names: self.show_folder(folder, names))

    def show_folder(self, folder, names):
        if names is None:
            self.notify("无法打开这个文件夹", "bad")
            return
        self.path = folder
        self.where.setText(folder)
        self.names.clear()
        if folder.rstrip("/"):
            self.add_item("⬑  上一级", UP)
        for name in names:
            self.add_item(("▸  " if name.endswith("/") else "     ") + name.rstrip("/"), name)
        if not names:
            self.add_item("这个文件夹是空的", None)

    def add_item(self, text, name):
        item = QListWidgetItem(text)
        item.setData(256, name)
        self.names.addItem(item)

    def remote(self, name):
        return posixpath.join(self.path, name.rstrip("/"))

    def keyPressEvent(self, event):
        # Enter on a folder opens it, like a double-click. On a file, or with the list not focused, it saves
        item = self.names.currentItem() if self.names.hasFocus() else None
        name = item.data(256) if item else None
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and name and (name == UP or name.endswith("/")):
            self.enter(item)
            return
        super().keyPressEvent(event)

    def enter(self, item):
        name = item.data(256)
        if name == UP:
            self.go(posixpath.dirname(self.path.rstrip("/")) or "/")
        elif name and name.endswith("/"):
            self.go(self.remote(name))

    def save(self):
        chosen = [self.remote(item.data(256)) for item in self.names.selectedItems()
                  if item.data(256) not in (UP, None)]
        sources = chosen or [self.path]
        owner = self.parentWidget().window()
        destination = QFileDialog.getExistingDirectory(self, "保存到", owner.folder_for("pulls"))
        if not destination:
            return False
        owner.remember_folder("pulls", destination)
        emulator = self.controller.emulator

        def work():
            return [emulator.pull(source, destination) for source in sources]

        def finished(results):
            failed = [reason for ok, reason in results if not ok]
            if failed:
                self.notify(f"没能全部复制 {failed[0]}", "bad")
            else:
                self.notify(f"已把 {len(sources)} 项保存到 {destination}", "good")

        self.notify(f"正在复制到 {destination}…", "text")
        background(work, finished)
        return False
