from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import QComboBox, QFileDialog, QLineEdit

from .files import FileBrowser
from .widgets import Modal, label, row

PLACES = {
    "纽约": (40.7128, -74.0060),
    "旧金山": (37.7749, -122.4194),
    "多伦多": (43.6532, -79.3832),
    "伦敦": (51.5074, -0.1278),
    "巴黎": (48.8566, 2.3522),
    "柏林": (52.5200, 13.4050),
    "东京": (35.6762, 139.6503),
    "首尔": (37.5665, 126.9780),
    "悉尼": (-33.8688, 151.2093),
    "圣保罗": (-23.5505, -46.6333),
}


class ScreenActions:
    popped = False

    def install_shortcuts(self):
        for keys, action in (("F11", self.toggle_fullscreen), ("Ctrl+Shift+S", self.screenshot),
                             ("Ctrl+Shift+R", self.toggle_video), ("Ctrl+Shift+K", self.toggle_game_controls),
                             ("Ctrl+Shift+E", self.edit_controls), ("Ctrl+Shift+M", self.toggle_macro),
                             ("Ctrl+Shift+O", self.rotate), ("Ctrl+Shift+W", self.toggle_popout),
                             ("Ctrl+K", self.open_palette), ("Ctrl+I", self.toggle_inspector)):
            QShortcut(QKeySequence(keys), self, action)

    def live(self):
        controller = self.active()
        return controller if controller and controller.on else None

    def refresh_tools(self):
        self.screen.tools.refresh(self.active(), self.prefs, self.screen.phone.editing)
        self.screen.refresh_inspector(self.active())

    def volume_up(self):
        if self.live():
            self.live().change_volume("AudioVolumeUp")

    def volume_down(self):
        if self.live():
            self.live().change_volume("AudioVolumeDown")

    def show_volume(self):
        if self.live():
            self.live().refresh_volume(announce=True)

    def toggle_inspector(self):
        self.set_pref("inspector", not self.prefs["inspector"])

    def send_key(self, key):
        if self.live():
            self.live().key(key)

    def rotate(self):
        if self.live():
            self.live().rotate()

    def shake(self):
        if self.live():
            self.live().shake()
            self.toast("正在摇一摇设备")

    def screenshot(self):
        if self.live():
            self.live().screenshot()

    def toggle_video(self):
        if self.active():
            self.active().toggle_video()
        self.refresh_tools()

    def toggle_macro(self):
        if self.live():
            self.live().toggle_macro()
        self.refresh_tools()

    def record_macro(self):
        if not self.live():
            self.toast("请先启动 Android")
            return
        self.show_screen()
        if not self.live().recording_macro:
            self.live().toggle_macro()
        self.refresh_tools()

    def toggle_eco(self):
        controller = self.active()
        if controller:
            controller.set_eco(not controller.instance.eco)
            self.toast("节能模式已开启：更少的帧，更低的 CPU 占用" if controller.instance.eco else "节能模式已关闭")
        self.refresh_tools()

    def toggle_sync(self):
        self.set_pref("sync_input", not self.prefs["sync_input"])
        self.toast("输入现在会同步到所有正在运行的实例" if self.prefs["sync_input"] else "同步输入已关闭")

    def toggle_mute(self):
        controller = self.active()
        if controller:
            controller.set_muted(not controller.instance.muted)
            self.toast(f"{controller.instance.name} 已静音" if controller.instance.muted else "声音已恢复")
        self.refresh_tools()

    def toggle_pin(self):
        self.set_pref("always_on_top", not self.prefs["always_on_top"])
        self.toast("Androidbox 已置顶" if self.prefs["always_on_top"] else "Androidbox 已取消置顶")

    def pull_files(self):
        controller = self.live()
        if controller:
            FileBrowser(self.dialog_parent(), controller, self.toast).open()
        else:
            self.toast("请先启动 Android")

    def check_now(self):
        self.check_for_updates(manual=True)

    def toggle_game_controls(self):
        self.set_pref("game_controls", not self.prefs["game_controls"])
        self.toast("游戏键位已开启" if self.prefs["game_controls"] else "游戏键位已关闭")

    def edit_controls(self):
        self.show_screen()
        phone = self.screen.phone
        if phone.editing:
            phone.finish_editing()
        else:
            phone.start_editing()
        self.refresh_tools()

    def choose_apps(self):
        files, _ = QFileDialog.getOpenFileNames(self, "安装应用", "",
                                                "Android 应用 (*.apk *.apks *.xapk *.apkm);;所有文件 (*.*)")
        if files and self.active():
            self.active().open_files(files)

    def choose_files(self):
        files, _ = QFileDialog.getOpenFileNames(self, "添加文件到 Android", "", "所有文件 (*.*)")
        if files and self.active():
            self.active().open_files(files)

    def choose_location(self):
        controller = self.live()
        if not controller:
            return
        modal = Modal(self.dialog_parent(), "设置位置", "应用会把这里当作设备的 GPS 位置。")
        place = QComboBox()
        place.addItem("自定义", None)
        for name, spot in PLACES.items():
            place.addItem(name, spot)
        latitude = QLineEdit("40.7128")
        longitude = QLineEdit("-74.0060")

        def pick_place():
            spot = place.currentData()
            if spot:
                latitude.setText(str(spot[0]))
                longitude.setText(str(spot[1]))

        def apply():
            try:
                lat, lng = float(latitude.text()), float(longitude.text())
            except ValueError:
                self.toast("请输入数字，比如 40.7128 和 -74.0060", "bad")
                return False
            if not (-90 <= lat <= 90 and -180 <= lng <= 180):
                self.toast("这个位置超出了地图范围", "bad")
                return False
            controller.locate(lat, lng)

        place.currentIndexChanged.connect(pick_place)
        modal.add(label("地点", "Section"))
        modal.add(place)
        modal.add(label("纬度和经度", "Section"))
        modal.add(row(latitude, longitude))
        modal.cancel()
        modal.action("设置位置", apply)
        modal.open()
