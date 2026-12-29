from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QVBoxLayout, QWidget

from .. import paths
from .host import ScreenActions
from .pages import ScreenPage
from .widgets import Toast, style_title_bar


class PopoutWindow(QWidget, ScreenActions):
    popped = True

    def __init__(self, main, controller):
        super().__init__()
        self.main = main
        self.controller = controller
        self.setObjectName("Main")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setWindowIcon(QIcon(str(paths.ICON)))
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.screen = ScreenPage(self)
        layout.addWidget(self.screen)
        self.toaster = Toast(self)
        self.install_shortcuts()
        instance = controller.instance
        height = 880
        self.resize(round((height - 32) * instance.width / instance.height) + 32 + 56, height)
        self.setMinimumSize(360, 480)
        self.refresh()

    @property
    def prefs(self):
        return self.main.prefs

    def set_pref(self, key, value):
        self.main.set_pref(key, value)

    def active(self):
        return self.controller

    def toast(self, text, tone="text"):
        self.toaster.show_message(text, tone)

    def controls_changed(self):
        self.main.controls_changed()

    def dialog_parent(self):
        return self

    def show_screen(self):
        pass

    def open_palette(self):
        # The palette belongs to the main window and acts on its selected instance: bring both to this one
        self.main.bring_back()
        self.main.raise_()
        self.main.activateWindow()
        self.main.select(self.controller.instance.id)
        self.main.open_palette()

    # The side panel's buttons, and the crash page's: the main window does the work, so it comes forward to ask

    def save_snapshot(self, controller):
        self.main.bring_back()
        self.main.save_snapshot(controller)

    def load_snapshot(self, controller, name):
        self.main.bring_back()
        self.main.load_snapshot(controller, name)

    def delete_snapshot(self, controller, name):
        self.main.bring_back()
        self.main.delete_snapshot(controller, name)

    def collect_diagnostics(self, controller):
        self.main.collect_diagnostics(controller)

    def set_automation(self, controller, **changes):
        self.main.set_automation(controller, **changes)

    def set_time(self, controller, key, text):
        self.main.set_time(controller, key, text)
        self.refresh_tools()

    def show_page(self, name):
        pass

    def toggle_popout(self):
        self.close()

    def toggle_fullscreen(self):
        if self.isFullScreen():
            self.screen.tools.show()
            self.screen.set_edge_to_edge(False)
            self.showNormal()
            return
        self.screen.tools.hide()
        self.screen.set_edge_to_edge(True)
        self.showFullScreen()
        self.toast("按 F11 退出全屏")

    def refresh(self):
        self.setWindowTitle(f"{self.controller.instance.name} · Androidbox")
        self.screen.refresh(self.controller)

    def showEvent(self, event):
        style_title_bar(self)
        if self.screen.phone.controller is not self.controller:
            self.screen.phone.show_controller(self.controller)
        self.refresh()

    def changeEvent(self, event):
        super().changeEvent(event)
        # A game brought back while the main window stays minimised needs the normal checks again
        if event.type() == QEvent.Type.WindowStateChange and self.isVisible() and not self.isMinimized() \
                and self.main.isVisible():
            self.main.set_relaxed(False)

    def closeEvent(self, event):
        self.screen.phone.show_controller(None)
        self.screen.phone.retire()
        self.main.docked(self.controller)
