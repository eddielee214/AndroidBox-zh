import json
import random
import re
import os
import shutil
import threading
import time
from pathlib import Path

from PySide6.QtCore import QByteArray, QEvent, QPoint, QRect, QStandardPaths, Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices, QIcon
from PySide6.QtWidgets import (QApplication, QComboBox, QFileDialog, QFrame, QHBoxLayout, QLineEdit, QMainWindow,
                               QMenu, QPlainTextEdit, QScrollArea, QStackedWidget, QSystemTrayIcon, QVBoxLayout,
                               QWidget)

from .. import (VERSION, browser, claude, diagnostics, emulator, gamelist, installer, instances, keymap, macros,
                mirror, native, paths, profiles, relocate, settings, system, updates)
from ..hotkeys import DECLINED, UNSUPPORTED, Hotkeys
from . import tasks
from .controller import Controller, plural
from .host import ScreenActions
from .pages import (ControlsPage, GameListPage, InstancesPage, LibraryPage, MacrosPage, NoAccelerationPage, ProfilePage, Progress,
                    ScreenPage, SettingsPage, SetupPage, app_name, show_text)
from . import fun
from .palette import Palette
from .phone import PhoneView
from .popout import PopoutWindow
from .remote import RemotePlay, show_link
from . import theme
from .theme import COLORS, ICONS, Fonts, stylesheet
from .widgets import (STATE_WORDS, STATUS_COLORS, InstanceButton, Modal, NavButton, ProfileButton, TabButton, Toast,
                      Offer, ToolButton, button, column, confirm, divider, glyph_css, label, retheme, row, style_title_bar)

PAGES = {
    "screen": ("screen", "画面"),
    "controls": ("game", "游戏键位"),
    "macros": ("macro", "宏"),
    "library": ("library", "应用"),
    "settings": ("settings", "设置"),
    "instances": ("apps", "全部实例"),
    "profile": ("person", "档案"),
    "gamelist": ("game", "游戏列表"),
}

GLOBAL_PAGES = ("instances", "profile", "gamelist")
# The header detail (a package name, say) is cut down to fit, but never below this or past the longer one
HEADER_DETAIL_WIDTHS = (120, 240)

UPDATE_CHECK_HOURS = 6


def update_permission():
    if native.WINDOWS:
        return "Windows 可能会先请求权限"
    install = system.linux_install()
    # Installed under /usr, the update runs as root through pkexec
    return "因为它是为所有用户安装的 会先要求输入你的密码" \
        if install and install[0] == "system" else ""


STATES = {"on": "运行中", "booting": "正在启动…", "stopping": "正在关机…", "crashed": "意外停止"}
BACKUP_FILTER = "Androidbox 备份 (*.androidbox)"
LAYOUT_FILTER = "游戏键位 (*.json)"
PROFILE_FILTER = f"Androidbox 档案 (*{profiles.EXTENSION})"


class MainWindow(QMainWindow, ScreenActions):
    def __init__(self, background=False, request=None):
        super().__init__()
        self.setWindowTitle("Androidbox")
        self.setWindowIcon(QIcon(str(paths.ICON)))
        self.resize(1280, 840)
        self.setMinimumSize(980, 660)
        profiles.start()
        self.prefs = settings.load()
        if self.prefs["window_geometry"]:
            # Qt moves a window saved on a monitor that is gone back onto one that is there
            self.restoreGeometry(QByteArray.fromBase64(self.prefs["window_geometry"].encode()))
        installer.set_mirrors(self.prefs["mirrors"])
        if self.prefs["claude_access"]:
            claude.enable()
        self.instances = instances.load()
        self.controllers = {}
        self.remote = RemotePlay(self)
        self.instance_buttons = {}
        self.popouts = {}
        self.deleting = set()
        self.current = None
        self.page = "instances"
        self.closing = False
        self.was_maximized = False
        self.background = background
        self.startup_request = request if request and (request["instance"] or request["launch"]) else None
        self.boss_hidden = False
        self.hidden_popouts = []
        self.told_about_tray = False
        self.logo_taps = []
        self.konami = 0
        self.pending_update = None
        self.offered_update = None
        self.update_timer = QTimer(self, interval=UPDATE_CHECK_HOURS * 3600 * 1000, timeout=self.check_for_updates)
        self.hotkeys = Hotkeys(QApplication.instance())
        self.hotkeys.refused.connect(self.hotkeys_answered)
        self.announce_hotkeys = False
        self.konami_listening = False
        self.listen_for_konami(True)
        tasks.relay.on_error = self.report

        central = QWidget()
        self.setCentralWidget(central)
        root = QHBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        root.addWidget(self.build_sidebar())
        main = QWidget()
        main.setObjectName("Main")
        main.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        main_layout = QVBoxLayout(main)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(0)
        main_layout.addWidget(self.build_header())
        self.stack = QStackedWidget()
        main_layout.addWidget(self.stack, 1)
        root.addWidget(main, 1)
        self.toaster = Toast(central)
        self.offer = Offer(central)
        # The game in front of each instance and since when, while drafting game list entries is on
        self.sessions = {}
        self.fault = None
        self.fault_parts = (central, main)
        self.stack.currentChanged.connect(lambda _: self.fault and self.fault.update())
        self.sync_fault()

        self.screen = ScreenPage(self)
        self.pages = {
            "screen": self.screen,
            "controls": ControlsPage(self),
            "macros": MacrosPage(self),
            "library": LibraryPage(self),
            "settings": SettingsPage(self),
            "instances": InstancesPage(self),
            "profile": ProfilePage(self),
            "gamelist": GameListPage(self),
        }
        self.setup = SetupPage(self)
        self.no_acceleration = NoAccelerationPage(self)
        for page in (*self.pages.values(), self.setup, self.no_acceleration):
            self.stack.addWidget(page)
        self.install_shortcuts()
        self.profile_timer = QTimer(self, interval=3000, timeout=self.watch_profile)
        self.profile_timer.start()
        self.scheduled = {}
        self.schedule_timer = QTimer(self, interval=20_000, timeout=self.run_schedule)
        self.schedule_timer.start()
        self.live_timer = QTimer(self, interval=3000, timeout=self.update_live)
        self.live_timer.start()
        self.tray = None
        self.setup_tray()
        self.update_hotkeys()
        self.apply_always_on_top()
        self.run(relocate.clean_up_old_location, failed=lambda _: None)

        if installer.is_installed():
            self.open_instances()
        else:
            self.show_onboarding(self.setup)
            self.setup.begin()

    def sync_fault(self):
        """The Glitch theme's scanline overlay exists only while that theme is on."""
        if theme.glitched() and self.fault is None:
            self.add_fault(*self.fault_parts)
        elif not theme.glitched() and self.fault is not None:
            self.fault.hide()
            self.fault.deleteLater()
            self.fault = None

    def add_fault(self, central, main):
        from .glitch import Fault

        def inside(widget):
            return QRect(widget.mapTo(central, QPoint(0, 0)), widget.size())

        def regions():
            # Scanlines go on the chrome and the pages, never over the Android screen itself
            areas = [inside(self.sidebar), inside(self.header)]
            if self.stack.currentWidget() is not self.screen:
                areas.append(inside(self.stack))
            return areas

        self.fault = Fault(central, regions)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "header_stats"):
            self.fit_header()

    def showEvent(self, event):
        style_title_bar(self)

    def build_sidebar(self):
        self.sidebar = QWidget()
        self.sidebar.setObjectName("Sidebar")
        self.sidebar.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.sidebar.setFixedWidth(264)
        layout = QVBoxLayout(self.sidebar)
        layout.setContentsMargins(14, 0, 14, 14)
        layout.setSpacing(6)

        logo = label()
        logo.setPixmap(QIcon(str(paths.ICON)).pixmap(26, 26))
        brand = row(logo, label("Androidbox", "Brand"), None, spacing=10, margins=(4, 0, 0, 0))
        brand.setFixedHeight(68)
        brand.mousePressEvent = lambda event: self.logo_clicked()
        layout.addWidget(brand)

        add = ToolButton(ICONS["add"], "新建实例", self.new_instance)
        add.setFixedSize(28, 28)
        layout.addWidget(row(label("实例", "Section"), None, add, margins=(4, 4, 0, 2)))
        self.instance_list = QVBoxLayout()
        self.instance_list.setContentsMargins(0, 0, 0, 0)
        self.instance_list.setSpacing(6)
        list_holder = QWidget()
        list_holder.setLayout(self.instance_list)
        self.instance_scroll = QScrollArea()
        self.instance_scroll.setWidget(list_holder)
        self.instance_scroll.setWidgetResizable(True)
        self.instance_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        layout.addWidget(self.instance_scroll)
        self.overview = NavButton(ICONS["apps"], "全部实例")
        self.overview.clicked.connect(lambda: self.select(None))
        layout.addWidget(self.overview)
        self.game_list_nav = NavButton(ICONS["game"], "游戏列表")
        self.game_list_nav.clicked.connect(lambda: self.show_page("gamelist"))
        self.game_list_nav.setVisible(self.prefs["game_list"])
        layout.addWidget(self.game_list_nav)
        layout.addStretch(1)

        layout.addWidget(button("搜索全部  ·  Ctrl+K", self.open_palette, kind="secondary"))
        self.status = label("", "Small")
        self.status.setContentsMargins(4, 6, 0, 4)
        self.power = button("启动 Android", self.toggle_power)
        self.power_area = column(self.status, self.power, spacing=0)
        layout.addWidget(self.power_area)
        work = button("作者的其他作品", lambda: QDesktopServices.openUrl(QUrl("https://wolklaw.dev")), kind="quiet")
        work.setToolTip("打开 wolklaw.dev")
        thank = button("感谢作者", lambda: QDesktopServices.openUrl(QUrl("https://paypal.me/Wolklaw")),
                       kind="quiet")
        thank.setToolTip("打开 PayPal")
        layout.addWidget(row(None, work, thank, None, margins=(0, 4, 0, 0)))
        return self.sidebar

    def build_header(self):
        self.header = QFrame()
        self.header.setObjectName("Header")
        self.header_text = ("", "")
        # The header's width, not the window's, decides what fits in it
        self.header.installEventFilter(self)
        self.header.setFixedHeight(68)
        layout = QHBoxLayout(self.header)
        layout.setContentsMargins(28, 0, 24, 0)
        layout.setSpacing(24)
        self.header_title = label("", "HeaderTitle")
        self.header_detail = label("", "Small")
        layout.addWidget(column(self.header_title, self.header_detail, spacing=0))
        # The pages of an instance are tabs up here, so the sidebar is only about which instance
        self.tabs = QWidget()
        tabs_layout = QHBoxLayout(self.tabs)
        tabs_layout.setContentsMargins(0, 0, 0, 0)
        tabs_layout.setSpacing(6)
        self.nav_buttons = {}
        for name in ("screen", "controls", "macros", "library", "settings"):
            tab = TabButton(PAGES[name][1])
            tab.clicked.connect(lambda _=False, page=name: self.show_page(page))
            self.nav_buttons[name] = tab
            tabs_layout.addWidget(tab)
        self.page_section = self.tabs
        layout.addWidget(self.tabs)
        layout.addStretch(1)
        self.header_stats = label("", "Chip")
        self.header_stats.hide()
        layout.addWidget(self.header_stats, 0, Qt.AlignmentFlag.AlignVCenter)
        self.profile_chip = ProfileButton()
        self.profile_chip.setToolTip("你的档案 游戏键位 宏 预设和偏好设置")
        self.profile_chip.clicked.connect(self.open_profile_menu)
        self.show_profile_name()
        layout.addWidget(self.profile_chip)
        return self.header

    def run(self, work, then=None, failed=None):
        tasks.background(work, then, failed)

    def later(self, callback):
        tasks.on_main_thread(callback)

    def toast(self, text, tone="text"):
        self.toaster.show_message(text, tone)

    def dialog_parent(self):
        return self.centralWidget()

    def report(self, details):
        paths.DATA.mkdir(parents=True, exist_ok=True)
        paths.CRASH_LOG.write_text(details)
        modal = Modal(self.dialog_parent(), "出错了", details.strip().splitlines()[-1])
        modal.action("OK")
        modal.open()

    def active(self):
        return self.controllers.get(self.current)

    def show_onboarding(self, page):
        self.sidebar.hide()
        self.header.hide()
        self.stack.setCurrentWidget(page)

    def open_instances(self):
        self.sidebar.show()
        self.header.show()
        if not self.instances:
            cores, ram = system.suggested_hardware()
            instances.create(self.instances, "Main", cores=cores, ram=ram)
        for instance in self.instances:
            self.add_controller(instance)
        selected = self.prefs["selected"]
        self.select(selected if selected in self.controllers else self.instances[0].id)
        self.check_acceleration()
        self.check_for_updates()
        self.update_timer.start()
        if self.prefs["seen_version"] and self.prefs["seen_version"] != VERSION and not paths.MIGRATED:
            self.toast(f"Androidbox 已更新到 {VERSION} 更新内容见 GitHub 的 Releases 页面", "good")
        if self.prefs["seen_version"] != VERSION:
            self.set_pref("seen_version", VERSION)
        if paths.MIGRATED:
            self.toast("欢迎回到 Androidbox 你的实例和设置已从 DroidCore 迁移过来", "good")
        if profiles.sync_missing():
            self.toast("同步文件夹不可用 暂时使用这台电脑上的档案副本", "bad")
        for controller in self.controllers.values():
            if controller.instance.autostart:
                controller.start()
        if self.startup_request:
            request, self.startup_request = self.startup_request, None
            self.handle_request(request)

    def setup_finished(self):
        self.open_instances()
        if self.active():
            self.active().start()

    def check_acceleration(self):
        def checked(result):
            ok, reason = result
            if not ok:
                self.show_onboarding(self.no_acceleration)
            elif self.stack.currentWidget() is self.no_acceleration:
                self.sidebar.show()
                self.header.show()
                self.select(self.current)

        self.run(emulator.hardware_acceleration, checked)

    def add_controller(self, instance):
        controller = Controller(instance, self.instances)
        self.controllers[instance.id] = controller
        controller.changed.connect(lambda: self.controller_changed(controller))
        controller.app_changed.connect(lambda: self.app_changed(controller))
        controller.macros_changed.connect(lambda: self.macros_changed(controller))
        controller.image_missing.connect(lambda: self.get_image(controller))
        controller.notify.connect(self.toast)
        controller.android_notification.connect(lambda found: self.show_android_notification(controller, found))
        item = InstanceButton(instance)
        item.clicked.connect(lambda: self.select(instance.id))
        item.power_clicked.connect(lambda: self.toggle_controller(controller))
        item.menu_requested.connect(lambda where: self.instance_menu(controller, where))
        self.instance_buttons[instance.id] = item
        self.instance_list.addWidget(item)
        self.fit_instance_list()
        return controller

    def instance_menu(self, controller, where):
        """Right-click on an instance in the sidebar: the things people do to one without opening it first"""
        instance = controller.instance
        busy = controller.state in ("booting", "stopping")
        off = controller.state in ("off", "crashed")
        menu = QMenu(self)

        def opened(page):
            self.select(instance.id)
            self.show_page(page)

        menu.addAction("启动" if off else "停止", lambda: self.toggle_controller(controller)).setEnabled(not busy)
        menu.addAction("在独立窗口中打开", lambda: self.pop_out(controller))
        menu.addAction("设置", lambda: opened("settings"))
        if not instance.real:
            menu.addAction("克隆", lambda: self.clone_instance(controller)).setEnabled(off)
            menu.addAction("备份…", lambda: self.back_up(controller)).setEnabled(off)
        menu.addSeparator()
        menu.addAction("移除" if instance.real else "删除…", lambda: self.delete_instance(controller))
        menu.exec(where)

    def remove_controller(self, controller):
        controller.timer.stop()
        controller.detach()
        del self.controllers[controller.instance.id]
        self.instance_buttons.pop(controller.instance.id).deleteLater()
        self.fit_instance_list()

    def fit_instance_list(self):
        rows = min(len(self.instance_buttons), 5)
        self.instance_scroll.setFixedHeight(rows * 72 + max(rows - 1, 0) * 6)

    def select(self, instance_id):
        if instance_id not in self.controllers:
            instance_id = None
        if instance_id != self.current:
            target = self.controllers.get(instance_id)
            self.screen.phone.show_controller(None if instance_id in self.popouts else target)
        self.current = instance_id
        self.prefs["selected"] = instance_id
        settings.save(self.prefs, "selected")
        self.overview.setChecked(instance_id is None)
        for key, item in self.instance_buttons.items():
            item.setChecked(key == instance_id)
        self.page_section.setVisible(instance_id is not None)
        self.power_area.setVisible(instance_id is not None)
        self.update_power()
        self.show_page("screen" if instance_id else "instances")
        self.update_mirrors()

    def update_power(self):
        controller = self.active()
        if not controller:
            return
        state = controller.state
        color = STATUS_COLORS.get(state, COLORS["dim"])
        self.status.setText(f"<span style='color:{color}'>●</span>&nbsp; {STATES.get(state, '已关闭')} · {controller.instance.android}")
        off = state in ("off", "crashed")
        self.power.setText("启动 Android" if off else "停止 Android")
        # One green button per view: the Screen page already has its own Start Android in the middle
        self.power.setProperty("kind", None if off and self.page != "screen" else "secondary")
        self.power.setEnabled(state != "stopping")
        self.power.style().unpolish(self.power)
        self.power.style().polish(self.power)

    def show_page(self, name):
        controller = self.active()
        if not controller and name not in GLOBAL_PAGES:
            name = "instances"
        if self.screen.phone.editing and name != "screen":
            self.screen.phone.finish_editing()
        self.page = name
        self.listen_for_konami(name == "instances")
        page = self.pages[name]
        if name == "library":
            page.visit(controller)
        elif name in GLOBAL_PAGES:
            page.refresh()
        elif name == "screen":
            page.refresh(controller, controller.instance.id in self.popouts)
        else:
            page.refresh(controller)
        self.stack.setCurrentWidget(page)
        for key, nav in self.nav_buttons.items():
            nav.setChecked(key == name)
        self.overview.setChecked(self.current is None and name == "instances")
        self.game_list_nav.setChecked(name == "gamelist")
        # An instance's tabs belong to the instance's own pages, not to All instances or Profile
        self.page_section.setVisible(controller is not None and name not in GLOBAL_PAGES)
        self.update_power()
        self.update_header()

    def show_screen(self):
        if self.page != "screen":
            self.show_page("screen")

    def update_header(self):
        controller = self.active()
        if self.page in GLOBAL_PAGES or not controller:
            title = PAGES[self.page][1]
            running = sum(1 for c in self.controllers.values() if c.state == "on")
            detail = f"{len(self.controllers)} 个中 {running} 个在运行" if self.page == "instances" else ""
        else:
            title = controller.instance.name
            detail = controller.package if self.page == "screen" and controller.on and controller.package else \
                f"{controller.instance.android}  ·  {STATE_WORDS.get(controller.state, '已关闭')}"
        self.header_text = (title, detail)
        self.header_title.setToolTip(title)
        self.header_detail.setToolTip(detail)
        self.update_stats()

    def update_stats(self):
        controller = self.active()
        usage = controller.usage if controller and controller.on else None
        if usage:
            self.header_stats.setText(f"{usage[0]:.0f}% CPU  ·  {usage[1]:.1f} GB")
        self.header_stats.setProperty("wanted", bool(usage))
        self.fit_header()

    def fit_header(self):
        """Gives the title, the detail and the CPU chip only the room the tabs and the profile leave them. A long
        package name, a long instance name or a wider font (Linux has no Segoe UI) must never squeeze the tabs."""
        layout = self.header.layout()
        gap = layout.spacing()
        margins = layout.contentsMargins()
        room = self.header.width() - margins.left() - margins.right() - gap
        shortest, longest = HEADER_DETAIL_WIDTHS
        if not self.tabs.isHidden():
            tabs = self.nav_buttons.values()
            spare = room - self.profile_chip.full_width() - shortest
            for tab in tabs:
                tab.set_tight(False)
            needed = self.tabs.sizeHint().width() + gap
            for tab in tabs:
                tab.set_tight(spare < needed)
            self.tabs.layout().invalidate()
            room -= self.tabs.sizeHint().width() + gap
        # In a narrow window the profile shows just its badge; its name is in the menu it opens
        self.profile_chip.set_compact(room - self.profile_chip.full_width() < shortest)
        room -= self.profile_chip.width()
        title, detail = self.header_text
        detail_width = self.header_detail.fontMetrics().horizontalAdvance(detail)
        title_width = self.header_title.fontMetrics().horizontalAdvance(title)
        wanted = max(title_width, min(detail_width, longest))
        chip = self.header_stats.sizeHint().width() + gap
        # The sidebar card already shows the CPU and memory, so the header chip is the first thing to go
        stats = bool(self.header_stats.property("wanted")) and room - chip >= wanted
        self.header_stats.setVisible(stats)
        if stats:
            room -= chip
        room = max(room, shortest)
        self.header_title.setText(self.header_title.fontMetrics().elidedText(title, Qt.TextElideMode.ElideRight, room))
        self.header_detail.setText(self.header_detail.fontMetrics().elidedText(
            detail, Qt.TextElideMode.ElideMiddle, min(room, longest)))

    def controller_changed(self, controller):
        if controller.state != "on":
            self.track_play(controller)
        item = self.instance_buttons.get(controller.instance.id)
        if item:
            item.set_state(controller.state)
        popout = self.popouts.get(controller.instance.id)
        if popout:
            popout.refresh()
        if self.page == "instances":
            self.pages["instances"].catch_up()
            self.update_header()
        if controller is self.active():
            self.update_power()
            self.update_header()
            if self.page == "library":
                self.pages["library"].catch_up(controller)
            elif self.page in ("screen", "settings", "macros", "controls"):
                self.show_page(self.page)
        self.update_live()
        self.update_mirrors()

    def app_changed(self, controller):
        self.track_play(controller)
        self.offer_game_setup(controller)
        if controller is self.active():
            self.update_header()
            if self.page == "controls":
                self.pages["controls"].refresh(controller)
            elif self.page == "screen":
                # The side panel's "Keep <game> running" names the game in front, so it follows the game
                self.refresh_tools()
        popout = self.popouts.get(controller.instance.id)
        if popout:
            popout.refresh_tools()

    def macros_changed(self, controller):
        active = self.active()
        if controller is active:
            if self.page == "macros":
                self.pages["macros"].refresh(controller)
            self.refresh_tools()
        elif active and self.page == "macros" and active.instance.group and controller in self.in_group(
                active.instance.group):
            # The page shows whether a macro is still playing anywhere in the group
            self.pages["macros"].refresh(active)
        popout = self.popouts.get(controller.instance.id)
        if popout:
            popout.refresh_tools()

    def controls_changed(self):
        if self.page == "controls" and self.active():
            self.pages["controls"].refresh(self.active())
        self.screen.phone.update()
        for popout in self.popouts.values():
            popout.screen.phone.update()

    def set_pref(self, key, value):
        self.prefs[key] = value
        settings.save(self.prefs, key)
        if key == "mirrors":
            installer.set_mirrors(value)
        if key == "claude_access":
            claude.enable() if value else claude.disable()
        if key == "game_list":
            self.game_list_nav.setVisible(value)
        if key in ("game_list", "game_list_drafts"):
            for controller in self.controllers.values():
                self.track_play(controller)
        if key == "sync_input":
            self.update_mirrors()
        if key == "close_to_tray":
            self.update_tray()
        if key in ("remote_play", "remote_port"):
            self.remote.apply()
        if key == "always_on_top":
            self.apply_always_on_top()
        self.refresh_tools()
        self.screen.phone.update()
        for popout in self.popouts.values():
            popout.refresh_tools()
            popout.screen.phone.update()

    def set_theme(self, name, box=None):
        if name == self.prefs["theme"] or self.closing:
            return
        self.set_pref("theme", name)
        # Later, so the Settings page isn't rebuilt from inside the drop-down that asked for this
        QTimer.singleShot(0, self.apply_theme)

    def apply_theme(self):
        """Switch every window to the saved theme without restarting. Running instances are not touched."""
        if self.closing:
            return
        theme.use(self.prefs["theme"])
        Fonts.load()
        QApplication.instance().setStyleSheet(stylesheet())
        retheme()
        self.sync_fault()
        for window in (self, *self.popouts.values()):
            style_title_bar(window)
        # Pages and the sidebar card write colours into their text when they refresh, so refresh the one showing
        if self.stack.currentWidget() in self.pages.values():
            self.show_page(self.page)
        else:
            self.update_power()
        for controller in self.controllers.values():
            item = self.instance_buttons.get(controller.instance.id)
            if item:
                item.set_state(controller.state)
        self.screen.phone.update()
        for popout in self.popouts.values():
            popout.screen.phone.update()

    def update_mirrors(self):
        active = self.active()
        for controller in self.controllers.values():
            if controller.bridge:
                controller.bridge.mirrors = []
        if active and active.bridge and self.prefs["sync_input"]:
            active.bridge.mirrors = [c.bridge for c in self.controllers.values() if c is not active and c.bridge]

    def toggle_power(self):
        controller = self.active()
        if controller:
            self.toggle_controller(controller)

    def pop_out(self, controller):
        key = controller.instance.id
        if key in self.popouts:
            self.popouts[key].raise_()
            self.popouts[key].activateWindow()
            return
        if key == self.current:
            self.screen.phone.show_controller(None)
        window = PopoutWindow(self, controller)
        self.popouts[key] = window
        self.apply_always_on_top()
        window.show()
        if key == self.current:
            self.show_page(self.page)
        self.refresh_tools()

    def toggle_popout(self):
        controller = self.active()
        if not controller:
            return
        popout = self.popouts.get(controller.instance.id)
        if popout:
            popout.close()
        else:
            self.pop_out(controller)

    def docked(self, controller):
        self.popouts.pop(controller.instance.id, None)
        if controller is self.active() and not self.closing:
            self.screen.phone.show_controller(controller)
            self.show_page(self.page)

    def set_up_browser(self, controller):
        if not controller.on:
            self.toast("请先启动 Android")
            return
        progress = Progress(self.dialog_parent(), "无广告浏览器",
                            "先从 Mozilla 下载 Firefox 再在里面打开 uBlock Origin")
        last = [0.0]

        def report(stage, done, total):
            now = time.monotonic()
            if stage == "download" and now - last[0] < 0.1 and done < total:
                return
            last[0] = now
            if stage == "download":
                text, fraction = f"正在下载 Firefox · {done / 1e6:,.0f} / {total / 1e6:,.0f} MB", done / total
            else:
                text, fraction = "正在安装 Firefox…", 1.0
            self.later(lambda: progress.update_progress(text, fraction))

        def finished(_):
            progress.done("还差一步", "Firefox 已设为你的浏览器 并打开了 uBlock Origin 页面 点 添加到 Firefox 再点 添加 之后所有网站(包括 YouTube)的广告都会被拦截")
            if controller is self.active():
                self.show_page("screen")

        self.run(lambda: browser.set_up(controller.emulator, report), finished,
                 lambda error: progress.done("无法设置 Firefox", str(error)))

    def check_for_updates(self, manual=False):
        if not (manual or self.prefs["check_updates"]):
            return

        def found(release):
            if not updates.newer(release.version):
                if manual:
                    self.toast(f"Androidbox {VERSION} 已是最新版本", "good")
                return
            if not manual and self.prefs["skipped_version"] == release.version:
                return
            if self.pending_update and self.pending_update[0].version == release.version:
                return self.offer_update(manual)
            if not (release.installable and system.can_update()):
                self.offer_download_page(release)
            elif self.prefs["auto_update"]:
                self.fetch_update(release, quiet=not manual)
            else:
                self.offer_update_download(release)

        def failed(error):
            if manual:
                self.toast("无法连接 GitHub 请检查网络连接", "bad")

        self.run(updates.latest, found, failed)

    def notes_for(self, release):
        return f"\n\n更新内容 \n{release.notes}" if release.notes else ""

    def offer_download_page(self, release):
        # A copy run from source, or a release without a checksum, is downloaded by hand
        modal = Modal(self.dialog_parent(), f"Androidbox {release.version} 已发布",
                      f"你当前是 {VERSION} 新版本已在 GitHub 上 可以下载 {self.notes_for(release)}")
        modal.action("跳过这个版本", lambda: self.set_pref("skipped_version", release.version), kind="secondary")
        modal.action("下载", lambda: QDesktopServices.openUrl(QUrl(release.page)))
        modal.open()

    def offer_update_download(self, release):
        modal = Modal(self.dialog_parent(), f"Androidbox {release.version} 已发布",
                      f"你当前是 {VERSION} Androidbox 可以现在下载新版本 用 GitHub 的校验值核对 然后在重启安装前先问你 {self.notes_for(release)}")
        modal.action("跳过这个版本", lambda: self.set_pref("skipped_version", release.version), kind="secondary")
        modal.action("下载", lambda: self.fetch_update(release, quiet=False))
        modal.open()

    def fetch_update(self, release, quiet):
        progress = None if quiet else Progress(self.dialog_parent(), f"Androidbox {release.version}",
                                               "正在从 GitHub 下载更新")
        last = [0.0]

        def report(done, total):
            now = time.monotonic()
            if progress and (now - last[0] >= 0.1 or done >= total):
                last[0] = now
                self.later(lambda: progress.update_progress(f"{done / 1e6:,.0f} / {total / 1e6:,.0f} MB",
                                                            done / max(total, 1)))

        def fetched(file):
            if progress:
                progress.close_modal()
            self.pending_update = (release, file)
            self.offer_update(manual=not quiet)

        def failed(error):
            if progress:
                progress.done("更新没有下载成功", f"{error} 请稍后再试 或者去 GitHub 下载")

        self.run(lambda: updates.download(release, report), fetched, failed)

    def offer_update(self, manual=False):
        # Offered once a session, and only where it will be seen: a copy hidden in the tray shows a notice instead
        release, file = self.pending_update
        if self.offered_update == release.version and not manual:
            return
        if not self.isVisible():
            if self.tray_active() and self.offered_update != release.version:
                self.offered_update = release.version
                self.tray.showMessage(f"Androidbox {release.version} 已准备好", "打开 Androidbox 进行安装",
                                      QSystemTrayIcon.MessageIcon.Information, 8000)
            return
        self.offered_update = release.version
        modal = Modal(self.dialog_parent(), f"Androidbox {release.version} 已准备好",
                      f"Androidbox 会保存你的 Android 安装更新后重新打开 {update_permission()}{self.notes_for(release)}")
        modal.action("以后再说", kind="secondary")
        modal.action("重启并更新", self.install_update)
        modal.open()

    def install_update(self):
        release, file = self.pending_update
        # Only a cheap check here: it was verified against GitHub's checksum when it finished downloading
        if not (file.is_file() and file.stat().st_size == release.size):
            # The cached installer vanished or was damaged: fetch it again rather than run something unchecked
            self.pending_update = None
            self.offered_update = None
            return self.fetch_update(release, quiet=False)
        # Show something at once; saving the Androids can take several seconds and the window used to just vanish
        progress = Progress(self.dialog_parent(), f"正在更新到 Androidbox {release.version}",
                            "正在保存你的 Android 然后安装 Androidbox 会自动重新打开")
        progress.update_progress("正在保存你的 Android…", 1.0)
        try:
            system.install_update(file)
        except (OSError, ValueError) as error:
            self.pending_update = None
            progress.done("更新无法开始", f"{error} 请改从 GitHub 下载")
            return
        self.quit_app(patience=25, progress=progress)

    def export_controls(self, package):
        file, _ = QFileDialog.getSaveFileName(self, "导出游戏键位", self.folder_for("controls", f"{package}.json"),
                                              LAYOUT_FILTER)
        if file:
            self.remember_folder("controls", file)
            keymap.export(package, file)
            self.toast(f"布局已保存到 {Path(file).name}", "good")

    def import_controls(self, package):
        file, _ = QFileDialog.getOpenFileName(self, "导入游戏键位", self.folder_for("controls"),
                                              LAYOUT_FILTER)
        if not file:
            return
        self.remember_folder("controls", file)
        try:
            count = keymap.import_layout(package, file)
        except (OSError, ValueError, TypeError, KeyError):
            self.toast("这个文件不是游戏键位布局", "bad")
            return
        for phone in [self.screen.phone, *(popout.screen.phone for popout in self.popouts.values())]:
            if phone.package == package:
                phone.load_controls()
        self.controls_changed()
        self.toast(f"已为 {package} 导入 {count} 个按键", "good")

    def arrange(self):
        running = [controller for controller in self.controllers.values() if controller.on]
        if not running:
            return
        for controller in running:
            self.pop_out(controller)
        area = self.windowHandle().screen().availableGeometry()
        width = area.width() // len(running)
        for index, controller in enumerate(running):
            window = self.popouts[controller.instance.id]
            window.showNormal()
            extra_width = window.frameGeometry().width() - window.width()
            extra_height = window.frameGeometry().height() - window.height()
            window.resize(width - extra_width, area.height() - extra_height)
            window.move(area.left() + index * width, area.top())

    def get_image(self, controller):
        instance = controller.instance

        def resolved(result):
            packages, licenses = result
            size = sum(package.size for package in packages if not package.installed) / 1e9
            modal = Modal(self.dialog_parent(), f"下载 {instance.android}",
                          f"{instance.name} 运行的是 {instance.android} 这台电脑上还没有 需要从 Google 下载 {size:.1f} GB 只需下载一次")
            terms = "\n\n".join(licenses.values())
            modal.add(button("阅读许可协议", lambda: show_text(self.dialog_parent(), "许可协议", terms),
                             kind="link"))
            modal.cancel()
            modal.action("同意并下载", lambda: self.download_image(controller, packages))
            modal.open()

        self.run(lambda: installer.resolve(instance.api, tools=False), resolved,
                 lambda _: self.toast("无法连接 Google 请检查网络连接", "bad"))

    def redownload_image(self, controller):
        instance = controller.instance
        same_image = [other for other in self.controllers.values() if other.instance.api == instance.api]
        running = [other for other in same_image if other.state not in ("off", "crashed")]
        if running:
            names = ", ".join(other.instance.name for other in running)
            self.toast(f"请先停止 {names} 它们共用这个 Android 镜像", "bad")
            return

        def resolved(result):
            packages, _ = result
            confirm(self.dialog_parent(), f"重新下载 {instance.android}",
                   f"从 Google 重新下载最新的 {instance.android} 替换这台电脑上的副本 Android 提示未通过 Play 保护机制认证 或者看起来坏了时值得一试 Google 偶尔会在新镜像里修复这类问题",
                   "重新下载", lambda: self.download_image(controller, packages, force=True))

        self.run(lambda: installer.resolve(instance.api, tools=False), resolved,
                 lambda _: self.toast("无法连接 Google 请检查网络连接", "bad"))

    def download_image(self, controller, packages, force=False):
        name = controller.instance.android
        subtitle = "再次直接从 Google 下载" if force else "直接从 Google 下载 只需一次"
        progress = Progress(self.dialog_parent(), f"正在获取 {name}", subtitle)
        last = [0.0]

        def report(package, done, total, stage):
            now = time.monotonic()
            if now - last[0] < 0.1 and done < total:
                return
            last[0] = now
            verb = {"download": "正在下载", "verify": "正在校验", "unpack": "正在解压"}[stage]
            amount = f" · {done / 1e6:,.0f} / {total / 1e6:,.0f} MB" if stage == "download" else ""
            self.later(lambda: progress.update_progress(f"{verb} {name}{amount}", done / max(total, 1)))

        def installed(_):
            progress.close_modal()
            controller.start()

        self.run(lambda: installer.install(packages, report, force), installed,
                 lambda error: progress.done("下载已停止", f"{error} 再次启动实例即可继续下载"))

    def back_up(self, controller):
        if controller.instance.real:
            self.toast("这只适用于 Androidbox 自己的实例 不适用于连接的手机")
            return
        instance = controller.instance
        if controller.state not in ("off", "crashed"):
            self.toast(f"备份前请先停止 {instance.name}")
            return
        file, _ = QFileDialog.getSaveFileName(self, "备份实例",
                                              self.folder_for("backups", f"{instance.name} 备份.androidbox"),
                                              BACKUP_FILTER)
        if not file:
            return
        self.remember_folder("backups", file)
        progress = Progress(self.dialog_parent(), "正在备份", f"正在把 {instance.name} 保存到 {Path(file).name}")
        self.run(lambda: instances.backup(instance, file, self.byte_progress(progress)),
                 lambda _: progress.done("备份已保存", f"{instance.name} 已保存到 {file} 随时可以在 全部实例 里恢复"),
                 lambda error: progress.done("备份失败", str(error)))

    def restore_backup(self):
        file, _ = QFileDialog.getOpenFileName(self, "恢复备份", self.folder_for("backups"), BACKUP_FILTER)
        if not file:
            return
        self.remember_folder("backups", file)
        try:
            slot = instances.free_slot(self.instances)
        except RuntimeError as error:
            self.toast(str(error), "bad")
            return
        progress = Progress(self.dialog_parent(), "正在恢复", f"正在解压 {Path(file).name}")

        def restored(instance):
            if any(existing.name == instance.name for existing in self.instances):
                instance.name = f"{instance.name}(已恢复)"
            instances.adopt(self.instances, instance)
            self.add_controller(instance)
            progress.done("已恢复", f"{instance.name} 回来了 应用和数据都在")
            self.select(instance.id)

        self.run(lambda: instances.restore(file, slot, self.byte_progress(progress)), restored,
                 lambda error: progress.done("恢复失败", str(error)))

    def byte_progress(self, progress):
        last = [0.0]

        def report(done, total):
            now = time.monotonic()
            if now - last[0] >= 0.1 or done >= total:
                last[0] = now
                self.later(lambda: progress.update_progress(f"{done / 1e9:.1f} / {total / 1e9:.1f} GB",
                                                            done / total))

        return report

    def new_instance(self):
        try:
            instances.free_slot(self.instances)
        except RuntimeError as error:
            self.toast(str(error), "bad")
            return
        modal = Modal(self.dialog_parent(), "新建实例",
                      "一台独立的 Android 有自己的应用 账号和设置")
        name = QLineEdit(f"Android {len(self.instances) + 1}")
        name.setMaxLength(32)
        display = QComboBox()
        for preset, (width, height, _) in instances.RESOLUTIONS.items():
            display.addItem(f"{instances.display_name(preset)}  ·  {width}×{height}", preset)
        android = QComboBox()
        android.addItem("Android 16(推荐)", "36")
        android.addItem("Android 11(可运行较老的 32 位游戏)", "30")
        android.addItem("Android 4.1 — 用于 OUYA/GameStick 游戏(实验性 较慢 没有 Play 商店)",
                        installer.LEGACY_API)
        storage = QComboBox()
        for size in instances.DISK_SIZES:
            storage.addItem(f"{size} GB" + ("  (大型游戏需要更多)" if size == instances.DISK_SIZES[0] else ""), size)
        location, location_row = self.storage_location_picker(self.prefs["default_storage_path"])
        modal.add(label("名称", "Section"))
        modal.add(name)
        saved = profiles.presets()
        start = QComboBox()
        start.addItem("标准设置", None)
        for values in saved:
            start.addItem(values["name"], values)
        custom = [label("显示", "Section"), display, label("Android 版本", "Section"), android,
                  label("存储空间", "Section"), storage, label("文件存放位置", "Section"), location_row]
        if saved:
            modal.add(label("起始配置", "Section"))
            modal.add(start)

            def pick():
                for widget in custom:
                    widget.setVisible(start.currentData() is None)

            start.currentIndexChanged.connect(pick)
        for widget in custom:
            modal.add(widget)
        modal.cancel()
        modal.action("创建", lambda: self.create_instance(name.text(), display.currentData(), android.currentData(),
                                                            start.currentData(), storage.currentData(),
                                                            location.text()))
        modal.open()
        name.setFocus()
        name.selectAll()

    def connect_phone(self):
        """Adds the user's own phone, over USB or Wi-Fi, as an instance that shows and controls its screen"""
        try:
            instances.free_slot(self.instances)
        except RuntimeError as error:
            self.toast(str(error), "bad")
            return
        modal = Modal(self.dialog_parent(), "连接你的手机",
                      "在这里显示手机画面 并能用鼠标 键盘 键位 手柄和宏操作它 请在手机的开发者选项里打开 USB 调试 插上数据线 手机询问时允许这台电脑", width=480)
        found = QComboBox()
        status = label("正在查找手机…", "Small", wrap=True)
        known = {instance.device for instance in self.instances if instance.real}

        def look():
            found.clear()
            status.setText("正在查找手机…")

            def listed(phones):
                found.clear()
                for serial, state, name in phones:
                    if serial in known:
                        continue
                    note = {"device": "", "unauthorized": "  (请在手机上允许这台电脑 然后重新查找)",
                            "offline": "  (离线 请拔掉再插上)"}.get(state, f"  ({state})")
                    found.addItem(f"{name}  ·  {serial}{note}", (serial, state, name))
                status.setText("" if found.count() else "还没找到手机 请检查数据线并确认 USB 调试已打开 或者在下面通过 Wi-Fi 连接")

            self.run(mirror.devices, listed, lambda _: status.setText("adb 无法列出手机"))

        modal.add(label("通过 USB", "Section"))
        modal.add(row(found, button("重新查找", look, kind="secondary")))
        modal.add(status)
        modal.add(label("通过 Wi-Fi", "Section"))
        modal.add(label("在手机上打开 开发者选项 再打开 无线调试 输入它显示的地址 第一次使用时 点 使用配对码配对设备 并把那个地址和配对码也填上",
                        "Small", wrap=True))
        address = QLineEdit()
        address.setPlaceholderText("地址 比如 192.168.1.20:41235")
        pairing = QLineEdit()
        pairing.setPlaceholderText("配对地址(仅第一次)")
        code = QLineEdit()
        code.setPlaceholderText("配对码")
        code.setMaxLength(6)
        code.setFixedWidth(90)
        modal.add(address)
        modal.add(row(pairing, code))
        wifi_status = label("", "Small", wrap=True)
        wifi_status.hide()
        modal.add(wifi_status)
        modal.cancel()
        adding = []

        def add():
            if adding:
                return False
            wifi = address.text().strip()
            if not wifi and pairing.text().strip():
                wifi_status.setText("还要在上面的框里填 无线调试 主界面显示的地址 它的端口和配对端口不一样")
                wifi_status.show()
                return False
            if not wifi and not found.currentData():
                status.setText("选一台手机 或者输入它的 Wi-Fi 地址")
                return False
            if not wifi and found.currentData()[1] != "device":
                status.setText("手机还没有允许这台电脑 请在手机上点 允许 然后重新查找")
                return False
            adding.append(True)
            status.setText("正在连接…")

            def work():
                if wifi:
                    if pairing.text().strip() and code.text().strip():
                        ok, message = mirror.pair(pairing.text(), code.text())
                        if not ok:
                            raise OSError(f"配对失败 {message}")
                    ok, message = mirror.connect(wifi)
                    if not ok:
                        raise OSError(f"无法连接 {message}")
                    serial = wifi if ":" in wifi else f"{wifi}:5555"
                    name = next((name for found_serial, _, name in mirror.devices() if found_serial == serial),
                                "Phone")
                else:
                    serial, _, name = found.currentData()
                size = mirror.screen_size(serial)
                if not size:
                    raise OSError("手机没有报告屏幕尺寸 请解锁后重试")
                return serial, name, size

            def done(result):
                adding.clear()
                serial, name, (width, height, density) = result
                modal.close_modal()
                instance = instances.create(self.instances, name, device=serial, width=width, height=height,
                                            density=density, block_ads=False)
                self.add_controller(instance)
                self.select(instance.id)
                self.toast(f"已添加 {instance.name} 启动它就能看到画面", "good")

            def failed(error):
                adding.clear()
                status.setText("")
                (wifi_status if wifi else status).setText(str(error))
                if wifi:
                    wifi_status.show()

            wifi_status.hide()
            self.run(work, done, failed)
            return False

        modal.action("添加手机", add)
        modal.open()
        look()

    def choose_default_storage(self):
        folder = QFileDialog.getExistingDirectory(self, "新实例的默认位置",
                                                  self.prefs["default_storage_path"] or str(Path.home()))
        if folder:
            self.set_pref("default_storage_path", folder)
            self.show_page(self.page)

    def clear_default_storage(self):
        self.set_pref("default_storage_path", "")
        self.show_page(self.page)

    def storage_location_picker(self, initial=""):
        default_path = self.prefs["default_storage_path"]
        field = QLineEdit(initial)
        field.setReadOnly(True)
        field.setPlaceholderText("默认位置" if default_path else "和 Androidbox 本身同一个文件夹")

        def browse():
            folder = QFileDialog.getExistingDirectory(self, "这个实例的文件存放位置", field.text() or
                                                       default_path or str(Path.home()))
            if folder:
                field.setText(folder)

        choose = button("选择…", browse, kind="secondary")
        default = button("默认", lambda: field.setText(default_path), kind="secondary")
        return field, row(field, choose, default)

    def create_instance(self, name, display="Phone", api=installer.DEFAULT_API, preset=None,
                        disk=instances.DISK_SIZES[0], storage_path="", select=True, **chosen):
        if preset:
            hardware = {key: preset[key] for key in profiles.PRESET_FIELDS if key in preset}
            if hardware.get("api") not in installer.ANDROID_VERSIONS:
                hardware.pop("api", None)
        else:
            hardware = instances.new_hardware(display, api, disk, **chosen)
        if storage_path:
            hardware["storage_path"] = storage_path
        try:
            instance = instances.create(self.instances, name.strip() or "Android", **hardware)
        except RuntimeError as error:
            self.toast(str(error), "bad")
            return None
        self.add_controller(instance)
        if select:
            self.select(instance.id)
        self.toast(f"已创建 {instance.name} 第一次启动会稍慢一些", "good")
        return instance

    def clone_instance(self, controller):
        if controller.instance.real:
            self.toast("这只适用于 Androidbox 自己的实例 不适用于连接的手机")
            return
        if controller.state not in ("off", "crashed"):
            self.toast(f"克隆前请先停止 {controller.instance.name}")
            return
        try:
            slot = instances.free_slot(self.instances)
        except RuntimeError as error:
            self.toast(str(error), "bad")
            return
        self.toast(f"正在克隆 {controller.instance.name}…")

        def cloned(copy):
            instances.adopt(self.instances, copy)
            self.add_controller(copy)
            self.pages["instances"].refresh()
            self.toast(f"已创建 {copy.name}", "good")

        def failed(error):
            reason = "磁盘已满" if getattr(error, "errno", None) == 28 else str(error)
            self.toast(f"无法克隆 {controller.instance.name} {reason}", "bad")

        self.run(lambda: instances.clone(controller.instance, slot), cloned, failed)

    def delete_instance(self, controller):
        instance = controller.instance

        def delete():
            # Stopping can take a while, and a second click used to start a second delete
            if instance.id in self.deleting:
                return
            self.deleting.add(instance.id)

            def stopped():
                instances.forget(self.instances, instance)
                self.remove_controller(controller)
                self.select(None)
                self.run(lambda: instances.erase(instance), erased, erased)

            def erased(_=None):
                self.deleting.discard(instance.id)
                if not instance.real and instance.folder.exists():
                    # Usually another program still has a file open. The instance is gone from the list either way
                    self.toast(f"已删除 {instance.name} 但它的一些文件还在 {instance.folder} 等没有程序在用时请自己删掉那个文件夹", "bad")
                    return
                self.toast(f"{'Removed' if instance.real else 'Deleted'} {instance.name}", "good")

            popout = self.popouts.get(instance.id)
            if popout:
                popout.close()
            self.toast(f"{'Removing' if instance.real else 'Deleting'} {instance.name}…")
            controller.stop(then=stopped)

        if instance.real:
            confirm(self.dialog_parent(), f"移除 {instance.name} 吗", "Androidbox 不再显示这台手机 并把它从列表里去掉 手机上的任何东西都不会动", "移除", delete, danger=True)
            return
        confirm(self.dialog_parent(), f"删除 {instance.name}", "这会移除该实例及其所有应用和数据 此操作无法撤销", "Delete", delete, danger=True)

    def rename(self, controller, text):
        text = text.strip()
        if not text or text == controller.instance.name:
            return
        controller.instance.name = text
        controller.save()
        self.instance_buttons[controller.instance.id].update()
        self.update_header()
        popout = self.popouts.get(controller.instance.id)
        if popout:
            popout.refresh()

    def update_live(self):
        # Pictures and meters in the sidebar cards, the header and the instance grid, without rebuilding any
        if self.unseen():
            return
        for key, item in self.instance_buttons.items():
            controller = self.controllers.get(key)
            if controller:
                usage = controller.usage
                item.set_live(controller.thumb, f"{usage[0]:.0f}%  ·  {usage[1]:.1f} GB" if usage else "")
        self.update_stats()
        if self.page == "instances":
            self.pages["instances"].update_live()

    def logo_clicked(self):
        now = time.monotonic()
        self.logo_taps = [tap for tap in self.logo_taps if now - tap < 4] + [now]
        if len(self.logo_taps) >= fun.LOGO_CLICKS:
            self.logo_taps = []
            self.toast(random.choice(fun.LOGO_QUIPS))

    def listen_for_konami(self, listening):
        # A filter on the whole app has Python look at every event there is: each frame, timer tick and mouse
        # move. It is only wanted on the one page, so it comes off while a game is on screen
        if listening != self.konami_listening:
            self.konami_listening = listening
            app = QApplication.instance()
            app.installEventFilter(self) if listening else app.removeEventFilter(self)

    def eventFilter(self, watched, event):
        if watched is getattr(self, "header", None):
            if event.type() == QEvent.Type.Resize:
                self.fit_header()
            return False
        # Up, up, down, down, left, right, left, right, B, A, on the instances page, where no game is listening
        if event.type() == QEvent.Type.KeyPress and self.page == "instances" and self.isActiveWindow():
            key = event.key()
            self.konami = self.konami + 1 if key == fun.KONAMI[self.konami] else int(key == fun.KONAMI[0])
            if self.konami == len(fun.KONAMI):
                self.konami = 0
                self.easter_egg("konami")
        return False

    def easter_egg(self, phrase):
        self.toast(fun.SECRETS.get(phrase, ""))
        if phrase in fun.CONFETTI:
            fun.rain(self)
        if phrase == "do a barrel roll":
            live = self.live()
            if live:
                live.rotate()
                QTimer.singleShot(1200, live.rotate)
            else:
                fun.rain(self)

    def palette_commands(self):
        commands = []
        controller = self.active()
        live = self.live()

        def add(title, kind, action):
            commands.append((title, kind, action))

        if controller:
            for name in ("screen", "controls", "macros", "library", "settings"):
                add(f"前往{PAGES[name][1]}", "Page", lambda name=name: self.show_page(name))
        add("前往全部实例", "Page", lambda: self.select(None))
        add("前往档案", "Page", lambda: self.show_page("profile"))
        add("远程游玩", "设置", lambda: show_link(self) if self.remote.running else self.select(None))
        if self.prefs["game_list"]:
            add("前往游戏列表", "页面", lambda: self.show_page("gamelist"))
        for other in self.controllers.values():
            name = other.instance.name
            add(f"打开 {name}", "实例", lambda other=other: self.select(other.instance.id))
            if other.state in ("off", "crashed"):
                add(f"启动 {name}", "实例", other.start)
            elif other.state == "on":
                add(f"停止 {name}", "实例", other.stop)
                add(f"重启 {name}", "实例", other.restart)
        for title, method, needs_live in (
                ("截图", "screenshot", True), ("录屏", "toggle_video", True),
                ("旋转屏幕", "rotate", True), ("全屏", "toggle_fullscreen", False),
                ("在独立窗口中打开", "toggle_popout", False), ("安装应用", "choose_apps", False),
                ("添加文件到 Download 文件夹", "choose_files", False), ("从 Android 导出文件", "pull_files", True),
                ("设置位置", "choose_location", True), ("摇一摇设备", "shake", True),
                ("开关游戏键位", "toggle_game_controls", False),
                ("编辑游戏键位", "edit_controls", False), ("录制宏", "record_macro", True),
                ("开关节能模式", "toggle_eco", False), ("开关静音", "toggle_mute", False),
                ("开关同步输入", "toggle_sync", False), ("Androidbox 窗口置顶", "toggle_pin", False),
                ("显示或隐藏检查器", "toggle_inspector", False)):
            if live or not needs_live:
                add(title, "操作", getattr(self, method))
        if controller:
            page = self.pages["settings"]
            page.refresh(controller)
            for title in page.titles():
                add(title, "设置", lambda title=title: (self.show_page("settings"), page.search(title)))
            if live:
                for state in controller.emulator.snapshots():
                    add(f"读取存档 {state}", "存档",
                        lambda state=state: self.load_snapshot(controller, state))
                for macro in macros.load():
                    add(f"播放宏 {macro['name']}", "宏",
                        lambda name=macro["name"]: controller.run_macro_named(name))
        return commands

    def open_palette(self):
        Palette(self.dialog_parent(), self.palette_commands(), fun.secret_key, self.easter_egg).open()

    def run_schedule(self):
        # Starts and stops instances at the times they were given, once for each time it comes round
        now = time.localtime()
        clock, stamp = time.strftime("%H:%M", now), time.strftime("%Y-%m-%d %H:%M", now)
        for controller in self.controllers.values():
            instance = controller.instance
            for kind, at, action, message in (("start", instance.start_at, controller.start, "启动"),
                                              ("stop", instance.stop_at, controller.stop, "停止")):
                if at == clock and self.scheduled.get((instance.id, kind)) != stamp:
                    self.scheduled[(instance.id, kind)] = stamp
                    action()
                    self.toast(f"已按计划{message} {instance.name}")

    def set_automation(self, controller, **changes):
        for key, value in changes.items():
            setattr(controller.instance, key, value)
        controller.save()

    def set_time(self, controller, key, text):
        text = text.strip()
        found = re.fullmatch(r"([01]?\d|2[0-3])[:.]([0-5]\d)", text)
        if text and not found:
            self.toast("请用 24 小时制时间 比如 08:30", "bad")
            self.refresh_settings()
            self.refresh_tools()
            return
        self.set_automation(controller, **{key: f"{int(found[1]):02d}:{found[2]}" if found else ""})
        self.refresh_settings()
        self.refresh_tools()

    def save_snapshot(self, controller):
        if not controller.on:
            self.toast("请先启动 Android", "bad")
            return

        def submit(text):
            name = emulator.snapshot_name(text)
            if name in controller.emulator.snapshots():
                self.toast(f"已经有一个叫 {name} 的存档了 请先删掉它", "bad")
                return False
            self.toast(f"正在保存 {name}…")
            self.run(lambda: controller.emulator.save_snapshot(name),
                     lambda ok: self.snapshot_done(ok, f"已保存存档 {name}", "无法保存存档"))

        self.ask("保存当前状态", "把这个实例原样保存下来 应用 数据和屏幕上的内容 以后读取它就能回到这一刻",
                 "打下一关之前", "保存", submit)

    def snapshot_done(self, ok, success, failure):
        self.toast(success if ok else failure, "good" if ok else "bad")
        self.refresh_settings()
        # Saved states are also listed in the side panel beside the screen
        self.refresh_tools()

    def load_snapshot(self, controller, name):
        if not name or not controller.on:
            self.toast("请先启动 Android", "bad")
            return

        def load():
            self.toast(f"正在读取 {name}…")
            self.run(lambda: controller.emulator.load_snapshot(name),
                     lambda ok: self.snapshot_done(ok, f"已回到 {name}", "无法读取这个存档"))

        confirm(self.dialog_parent(), f"回到 {name}", "这个实例在保存之后做的所有操作都会丢失 除非先保存当前状态", "读取", load)

    def delete_snapshot(self, controller, name):
        if not name:
            return

        def remove():
            if controller.on:
                return controller.emulator.delete_snapshot(name)
            # With Android off there is no console to ask, and a saved state is just a folder
            shutil.rmtree(controller.instance.folder / "snapshots" / name, ignore_errors=True)
            return True

        confirm(self.dialog_parent(), f"删除 {name}", "这个存档会被永久删除", "删除",
                lambda: self.run(remove, lambda ok: self.snapshot_done(ok, f"已删除 {name}",
                                                                       "无法删除这个存档")), danger=True)

    def collect_diagnostics(self, controller):
        instance = controller.instance
        file, _ = QFileDialog.getSaveFileName(self, "保存诊断信息",
                                              self.folder_for("diagnostics", f"{instance.name} 诊断信息.zip"),
                                              "Zip 文件 (*.zip)")
        if not file:
            return
        self.remember_folder("diagnostics", file)
        self.toast("正在收集诊断信息…")

        def done(problems):
            self.toast(f"已保存 {Path(file).name} " + (f"发现 {plural(problems, '个已知问题')} 请先打开 summary.txt" if problems else "日志里没有发现已知问题"), "good")

        self.run(lambda: diagnostics.collect(controller.emulator, file), done,
                 lambda error: self.toast(f"无法保存诊断信息 {error}", "bad"))

    def set_hardware(self, controller, **changes):
        # A text box reports "finished" whenever it loses focus, changed or not
        if all(getattr(controller.instance, key) == value for key, value in changes.items()):
            return
        for key, value in changes.items():
            setattr(controller.instance, key, value)
        controller.save()
        if controller.state in ("on", "booting"):
            self.toast("已保存 重启 Android 后生效")

    def test_proxy(self, text):
        self.toast("正在测试代理…")
        self.run(lambda: instances.test_proxy(text),
                 lambda result: self.toast(result[1], "good" if result[0] else "bad"),
                 lambda error: self.toast(f"无法测试代理 {error}", "bad"))

    def set_resolution(self, controller, preset):
        width, height, density = instances.RESOLUTIONS[preset]
        self.set_hardware(controller, width=width, height=height, density=density)

    def pick_display(self, controller, value):
        if value == "custom":
            self.custom_resolution(controller)
        elif value != "Custom":
            self.set_resolution(controller, value)

    def custom_resolution(self, controller):
        instance = controller.instance
        modal = Modal(self.dialog_parent(), "自定义显示",
                      "尺寸可设 320 到 3840 像素 密度决定界面元素的大小 160 很小 420 相当于手机 640 很大")
        fields = {key: QLineEdit(str(getattr(instance, key))) for key in instances.SIZE_LIMITS}
        modal.add(label("宽度和高度(像素)", "Section"))
        modal.add(row(fields["width"], fields["height"]))
        modal.add(label("密度(dpi)", "Section"))
        modal.add(fields["density"])

        def apply():
            try:
                values = {key: int(field.text()) for key, field in fields.items()}
            except ValueError:
                self.toast("请输入整数", "bad")
                return False
            for key, (low, high) in instances.SIZE_LIMITS.items():
                if not low <= values[key] <= high:
                    self.toast(f"{dict(width='宽度', height='高度', density='密度').get(key, key)}必须在 {low} 到 {high} 之间", "bad")
                    return False
            self.set_hardware(controller, **values)

        modal.cancel()
        modal.action("使用这个显示设置", apply)
        modal.closed.connect(self.refresh_settings)
        modal.open()

    def refresh_settings(self):
        if self.page == "settings" and self.active():
            self.show_page("settings")

    def set_storage(self, controller, size):
        instance = controller.instance
        if size == instance.disk:
            return

        def erase():
            instance.disk = size
            instance.wipe_next = True
            controller.save()
            if controller.state in ("on", "booting"):
                controller.stop(then=controller.start)
            else:
                self.toast(f"{instance.name} 下次启动时存储空间变为 {size} GB")

        modal = confirm(self.dialog_parent(), "修改存储空间", f"{instance.name} 的存储空间将变为 {size} GB 这会清除上面的所有应用和数据 此操作无法撤销", "清除并修改", erase, danger=True)
        modal.closed.connect(self.refresh_settings)

    def ask(self, title, text, default, action, submit):
        modal = Modal(self.dialog_parent(), title, text)
        field = QLineEdit(default)
        field.setMaxLength(profiles.NAME_LIMIT)
        modal.add(field)
        modal.cancel()
        modal.action(action, lambda: submit(field.text()))
        modal.open()
        field.setFocus()
        field.selectAll()

    def edit_mirrors(self, then=None):
        modal = Modal(self.dialog_parent(), "下载镜像源",
                      "Google 服务器慢或被墙时 从这些地址获取 Android 每行一个网址 它们会在 Google 之后依次尝试 无论从哪里下载 都会核对软件包列表里的校验值 示例 https://mirrors.cloud.tencent.com/AndroidSDK/")
        field = QPlainTextEdit("\n".join(self.prefs["mirrors"]))
        field.setPlaceholderText("https://mirrors.cloud.tencent.com/AndroidSDK/")
        field.setMinimumHeight(110)
        modal.add(field)
        modal.cancel()

        def save():
            lines = [line.strip() for line in field.toPlainText().splitlines() if line.strip()]
            valid = [mirror for mirror in map(installer.normalize_mirror, lines) if mirror]
            if len(valid) < len(lines):
                self.toast("已跳过不是以 http:// 或 https:// 开头的行", "bad")
            self.set_pref("mirrors", valid)
            self.toast(f"Google 之后使用 {len(valid)} 个镜像源" if valid
                       else "只从 Google 下载", "good")
            if then:
                then()

        modal.action("保存", save)
        modal.open()
        field.setFocus()

    def show_profile_name(self):
        name = profiles.active()
        self.profile_chip.show_profile(name, instances.initials(name))

    def open_profile_menu(self):
        menu = QMenu(self)
        current = profiles.active()
        for name in profiles.names():
            action = menu.addAction(name)
            action.setCheckable(True)
            action.setChecked(name == current)
            action.triggered.connect(lambda _=False, target=name: self.switch_profile(target))
        menu.addSeparator()
        menu.addAction("管理档案…", lambda: self.show_page("profile"))
        menu.exec(self.profile_chip.mapToGlobal(QPoint(0, self.profile_chip.height() + 4)))

    def phones(self):
        return [self.screen.phone, *(popout.screen.phone for popout in self.popouts.values())]

    def reload_profile(self):
        for phone in self.phones():
            phone.finish_editing()
        self.prefs = settings.load()
        macros.forget()
        for phone in self.phones():
            phone.load_controls()
        for controller in self.controllers.values():
            controller.macros_changed.emit()
        self.update_mirrors()
        self.show_profile_name()
        self.refresh_tools()
        for popout in self.popouts.values():
            popout.refresh_tools()
        if self.page in GLOBAL_PAGES or self.active():
            self.show_page(self.page)

    def watch_profile(self):
        # Looked at again as soon as the window is back, so nothing is missed
        if self.unseen() or any(phone.editing for phone in self.phones()):
            return
        if profiles.changed_outside():
            self.reload_profile()
            self.toast("你的档案已被另一台电脑更新")

    def switch_profile(self, name):
        if name == profiles.active():
            return
        profiles.activate(name)
        self.reload_profile()
        self.toast(f"已切换到 {name}", "good")

    def new_profile(self):
        def submit(text):
            try:
                name = profiles.create(text)
            except (OSError, ValueError) as error:
                self.toast(str(error), "bad")
                return False
            self.switch_profile(name)

        self.ask("新建档案", "从头开始 使用你自己的游戏键位 宏和预设", "", "创建", submit)

    def rename_profile(self, name):
        def submit(text):
            try:
                profiles.rename(name, text)
            except (OSError, ValueError) as error:
                self.toast(str(error), "bad")
                return False
            self.reload_profile()

        self.ask("重命名档案", f"给 {name} 起个新名字", name, "重命名", submit)

    def duplicate_profile(self, name):
        def submit(text):
            try:
                profiles.duplicate(name, text)
            except (OSError, ValueError) as error:
                self.toast(str(error), "bad")
                return False
            self.pages["profile"].refresh()
            self.toast(f"已创建 {text.strip()}", "good")

        self.ask("复制档案", f"复制 {name} 包括它所有的布局 宏和预设",
                 profiles.unique(f"{name} 副本"), "复制", submit)

    def delete_profile(self, name):
        if len(profiles.names()) < 2:
            self.toast("至少要保留一个档案", "bad")
            return
        layouts, saved, presets = profiles.summary(name)
        note = " 所有同步它的电脑上都会删除" if profiles.syncing() else ""

        def delete():
            if name == profiles.active():
                profiles.activate(next(other for other in profiles.names() if other != name))
                self.reload_profile()
            try:
                profiles.delete(name)
            except (OSError, ValueError) as error:
                self.toast(str(error), "bad")
                return
            self.pages["profile"].refresh()
            self.toast(f"已删除 {name}", "good")

        confirm(self.dialog_parent(), f"删除 {name}", f"这会移除它的 {layouts} 个游戏布局 {saved} 个宏和 {presets} 个预设 此操作无法撤销 {note}", "删除", delete, danger=True)

    def export_profile(self, name):
        file, _ = QFileDialog.getSaveFileName(self, "导出档案", self.folder_for("profiles", f"{name}{profiles.EXTENSION}"),
                                              PROFILE_FILTER)
        if file:
            self.remember_folder("profiles", file)
            profiles.export(name, file)
            self.toast(f"已把 {name} 保存到 {Path(file).name}", "good")

    def import_profile(self):
        file, _ = QFileDialog.getOpenFileName(self, "导入档案", self.folder_for("profiles"), PROFILE_FILTER)
        if not file:
            return
        self.remember_folder("profiles", file)
        try:
            name = profiles.import_profile(file)
        except (OSError, ValueError) as error:
            self.toast(str(error), "bad")
            return
        self.pages["profile"].refresh()
        self.toast(f"已导入 {name} 随时可以切换过去", "good")

    def choose_sync_folder(self):
        start = profiles.sync_folder() or str(Path.home())
        folder = QFileDialog.getExistingDirectory(self, "选择同步文件夹", start)
        if not folder or Path(folder) == Path(profiles.sync_folder() or "."):
            return
        try:
            uploaded, found = profiles.start_sync(folder)
        except OSError as error:
            self.toast(f"无法使用这个文件夹 {error}", "bad")
            return
        self.reload_profile()
        parts = []
        if uploaded:
            parts.append(f"从这台电脑添加了 {plural(uploaded, '个档案')}")
        if found:
            parts.append(f"发现那里已有 {plural(found, '个档案')}")
        self.toast(f"正在通过 {Path(folder).name} 同步" + (f": {', '.join(parts)}" if parts else ""), "good")

    def stop_syncing(self):
        try:
            profiles.stop_sync()
        except OSError as error:
            self.toast(f"无法把档案复制回来 {error}", "bad")
            return
        self.reload_profile()
        self.toast("同步已关闭 这台电脑保留自己的档案副本", "good")

    def save_preset(self, controller):
        instance = controller.instance

        def submit(text):
            try:
                name = profiles.save_preset(text, instance)
            except (OSError, ValueError) as error:
                self.toast(str(error), "bad")
                return False
            self.toast(f"已把预设 {name} 保存到 {profiles.active()}", "good")

        self.ask("另存为预设", "起个名字 新建实例时就能看到它", instance.name, "保存",
                 submit)

    def delete_preset(self, name):
        profiles.delete_preset(name)
        self.pages["profile"].refresh()

    def stop_all(self):
        for controller in self.controllers.values():
            controller.stop()

    def start_all(self):
        for controller in self.controllers.values():
            controller.start()

    def groups(self):
        return sorted({c.instance.group for c in self.controllers.values() if c.instance.group}, key=str.lower)

    def in_group(self, group):
        return [c for c in self.controllers.values() if c.instance.group.lower() == group.lower()]

    def start_group(self, group):
        for controller in self.in_group(group):
            controller.start()

    def stop_group(self, group):
        for controller in self.in_group(group):
            controller.stop()

    def play_macro_on_group(self, group, macro):
        playing, skipped = [], []
        for controller in self.in_group(group):
            reason = controller.macro_problem(macro)
            if reason:
                skipped.append(f"{controller.instance.name} ({reason})")
            else:
                controller.play_macro(macro)
                playing.append(controller)
        if not playing:
            self.toast(f"{macro['name']} 没有播放 " + ", ".join(skipped), "bad")
            return
        text = f"正在 {group} 的 {plural(len(playing), '个实例')}上播放 {macro['name']}"
        self.toast(text + (" 已跳过 " + ", ".join(skipped) if skipped else ""), "text" if skipped else "good")

    def stop_macro_on_group(self, group, name):
        for controller in self.in_group(group):
            if controller.playing == name:
                controller.stop_macro()

    def set_group(self, controller, text):
        text = " ".join(text.split())
        if text == controller.instance.group:
            return
        # The same group typed another way joins it rather than starting a second one
        text = next((group for group in self.groups() if group.lower() == text.lower()), text)
        self.set_automation(controller, group=text)
        if self.page == "instances":
            self.show_page("instances")

    def apply_template(self, package, name):
        def apply():
            keymap.save(package, keymap.template(name))
            for phone in self.phones():
                if phone.package == package:
                    phone.load_controls()
            self.controls_changed()
            self.toast(f"已从 {name} 布局开始 把每个按键挪到游戏对应的按钮上", "good")

        if keymap.load(package):
            confirm(self.dialog_parent(), "替换这个游戏的键位",
                    f"{name} 布局将替换你为 {package} 设置的键位", "替换", apply,
                    danger=True)
        else:
            apply()

    def offer_game_setup(self, controller):
        # Once per game: when a game on the list opens and you haven't set it up yourself, offer the list's setup
        package = controller.package
        if not package or not self.prefs["game_list"] or package in self.prefs["game_list_offered"]:
            return
        listed = gamelist.entry(package)
        if not listed or not (listed.get("fps") or listed.get("controls")):
            return
        if keymap.load(package) or profiles.game(package).get("fps"):
            return
        self.set_pref("game_list_offered", [*self.prefs["game_list_offered"], package][-500:])
        parts = [part for part, there in (("帧率", listed.get("fps")), ("键位", listed.get("controls")))
                 if there]
        self.offer.show_offer(f"游戏列表里有 {listed['name']} 的{'和'.join(parts)} 要使用吗",
                              "使用", lambda: self.use_game_setup(controller, package))

    def open_link(self, url):
        QDesktopServices.openUrl(QUrl(url))

    def open_in_play(self, controller, package):
        def opened(result):
            code, output = result
            if code != 0:
                self.toast(f"Google Play 没有打开 {output.splitlines()[-1] if output else '没有响应'}", "bad")
                return
            self.select(controller.instance.id)

        self.run(lambda: controller.emulator.open_url(gamelist.play_link(package)), opened,
                 lambda error: self.toast(f"Google Play 没有打开 {error}", "bad"))

    def create_for_game(self, package):
        # A new instance with the setup the game list suggests for this game, within what this PC has
        listed = gamelist.entry(package)
        if not listed or not listed.get("instance"):
            return
        settings, less = gamelist.instance_settings(listed)
        taken = {controller.instance.name.lower() for controller in self.controllers.values()}
        name = listed["name"][:instances.NAME_LIMIT].strip()
        number = 2
        while name.lower() in taken:
            suffix = f" {number}"
            name = listed["name"][:instances.NAME_LIMIT - len(suffix)].strip() + suffix
            number += 1
        instance = self.create_instance(name, **settings)
        if instance and less:
            self.toast(f"已创建 {instance.name} {' 和 '.join(less)}已按这台电脑能腾出的最大值设置", "good")

    def use_game_setup(self, controller, package):
        listed = gamelist.entry(package)
        if not listed:
            return

        def apply():
            changed = gamelist.apply(listed)
            for phone in self.phones():
                if phone.package == package:
                    phone.load_controls()
            for each in self.controllers.values():
                if each.package == package:
                    each.refresh_frame_rate()
            self.controls_changed()
            if self.page in ("library", "gamelist") and (self.active() or self.page == "gamelist"):
                self.show_page(self.page)
            self.toast(f"已为 {listed['name']} 使用游戏列表中的{'和'.join(changed)}", "good")

        if listed.get("controls") and keymap.load(package):
            confirm(self.dialog_parent(), "替换这个游戏的键位",
                    f"游戏列表中的布局将替换你为 {listed['name']} 设置的键位 想保留的话 请先在 游戏键位 页导出", "替换", apply, danger=True)
        else:
            apply()

    def track_play(self, controller):
        # With drafts on, a game's time in front is noted when it leaves, with any crash Android logged meanwhile
        key = controller.instance.id
        drafting = self.prefs["game_list"] and self.prefs["game_list_drafts"]
        package = controller.package if controller.state == "on" and drafting else None
        current = self.sessions.get(key)
        if current and current[0] == package:
            return
        self.sessions.pop(key, None)
        if current:
            self.end_play(controller, *current)
        if package and gamelist.PACKAGE.match(package):
            self.sessions[key] = (package, time.monotonic())

    def end_play(self, controller, package, started):
        seconds = time.monotonic() - started
        api = controller.instance.api
        alive = controller.on
        known = controller.apps

        def look():
            # Only apps you installed count: the launcher, Settings and Google Play come with Android
            # The Apps page's list can predate a game installed since, so a game missing from it is looked up
            apps = known if known and package in known or not alive else controller.emulator.apps()
            apps = apps or []
            crashes = gamelist.crash_lines(controller.emulator.crash_log(), package) if alive else []
            return package in apps, crashes

        def noted(result):
            installed, crashes = result
            if not installed:
                return
            record = gamelist.record_play(package, api, seconds, crashes)
            if not (self.prefs["game_list"] and self.prefs["game_list_drafts"]) or record.get("offered") \
                    or not gamelist.worth_reporting(record) or self.offer.isVisible():
                return
            gamelist.mark(package, api, "offered")
            listed = gamelist.entry(package)
            name = listed["name"] if listed else app_name(package)
            self.offer.show_offer(f"游戏列表还没写 {name} 在 {gamelist.android_name(api)} 上运行得怎么样 要把你看到的加进去吗", "起草",
                                  lambda: self.share_to_game_list(api, package, name, record))

        self.run(look, noted, lambda _: None)

    def share_to_game_list(self, api, package, name, record=None):
        modal = Modal(self.dialog_parent(), "分享到游戏列表",
                      "生成一个条目 写上这个游戏在这里运行得怎么样 它的帧率和键位 提交到 GitHub 上的游戏列表 只分享你自己确认过的内容"
                      + (" Androidbox 已经填好了你玩的时候它看到的情况 不对的地方请修改"
                         if record else ""), width=520)
        title = QLineEdit(name)
        title.setMaxLength(gamelist.NAME_LIMIT)
        works = QComboBox()
        for value, words in gamelist.WORKS.items():
            works.addItem(words, value)
        notes = QLineEdit(gamelist.guess_notes(record) if record else "")
        notes.setMaxLength(gamelist.NOTES_LIMIT)
        notes.setPlaceholderText("值得一提的内容 需要改的设置 哪些功能不能用")
        if record:
            works.setCurrentIndex(works.findData(gamelist.guess_works(record)))
        # The instance it ran on can go in as a suggestion, when that is the one on this Android version
        here = self.active()
        suggestion = gamelist.suggestion_from(here.instance) if here and not here.instance.real \
            and here.instance.api == api else None
        suggest = QComboBox()
        suggest.addItem("不建议实例", None)
        if suggestion:
            words = gamelist.instance_summary({"instance": suggestion})
            suggest.addItem(f"建议使用 {here.instance.name} 的配置 {words}", suggestion)
        modal.add(label("名称", "Section"))
        modal.add(title)
        modal.add(label(f"在 {gamelist.android_name(api)} 上运行得怎么样", "Section"))
        modal.add(works)
        modal.add(label("备注", "Section"))
        modal.add(notes)
        if suggestion:
            modal.add(label("实例", "Section"))
            modal.add(suggest)
        modal.cancel()

        def made():
            entry = gamelist.entry_for(package, title.text() or name, works.currentData(), notes.text(),
                                       android=api, fps=profiles.game(package).get("fps", 0),
                                       instance=suggest.currentData())
            wrong = gamelist.problems(entry)
            if wrong:
                self.toast(wrong[0], "bad")
                return None
            return entry

        def finished():
            gamelist.mark(package, api, "done")
            if self.page == "gamelist":
                self.show_page("gamelist")

        def send():
            entry = made()
            if not entry:
                return False
            self.open_link(gamelist.propose_link(entry))
            finished()
            self.toast("已在 GitHub 打开填好的条目 在那里提交即可发起 pull request", "good")

        def save():
            entry = made()
            if not entry:
                return False
            file, _ = QFileDialog.getSaveFileName(self, "保存游戏列表条目",
                                                  self.folder_for("game_list", f"{package}.json"), LAYOUT_FILTER)
            if not file:
                return False
            self.remember_folder("game_list", file)
            Path(file).write_text(json.dumps(entry, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
            finished()
            done = Modal(self.dialog_parent(), "已保存",
                         f"{Path(file).name} 已准备好 通过 Pull Request 把它加到 GitHub 上的 games 文件夹 或者用 Add file 上传到那里 合并后所有人都能看到")
            done.cancel("关闭")
            done.action("打开 games 文件夹", lambda: self.open_link(gamelist.CONTRIBUTE))
            done.open()

        modal.action("保存文件…", save, kind="secondary")
        modal.action("在 GitHub 上提交", send)
        modal.open()

    def set_game_fps(self, controller, package, fps):
        profiles.set_game(package, fps=fps)
        if controller.package == package:
            controller.refresh_frame_rate()

    def stop_app(self, controller, package):
        def finished(ok):
            if ok:
                controller.running.discard(package)
                if self.page == "library" and self.active() is controller:
                    self.show_page("library")
            self.toast(f"已停止 {app_name(package)}" if ok else f"无法停止 {app_name(package)}",
                       "good" if ok else "bad")

        self.run(lambda: controller.emulator.force_stop(package), finished)

    def pick_apps(self, controller):
        files, _ = QFileDialog.getOpenFileNames(self, "安装应用", self.folder_for("apps"),
                                                "Android 应用 (*.apk *.apkm *.xapk *.apks);;所有文件 (*)")
        self.remember_folder("apps", files)
        if files:
            controller.open_files(files)

    def stop_all_apps(self, controller):
        packages = sorted(controller.running)

        def stop():
            return sum(1 for package in packages if controller.emulator.force_stop(package))

        def finished(count):
            controller.running.clear()
            if self.page == "library" and self.active() is controller:
                self.show_page("library")
            self.toast(f"已停止 {count} 个应用", "good")

        self.run(stop, finished)

    def clear_app_data(self, controller, package):
        def clear():
            def finished(ok):
                controller.running.discard(package)
                self.toast(f"已清除 {app_name(package)} 的数据" if ok else f"无法清除 {app_name(package)}",
                           "good" if ok else "bad")

            self.run(lambda: controller.emulator.clear_data(package), finished)

        confirm(self.dialog_parent(), f"清除 {app_name(package)} 的数据",
                "它在这个实例上的游戏存档 设置和登录信息都会被清除 应用本身保留",
                "清除数据", clear, danger=True)

    def uninstall_app(self, controller, package):
        def uninstall():
            def finished(ok):
                controller.apps = None
                if self.page == "library":
                    self.show_page("library")
                text = f"已移除 {app_name(package)}" if ok else f"无法移除 {package}"
                self.toast(text, "good" if ok else "bad")

            self.run(lambda: controller.emulator.uninstall(package), finished)

        confirm(self.dialog_parent(), f"卸载 {app_name(package)}", "它在这个实例上的数据也会一起删除",
                "卸载", uninstall, danger=True)

    def shortcut_for(self, controller, package=None):
        instance = controller.instance
        name = app_name(package) if package else instance.name
        title = re.sub(r'[\\/:*?"<>|]', "", f"{name}({instance.name})" if package else f"{name} (Androidbox)").strip()
        arguments = ["--instance", instance.id] + (["--launch", package, "--fullscreen"] if package else [])
        desktop = Path(QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DesktopLocation))
        text = f"在 Androidbox 中打开 {name}" if package else f"在 Androidbox 中启动 {instance.name}"
        self.run(lambda: system.shortcut(desktop / f"{title}{system.SHORTCUT_SUFFIX}", arguments, text),
                 lambda _: self.toast(f"已把 {title} 放到桌面", "good"),
                 lambda error: self.toast(f"无法创建快捷方式 {error}", "bad"))

    def find_instance(self, wanted):
        wanted = (wanted or "").lower()
        return next((controller for controller in self.controllers.values()
                     if wanted in (controller.instance.id.lower(), controller.instance.name.lower())), None)

    def handle_request(self, request):
        # A second Androidbox, or a desktop shortcut, asks this one to start an instance or open a game
        quiet = request.get("background")
        if request.get("start_all") or request.get("stop_all"):
            for each in list(self.controllers.values()):
                each.start() if request.get("start_all") else each.stop()
            return
        if request.get("group"):
            self.stop_group(request["group"]) if request.get("stop") else self.start_group(request["group"])
            return
        if isinstance(request.get("create"), dict):
            self.create_from_request(request["create"])
            return
        if not quiet:
            self.bring_back()
        controller = self.find_instance(request.get("instance")) or (self.active() if request.get("launch") else None)
        if request.get("instance") and not controller:
            self.toast(f"没有叫 {request['instance']} 的实例", "bad")
        if not controller:
            return
        if request.get("launch"):
            controller.launch(request["launch"])
        elif request.get("stop"):
            controller.stop()
        elif request.get("instance") and controller.state in ("off", "crashed"):
            controller.start()
        if not quiet:
            self.select(controller.instance.id)
            if request.get("fullscreen") and not self.isFullScreen():
                self.toggle_fullscreen()

    def create_from_request(self, wanted):
        # From `androidbox create` while the window is open: the window owns the instance list, so it makes it
        try:
            settings = instances.creation_settings(wanted)
        except (TypeError, ValueError) as error:
            self.toast(f"无法创建实例 {error}", "bad")
            return
        group = settings.pop("group", "")
        instance = self.create_instance(settings.pop("name"), select=False, **settings)
        if instance and group:
            self.set_group(self.controllers[instance.id], group)

    def setup_tray(self):
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        self.tray = QSystemTrayIcon(QIcon(str(paths.ICON)), self)
        self.tray.setToolTip("Androidbox")
        self.tray_menu = QMenu()
        self.tray_menu.aboutToShow.connect(self.fill_tray_menu)
        self.tray.setContextMenu(self.tray_menu)
        self.tray.activated.connect(lambda reason: reason in (QSystemTrayIcon.ActivationReason.Trigger,
                                                              QSystemTrayIcon.ActivationReason.DoubleClick)
                                    and self.bring_back())
        self.update_tray()

    def show_android_notification(self, controller, found):
        """An Android notification as a desktop one. Without a tray to show it from, it's a message in the window"""
        where = f" ({controller.instance.name})" if len(self.controllers) > 1 else ""
        title = found["app"] + where
        text = "\n".join(part for part in (found["title"], found["text"]) if part)
        if not self.tray:
            self.toast(f"{title}: {text}")
            return
        self.update_tray()
        self.tray.showMessage(title, text, QSystemTrayIcon.MessageIcon.NoIcon, 8000)

    def tray_active(self):
        return bool(self.tray and self.tray.isVisible())

    def update_tray(self):
        if self.tray:
            # The tray icon is also what shows desktop notifications, so it's there while any instance sends them
            notifying = any(c.instance.helper_notifications for c in self.controllers.values())
            self.tray.setVisible(self.prefs["close_to_tray"] or self.background or notifying)

    def fill_tray_menu(self):
        menu = self.tray_menu
        menu.clear()
        menu.addAction("打开 Androidbox", self.bring_back)
        menu.addSeparator()
        for controller in self.controllers.values():
            verb = "停止" if controller.state not in ("off", "crashed") else "启动"
            menu.addAction(f"{verb} {controller.instance.name}", lambda c=controller: self.toggle_controller(c))
        menu.addSeparator()
        menu.addAction("退出 Androidbox", self.quit_app)

    def toggle_controller(self, controller):
        if controller.state in ("off", "crashed"):
            controller.start()
        else:
            controller.stop()

    def set_relaxed(self, relaxed):
        # Hidden in the tray, the status checks slow right down; coming back catches up at once
        Controller.relaxed = relaxed
        if not relaxed:
            for controller in self.controllers.values():
                controller.nudge()

    def bring_back(self):
        self.set_relaxed(False)
        self.boss_hidden = False
        if self.isMinimized():
            self.showNormal()
        self.show()
        for popout in self.hidden_popouts:
            popout.show()
        self.hidden_popouts = []
        native.raise_window(self.winId())
        self.raise_()
        self.activateWindow()
        if self.pending_update:
            QTimer.singleShot(600, self.offer_update)

    def remember_geometry(self):
        # Full screen is left with F11 and never comes back on its own at the next start
        if self.isVisible() and not self.isFullScreen() and not self.isMinimized():
            self.set_pref("window_geometry", self.saveGeometry().toBase64().data().decode())

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() != QEvent.Type.WindowStateChange or not self.isVisible():
            return
        # Minimised is like the tray: nobody is looking, unless a game is still up in its own window
        if self.isMinimized():
            if not any(popout.isVisible() and not popout.isMinimized() for popout in self.popouts.values()):
                self.set_relaxed(True)
        elif Controller.relaxed:
            self.set_relaxed(False)
            self.update_live()

    def unseen(self):
        return not self.isVisible() or self.isMinimized()

    def hide_to_tray(self):
        self.remember_geometry()
        self.hidden_popouts = [popout for popout in self.popouts.values() if popout.isVisible()]
        for popout in self.hidden_popouts:
            popout.hide()
        self.hide()
        self.set_relaxed(True)

    def update_hotkeys(self, announce=False):
        wanted, labels = {}, {}
        if self.prefs["boss_key"]:
            wanted[self.prefs["boss_key"]] = self.boss
            labels[self.prefs["boss_key"]] = "Androidbox 隐藏所有窗口(老板键)"
        for macro in macros.load():
            if macro.get("global") and macro.get("hotkey") and macro["hotkey"] not in wanted:
                wanted[macro["hotkey"]] = lambda text=macro["hotkey"]: self.global_macro(text)
                labels[macro["hotkey"]] = f"Androidbox 宏 {macro.get('name') or macro['hotkey']}"
        # The answer can take a while on Linux, where the desktop may ask the user first
        self.announce_hotkeys = self.announce_hotkeys or announce
        self.hotkeys.set(wanted, labels)

    def hotkeys_answered(self, refused, why):
        announce, self.announce_hotkeys = self.announce_hotkeys, False
        if not refused or not announce:
            return
        keys = ", ".join(refused)
        if why == UNSUPPORTED:
            self.toast("这个桌面不允许程序在别的程序在前台时监听快捷键 把你自己加入 input 组就可以 sudo usermod -aG input $USER 然后重新登录", "bad")
        elif why == DECLINED:
            self.toast(f"桌面没有把 {keys} 给 Androidbox 你可以在桌面的快捷键设置里允许", "bad")
        elif native.WINDOWS:
            self.toast(f"Windows 不让 Androidbox 使用 {keys} 请用 Ctrl Alt Shift 或 Win 加一个键 并且没被别的程序占用", "bad")
        else:
            self.toast(f"Androidbox 无法使用 {keys} 请用 Ctrl Alt Shift 或 Super 加一个键 并且没被别的程序占用", "bad")

    def set_boss_key(self, text):
        self.set_pref("boss_key", text)
        self.update_hotkeys(announce=True)

    def global_macro(self, text):
        focused = QApplication.focusWidget()
        if self.hotkeys.passive and isinstance(focused, PhoneView) and focused.bridge:
            # The key reached the phone in front too, which runs the macro itself
            return
        live = [self.active(), *self.controllers.values()]
        target = next((controller for controller in live if controller and controller.bridge), None)
        if target:
            target.trigger_macro(text)

    def boss(self):
        quiet = not self.boss_hidden
        for controller in self.controllers.values():
            controller.hush(quiet)
        if quiet:
            self.boss_hidden = True
            self.hide_to_tray()
        else:
            self.bring_back()

    def apply_always_on_top(self):
        on = self.prefs["always_on_top"]
        for window in (self, *self.popouts.values()):
            if bool(window.windowFlags() & Qt.WindowType.WindowStaysOnTopHint) != on:
                shown = window.isVisible()
                window.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, on)
                if shown:
                    window.show()

    def set_start_with_windows(self, enabled):
        try:
            system.start_with_windows(enabled)
        except OSError as error:
            self.toast(f"{system.SIGN_IN_NAME}不允许这样做 {error}", "bad")
            return
        self.toast("登录系统时 Androidbox 会在托盘中打开" if enabled else f"Androidbox 不再随 {system.SIGN_IN_NAME} 启动")

    def move_files(self):
        if any(controller.state not in ("off", "crashed") for controller in self.controllers.values()):
            self.toast("请先停止所有 Android", "bad")
            return
        folder = QFileDialog.getExistingDirectory(self, "选择 Androidbox 存放文件的位置",
                                                  str(paths.HOME.parent))
        if not folder:
            return
        target = relocate.target_for(folder)
        confirm(self.dialog_parent(), "移动 Androidbox 的文件",
                f"所有内容会移动到 {target} 可能需要几分钟 完成后 Androidbox 会重启 旧副本在重启后删除", "移动", lambda: self.start_move(folder))

    def start_move(self, folder):
        progress = Progress(self.dialog_parent(), "正在移动文件", "正在把 Android 的文件复制到新位置")

        def moved(target):
            progress.close_modal()
            modal = Modal(self.dialog_parent(), "文件已移动", f"Androidbox 现在把文件存放在 {target} 需要重启才能使用", dismissable=False)
            modal.action("重启 Androidbox", self.restart)
            modal.open()

        self.run(lambda: relocate.move(folder, self.byte_progress(progress)), moved,
                 lambda error: progress.done("无法移动文件", str(error)))

    def restart(self):
        # Once only: a second helper would start a second copy of Androidbox
        if self.closing:
            return
        system.restart()
        self.quit_app()


    def toggle_fullscreen(self):
        chrome = (self.sidebar, self.header, self.screen.tools)
        if self.isFullScreen():
            for part in chrome:
                part.show()
            self.screen.set_edge_to_edge(False)
            if self.was_maximized:
                self.showMaximized()
            else:
                self.showNormal()
            return
        if not self.active():
            return
        self.show_page("screen")
        self.was_maximized = self.isMaximized()
        for part in chrome:
            part.hide()
        self.screen.set_edge_to_edge(True)
        self.showFullScreen()
        self.toast("按 F11 退出全屏")

    def closeEvent(self, event):
        event.ignore()
        if self.prefs["close_to_tray"] and self.tray_active() and not self.closing:
            self.hide_to_tray()
            if not self.told_about_tray:
                self.told_about_tray = True
                self.tray.showMessage("Androidbox 仍在运行", "可以从托盘图标重新打开 要关闭 Android 请从托盘退出", QSystemTrayIcon.MessageIcon.Information, 5000)
            return
        self.quit_app()

    def quit_app(self, patience=90, progress=None):
        if self.closing:
            return
        self.closing = True
        self.remember_geometry()
        # A watchdog thread, not a Qt timer: it still fires if the UI thread or the event loop is stuck
        watchdog = threading.Timer(patience + 5, os._exit, (0,))
        watchdog.daemon = True
        watchdog.start()
        self.hotkeys.set({})
        self.remote.stop()
        if self.tray:
            self.tray.hide()
        for popout in list(self.popouts.values()):
            popout.close()
        running = [c for c in self.controllers.values() if c.state not in ("off", "crashed")]
        if not running:
            QApplication.quit()
            return
        if not progress:
            self.hide()
        remaining = [len(running)]

        def stopped():
            remaining[0] -= 1
            if remaining[0] == 0:
                QApplication.quit()

        for controller in running:
            controller.stop(then=stopped)
        QTimer.singleShot(patience * 1000, QApplication.quit)
