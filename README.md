> **简体中文汉化版**
>
> 这是 [Wolklaw/Androidbox](https://github.com/Wolklaw/Androidbox) 的非官方简体中文汉化版：界面、提示、诊断信息和安装程序都已译成中文，功能与原版相同。
> 安装包在本仓库的 [Releases](https://github.com/eddielee214/AndroidBox-zh/releases/latest)，程序内的“检查更新”也只从这里获取，不会被升级回英文版。游戏兼容性列表仍读取原项目的数据。
> 汉化相关的问题请不要报给原作者。下面是原版英文说明。

<p align="center">
  <img src="docs/banner.png" alt="Androidbox: Android on your PC. No ads." width="720">
</p>

<p align="center">
  <b>An ad-free Android emulator for Windows and Linux.</b><br>
  Google Play, game controls, multiple instances, and nothing trying to sell you anything.
</p>

<p align="center">
  <a href="https://github.com/Wolklaw/Androidbox/releases/latest"><img alt="Latest release"
     src="https://img.shields.io/github/v/release/Wolklaw/Androidbox?label=release"></a>
  <a href="https://github.com/Wolklaw/Androidbox/releases"><img alt="Downloads"
     src="https://img.shields.io/github/downloads/Wolklaw/Androidbox/total"></a>
  <a href="LICENSE"><img alt="License" src="https://img.shields.io/github/license/Wolklaw/Androidbox"></a>
  <a href="https://github.com/Wolklaw/Androidbox/stargazers"><img alt="Stars"
     src="https://img.shields.io/github/stars/Wolklaw/Androidbox"></a>
</p>

<p align="center">
  <a href="https://github.com/Wolklaw/Androidbox/releases/latest"><b>Download for Windows</b></a> ·
  <a href="#on-linux"><b>Install on Linux</b></a><br>
  Windows 10 or 11 · SparkOS, Fedora 45, Ubuntu 26.04 · free · MIT license
</p>

<p align="center">
  <a href="#features">Features</a> ·
  <a href="#how-it-works">How it works</a> ·
  <a href="#using-it">Using it</a> ·
  <a href="#tips">Tips</a> ·
  <a href="#faq">FAQ</a> ·
  <a href="#building">Build it yourself</a>
</p>

---

Androidbox runs **Google's official Android Emulator**, the same engine inside Android Studio, on your
graphics card, and shows Android in one clean window. There are no ads, no accounts to create, no
bundled apps and no telemetry. Everything it needs downloads from Google, or from a mirror you choose, and everything it
stores stays in one folder you can delete.

> Nothing to install beyond what Google ships, nothing bundled, and because it can't be rooted, banking
> apps and games with root detection just work.

<p align="center"><img src="docs/screen.png" alt="Androidbox running Android 16, with the inspector open beside the screen" width="820"></p>

## Why Androidbox

Looking for an ad-free alternative to BlueStacks, LDPlayer, Nox or MuMu for playing mobile games and running
apps on a Windows or Linux PC? Here is exactly what Androidbox does, and where you can check each point yourself.

| | Androidbox | Where to check |
|---|---|---|
| Ads and promoted apps | None | The source is in this repository |
| Account | None for Androidbox itself. Google Play asks for your Google account, as on any Android phone | Nothing in the app asks for one |
| Servers it contacts | `dl.google.com` for Android downloads, GitHub to look for updates, read the game list and download scrcpy's server when you connect a phone, Mozilla only when you install Firefox from the app, and any download mirror you add yourself | Search the source for web addresses |
| Android engine | Google's official Android Emulator, the one inside Android Studio | [How it works](#how-it-works) |
| Google Play | The real Play Store, on Android 16 and 11 | [Android 16 with Google Play](#android-16-with-google-play) |
| Source code | Open, MIT license | [LICENSE](LICENSE) |
| Cost | Free | |

Other emulators publish their own privacy policies, so you can compare:
[BlueStacks](https://www.bluestacks.com/terms-and-privacy.html),
[LDPlayer](https://ldplayer.net/other/privacy_policy.html),
[Nox](https://www.bignox.com/privacy-policy) and
[MuMu](https://www.mumuplayer.com/privacy-policy.html).

It's aimed at playing mobile games and running apps on a PC: key mapping and controller support, macros,
several Androids at once, and an experimental Android 4.1 image for OUYA and GameStick games.

## Getting started

On Linux? Go to [On Linux](#on-linux).

**You need:**
- Windows 10 or 11, 64-bit
- **Windows Hypervisor Platform** turned on. Androidbox tells you if it's off and opens the right
  settings page
- A graphics card with current drivers
- About 4 GB of disk space for Android, plus up to 10 GB per instance

**Then:**
1. Download `Androidbox-Setup-<version>.exe` from the
   [latest release](https://github.com/Wolklaw/Androidbox/releases/latest).
2. Run it. The installer is code-signed, but Windows SmartScreen may still warn you about a new file.
   Choose **More info**, then **Run anyway**.
3. Follow the setup wizard. It installs Androidbox in `Program Files` for everyone on the PC and asks
   Windows for permission once. No admin rights? Choose **Install for me only** on the first page and it
   installs in your own folder instead. If Windows Hypervisor Platform is off, the wizard offers to turn
   it on for you.
4. Open Androidbox and choose **Download and install**. This happens once.
5. Press **Start Android**.

Closing Androidbox saves and shuts down every running Android, unless you choose to keep it running in
the tray. Androidbox keeps itself up to date (see [Updates](#updates)), and you can also run a newer
installer over the old one. Your instances and settings stay where they are, and an older per-user install
is replaced.

### On Linux

Androidbox runs natively on Linux: the same app, with Google's Linux build of the Android Emulator underneath,
no Wine and no Waydroid.

| Distribution | Status |
|---|---|
| [SparkOS](https://github.com/Wolklaw/sparkos) | Works. Android has been run on it by hand, on the PC Androidbox is developed on |
| Fedora 45 | Should work. CI installs it and starts it on every change ([linux.yml](.github/workflows/linux.yml)), but no Android has been run on it by hand |
| Ubuntu 26.04 | Should work. CI runs the tests, installs it and starts it on every change, but no Android has been run on it by hand |

Other distributions aren't supported. If you try one, please report what you find.

**You need:** one of the systems above on a 64-bit x86 PC, Python 3.10 to 3.14, **KVM** (turn on SVM or
VT-x in the BIOS; `/dev/kvm` must exist and be usable by your user, which is the default on current desktops), and
the same disk space as on Windows. There is no package or installer file yet: one script installs it from the
source of a release.

**On SparkOS**, everything Androidbox needs is already in the system:

1. Download `Androidbox-<version>-linux.tar.gz` from the [latest release](https://github.com/Wolklaw/Androidbox/releases/latest)
   and unpack it.
2. In a terminal, in the unpacked folder, run:
   ```bash
   bash packaging/linux/install.sh --user
   ```
3. Open **Androidbox** from the app menu (or run `androidbox`), choose **Download and install**, then
   **Start Android**.

**On Fedora**, run it with `sudo` and `--deps`: the script installs the libraries it needs with `dnf` (and
`python3.13` if the default Python is newer than 3.14), then installs Androidbox for every user under `/usr`:

```bash
git clone https://github.com/Wolklaw/Androidbox.git
cd Androidbox
sudo bash packaging/linux/install.sh --deps
androidbox
```

**On Ubuntu**, install `python3-venv libsdl2-2.0-0 libxcb-cursor0 libxkbcommon-x11-0 libegl1 libnss3
libpulse0` first, then run `bash packaging/linux/install.sh --user` in the downloaded folder.

**To update**, let Androidbox do it: a copy installed with the script downloads new releases and installs them
itself, the same as on Windows (see [Updates](#updates)). An install for every user under `/usr` asks for your
password first. On SparkOS, where `/usr` is read-only, a copy installed there comes with the system and is updated
with it; a `--user` copy updates itself. You can also run the script again from a newer release.
`bash packaging/linux/install.sh --uninstall` (with `--user` if you installed it that way, or with `sudo` if not)
removes it, and your Androids stay in `~/.local/share/Androidbox`.

What is different from Windows:
- **Global shortcuts and the boss key** go through the desktop's GlobalShortcuts portal (KDE Plasma, GNOME 48 and
  later, Hyprland and others), which may ask you to confirm them. In an X11 session they work without asking. On
  other Wayland desktops they need your user in the `input` group (`sudo usermod -aG input $USER`, then sign in
  again), and then the key also still reaches the program in front. Androidbox tells you when a shortcut can't be
  set. Shortcuts inside Androidbox's own windows always work.
- **Eco mode** lowers the emulator's share of the processor through systemd, so turning it off gives the share
  back without restarting the instance. Without a systemd user session it falls back to a lower priority that
  stays until the instance restarts.
- **Desktop shortcuts** are `.desktop` files, and *Start when you sign in* adds one to `~/.config/autostart`.
- Controllers work through SDL (install `SDL2` if it's missing).

## Features

### Android 16 with Google Play

Runs on your GPU at 60, 90, 120, 144 or 240 FPS, with ARM apps and games supported. For older games
that only ship 32-bit ARM code, create an instance with **Android 11**, which runs both 32-bit and
64-bit ARM apps.

Each instance has its own hardware, set in its Settings:

- **Processor and memory** up to what your PC has, and new instances start with a sensible share of it.
- **Display** from six presets, or any size from 320 to 3840 pixels with your own density.
- **Storage** of 16, 32, 64 or 128 GB, which only takes the space Android actually uses. Big games need
  64 GB or more.
- **Graphics**: your graphics card, Automatic, or Software when a GPU crashes the emulator.

### Game controls

Saved separately for every game:

| Control | What it does |
|---|---|
| Tap | A key or controller button taps a spot on the screen |
| Joystick | WASD (rebindable), the D-pad or the left stick moves |
| Aim | Shooter mode: press its key (F1) and the mouse turns the camera. The right stick aims too |
| Look | Free look: the mouse turns the camera only while you hold its key (Alt) |
| Fire and Scope | The left and right mouse buttons while aiming |
| Skill | MOBA casting: hold the key, point with the mouse, release to cast |
| Turbo | Hold the key to tap the same spot rapidly |
| Hold | Press once to hold a spot down and again to let go, for sprint and auto-run |
| Swipe | One key performs a drag along an arrow you place, for dodges and lane changes |
| Tilt | Keys, or the left stick, tip the device like a steering wheel, for racing games |
| Macro | One key plays a macro you recorded, and stops it if you press it again |
| Zoom | Ctrl and the mouse wheel pinch in and out, with no setup |

**Starter layouts** give a game a head start: Shooter, MOBA, Racing, Action platformer and Endless runner
place the usual controls, and you move each one onto the game's real button. Layouts export to a file, so
you can share them or move them to another instance or PC.

<p align="center"><img src="docs/controls.png" alt="Placing game controls on the screen" width="820"></p>

### Controllers

Xbox, PlayStation and Switch Pro controllers, 8BitDo pads and most other gamepads work straight away,
wired or over Bluetooth. Bind their buttons and triggers like keys. Plug in two and both work at once,
which is handy for couch co-op. Without game controls they navigate Android: A is Enter, B is Back,
Start is Home.

### Macros

Record taps, swipes and key presses once, then play them back at half, normal, double or four times
the speed. Repeat a macro a set number of times or until you stop it, with a wait of your choice between
rounds, which suits idle and farming games. **Edit steps** shows each tap, swipe, hold and key press so
you can change how long it waits or remove it. Give a macro a hotkey, and turn on **Works in any
program** to fire it while another program has the keyboard.

**Smart steps** let a macro react to the screen instead of guessing. In **Edit steps**, choose **Add after** on
any step (or **Add a smart step at the start**) and pick one of five:

- **Wait until the marked area looks the way it does now.** Drag a box over something that only appears when
  the game is ready, such as a button or a title. The macro carries on once that part of the screen matches
  again. **Check now** on the step tells you whether it matches at this moment.
- **Wait until the screen stops changing.** Good for loading screens, with nothing to mark.
- **If the marked area looks the way it does now, do the next steps.** Wraps the steps you choose in an If and
  an End if, and skips them when the area doesn't match. Good for "tap Collect only if the button is showing".
- **Repeat the next steps until the marked area looks the way it does now.** Runs them again until it does,
  up to a limit you set.
- **Tap the marked picture wherever it shows up.** Drag a small box around a button or icon. The macro
  searches the whole screen for it, waits for it if it isn't there yet, and taps its middle. It suits buttons
  that move, such as a Collect or Skip button that appears in a different place each time.

Waits, repeats and picture searches have a limit, after which the macro stops with a message or carries on
anyway. **Settings** on a step changes how strict the match is and what happens at the limit, and removing one
end of an If or a Repeat removes the other too. Smart steps compare colours, so they don't read text, and a box
that is nearly one flat colour is refused because it would match almost anywhere. A picture is found at its
original size, so it won't match if the game is shown at a different resolution.

If the instance is in a group, **Play on** *group* plays the macro on every instance in that group at once. An
instance that is off, still starting or set to a different display size than the macro was recorded on is skipped,
and the message says which ones and why.

### Profiles and sync

A profile keeps your game control layouts, macros, instance presets and preferences together. Make one
for yourself, one for streaming, one for the family PC, and switch from the menu at the top right.

- Save an instance's hardware as a **preset** and start new instances from it.
- Profiles export to a single file.
- Profiles **sync between PCs** through any folder that OneDrive, Dropbox, Google Drive or Syncthing
  already keeps up to date. Pick the folder once on each PC and your layouts, macros and presets follow
  you. There is no server and no login, and Androidbox uploads nothing itself.

### Find anything, stay in the game

- **Search everything**: press `Ctrl+K` for one search box over pages, instances, actions, settings, saved
  states and macros. Type a few letters, use the arrow keys and press Enter. "proxy" takes you straight to
  the proxy setting, "screenshot" takes one.
- **Inspector**: a panel beside the running screen with saved states, keeping a game running, the daily
  start and stop times, network conditions and your macros, so you don't leave the game to change them.
  `Ctrl+I` hides and shows it, and it steps aside by itself when the window is narrow.
- **Instances in the sidebar**: each one is a card with a live picture of its screen and its processor and
  memory use, and an instance's pages (Screen, Game controls, Macros, Apps, Settings) are tabs across the
  top. Hover a card and a small button starts or stops it without opening it. There may be a few Easter eggs, too. Try the logo, the Konami code on All instances, or odd things in
  the search.
- **A shorter toolbar**: the tools you use all the time sit in a dock under the screen, in groups. Everything else,
  volume, installing apps, files, location, shake, eco mode, sync, mute and keeping Androidbox on top, is
  under the **...** button, with its name.
- **Settings search**: a box and a row of section buttons at the top of Settings narrow the page as you
  type or jump to a section.
- **Glitch theme**: Settings has a **Theme** choice. Classic stays the default. Glitch matches
  [wolklaw.dev](https://wolklaw.dev): deep indigo and mint, sharp corners, and a magenta and cyan split
  that tears for a third of a second every few seconds. The scanlines stay off the Android screen, and
  nothing moves if Windows' animation effects are off. The theme changes straight away, with no restart.

### Several Androids at once

Every instance has its own apps, accounts and settings. **All instances** shows each one as a card with a
live picture of its screen and its processor and memory use. Create, clone, back up to a single file,
restore, start them all at once, open any instance in its own window, tile them side by side, and
mirror your input to all of them at the same time.

### Your own phone

**Connect your phone** on the **All instances** page adds a real Android phone as an instance. Its screen
shows in Androidbox, and you use it with the same mouse, keyboard, keymaps, controller, macros, shared
clipboard, screenshots and recordings as the emulator. Turn on USB debugging in the phone's Developer
options and plug it in, or use Wireless debugging and type the address the phone shows (and, the first
time, the pairing code); Androidbox finds the phone again on Wi-Fi even if its address or port changes.
The phone's sound plays on the PC while it's connected (Android 11 and newer), and muting the instance
silences it there. The volume keys change the PC's volume while the sound plays there, since the phone's own
volume doesn't reach it. A phone that can't share its sound (some Samsungs on Android 12) keeps it.

Turn on **Run games on a separate screen** in the phone's Settings to move the open game onto a virtual
display of its own inside Androidbox, leaving the phone's own screen free for other things. Screenshots,
recordings and keymaps follow the separate screen, and sound plays on both. Stopping the instance only
stops showing the phone; the phone stays on, and removing it from Androidbox touches nothing on it.

This uses [scrcpy](https://github.com/Genymobile/scrcpy)'s server, which Androidbox downloads from
GitHub the first time, checks against a fixed checksum, and copies to the phone while it's connected.
Setting the GPS position, shaking, saved states and the emulator's hardware settings don't apply to a
real phone.

### Apps and games

The **Apps** page lists what's installed on an instance. Open a game, give it its own frame rate that
applies while it's in front, uninstall it, or put a shortcut to it on your desktop. A shortcut starts the
instance if it's off and opens that game, even when Androidbox is already running, in full screen.

Those shortcuts just pass command-line arguments, which is also how a frontend like LaunchBox can launch
a game: point it at `Androidbox.exe` with `--instance <name or id> --launch <package> --fullscreen`.
`--background` starts the instance without raising the Androidbox window (handy for autostart), and
leaving out `--launch` just opens or switches to that instance.
`--stop <name or id>` shuts one instance down, and `--start-all` and `--stop-all` start or stop every instance.

The Apps page also shows how much memory each running app uses.

### The Androidbox helper

An optional small app you install from an instance's **Settings**, under **Androidbox helper**. It lets
Androidbox type Persian, Arabic, Chinese, emoji and any other text that Android's own typing command can't,
from the window and for Claude Code. It can also show that instance's Android notifications as notifications on
your PC: turn on **Show Android notifications on this PC** in the same card. Ongoing and silent notifications
are left out. The helper has no internet permission and needs Android 4.3 or newer. Its source is in
[`helper/`](helper), and **Remove** takes it off again.

### Game list

The [game list](games) says how well games run on Androidbox, on which Android version, and can hold a frame
rate and controls layout to start from. Open **Game list** in the sidebar to search every game on it, filter by
how well they run, and open one or find it on Google Play. The **Apps** page shows what the list says next to
each game you have installed.

An entry can suggest an instance for its game, such as a tablet on Android 11 with 4 cores. **New instance for
it** makes one with those settings, with fewer cores or less memory if your PC doesn't have that much to spare.

When you open a game that's on the list and you haven't set it up yourself, Androidbox offers its setup once, at
the bottom of the window. **Use setup** on the Game list page, or in the game's **⋯** menu on the Apps page, does
the same at any time. Nothing is changed without you choosing it.

The list is read from this repository at most once a day and kept for offline use, and nothing is sent back. Turn
it off under **All instances → Everywhere → Game list**. To add a game you've checked, choose **Share to the game
list…** in its **⋯** menu and **Send on GitHub**, which opens GitHub with the file filled in for a pull request,
or [open a game report](https://github.com/Wolklaw/Androidbox/issues/new?template=game_report.yml).
[How to add a game](games#readme).

To have Androidbox do most of that for you, turn on **All instances → Everywhere → Draft game list entries as I
play**. It is off unless you turn it on. Androidbox then notes, on your PC only, how long each game you installed
is in front and whether Android closes it with a crash. After about 10 minutes with a game the list doesn't cover
on your Android version, it offers the game's entry filled in from what it saw, and keeps it on the Game list page
until you send, save or dismiss it. Nothing is sent unless you choose **Send on GitHub**.

### Saved states

Save an instance exactly as it is, with its apps, its data and what's on screen, then come back to that
moment any time. Handy before a boss fight, before trying a risky setting, or to keep a clean install to
return to. Saving takes a few seconds, loading even less. Find it in an instance's Settings under **Saved
states**.

Separately, **Quick Boot** saves Android's state each time an instance stops and carries on from there next
time, which is why it starts in seconds. On a busy instance that state can grow heavy and slow things down,
so you can turn Quick Boot off in the instance's Settings: every start is then a full boot and nothing is
saved on close. Saved states you made yourself keep working either way. **Restart Android**, under
Troubleshooting in Settings or `Ctrl+K`, is a full restart that skips Quick Boot, like turning a phone
off and on.

### Automation

In an instance's Settings, **Automation** can keep a game running, opening it again whenever it closes or
crashes, which suits idle and farming games. It can also start and stop the instance at the same time
every day. Androidbox has to be open for either to work, and the tray counts.

Give instances the same **Group** there, and the **Groups** menu on **All instances** starts or stops
them together. **Processor limit**, under Performance, caps how much of your PC's processor an instance
may use, so several running at once leave room for everything else. It applies right away, while the
instance runs. Memory is already capped by the instance's **Memory** setting.

### The androidbox command

`androidbox` runs your instances from a terminal or a script, with or without the window open. The
Windows installer puts it on your PATH (open a new terminal after installing), and on Linux `install.sh`
does the same.

```
androidbox list                                  every instance and whether it's on (--json for scripts)
androidbox start Pixel                           start it and wait until Android is up
androidbox start --group Farm                    every instance in a group; --all for all of them
androidbox stop --all                            stop, saving their state
androidbox install Pixel game.apk                .apk, .apks, .xapk and .apkm
androidbox launch Pixel com.example.game
androidbox shell Pixel getprop ro.build.version.release
androidbox screenshot Pixel shot.png
androidbox record Pixel 30 clip.webm             up to 180 seconds
androidbox macro play Pixel Daily --times 5 --report out
androidbox macro play --group Farm Daily         on every instance in the group at once
androidbox create "Farm 3" --android 11 --group Farm
androidbox setup --android 16                    download the emulator and Android 16
```

When the window is open, `start` and `stop` go through it, so the instance shows up there as usual.
`macro play` with `--report` saves a screenshot after each run, any crashes Android logged during it,
and `report.json` plus `report.html` with the results. Add `--video` to record each run too, up to 180
seconds each, shown in the report next to its screenshot. With `--group`, each instance gets its own folder in
the report folder.

`create` takes `--display`, `--disk`, `--cores`, `--ram` and `--gpu` too. Left out, they are what the window would
pick for this PC. `setup` downloads what an Android version needs, so a fresh PC or CI runner needs no window:
it shows the licences first and only installs once you run it again with `--accept-license`. `list`, `apps`,
`groups`, `macro list` and `create` take `--json` for scripts. `androidbox COMMAND --help` lists each command's
options. Commands exit with 1 when something fails, with the reason on stderr.

### Remote play

Off by default. Turn on **Remote play** on the All instances page to open your running instances in a browser
on another device on your network, such as a phone or tablet. **Link…** shows the link and a QR code to scan.
The page shows the screen and takes taps, swipes, several fingers at once, Back, Home, Recents and typed text.
There is no sound yet.

It uses plain HTTP, so anyone on your network who has the link can control your instances. Turn it off when
you're done, and use **New link** to cut off anyone who has the old one.

### Network conditions

Slow an instance's connection to 4G, 3G, EDGE or GPRS speeds, with the delay that goes with them, to see
how an app or game copes with a poor signal. It applies straight away, with no restart.

### Network proxy

Give an instance its own IP by sending all of its traffic through a proxy, in its Settings under **Extras**.
Type it the way your provider shows it: `host:port`, `user:pass@host:port` or `host:port:user:pass` for an
HTTP proxy, or `socks5://user:pass@host:port` for SOCKS5. A SOCKS5 proxy typed without `socks5://` is still
recognised, and Androidbox runs a small relay on your PC to pass its traffic along, login included. **Test**
connects through the proxy and tells you what's wrong if it can't: an address that can't be found, a refused
login, or the wrong kind of proxy. It applies the next time Android starts. SOCKS4 and UDP aren't supported.

If an app still can't get online, save **Diagnostics**. Its `network.txt` walks through each step from your PC
to the proxy (finding the address, connecting, the login, opening a connection through it), checks that your PC
can reach the Internet without the proxy, and, while Android is running, whether Android can look up names and
whether a VPN is active inside it. `summary.txt` names the step that failed. The proxy login is left out.

### Updates

Androidbox checks GitHub for a newer release when it starts and every few hours while it runs. When one
is out, it downloads the installer in the background and checks it against the checksum GitHub published
for it, so by the time it asks, the update is already on your PC. Choosing **Restart and update** shows
what it's doing at once: Androidbox saves your Androids, installs, and opens again afterwards. Windows
asks for permission if it's installed in `Program Files`. On Linux the update is the release's
`Androidbox-<version>-linux.tar.gz`, installed by the same script you installed with (see
[On Linux](#on-linux)), and your password is asked for if it's installed under `/usr`. If a shutdown ever stalls, Androidbox ends
itself and carries on with the install rather than hang. It never restarts on its own. Turn the checks or the automatic download off on the **All instances** page, where
**Look for an update now** also checks on demand.

Every push to `main` that raises the version publishes a new release, which is how an update gets to
you.

### Stays out of the way

- **Tray**: keep Android running when you close the window, so idle games keep going. Quit from the
  tray icon.
- **Start with Windows** (or **Start when you sign in** on Linux): Androidbox opens in the tray and starts
  the instances you marked to start with it.
- **Boss key**: one shortcut that works in any program hides every Androidbox window and mutes Android.
  Press it again to bring everything back.
- **Mute** one instance, and **keep Androidbox on top** of other windows.

<p align="center"><img src="docs/instances.png" alt="The instance manager" width="820"></p>

### Download mirrors

If Google's servers are slow or blocked where you live, add a mirror and Androidbox downloads from it
instead. Add one on the first-run screen with **Slow or blocked? Use a mirror**, or any time under
**Download mirrors** on the **All instances** page, one web address per line, for example
`https://mirrors.cloud.tencent.com/AndroidSDK/`. Mirrors are tried in order after Google, for both the
package list and the downloads, and a download that stops partway carries on from a different source.
Every package is still checked against its SHA-1 checksum, whichever source it came from. Which source each
file came from, and whether its checksum matched, goes in `downloads.log`, which **Diagnostics** includes.

<p align="center"><img src="docs/setup.png" alt="The first-run screen, with a link to use a download mirror" width="420"></p>

### No ads, two ways

- **Block ads** filters ad networks inside every app and game through AdGuard DNS.
- **Ad-free browser** installs Firefox from Mozilla, makes it the default browser and opens uBlock
  Origin for you. One tap later, websites are ad-free, YouTube included.

### Let Claude Code test your apps

Off by default. Turn on **Let Claude Code control Android** in Settings and Androidbox writes a helper
to `%LOCALAPPDATA%\Androidbox\claude` (`~/.local/share/Androidbox/claude` on Linux) and, if Claude Code is installed, registers it as an MCP server
for you (turning the switch off removes it again). Registration edits Claude Code's own config, so it works
even when the `claude` command isn't on your PATH; restart Claude Code afterwards. The `README.md` in that
folder also shows the `claude mcp add ...` command if you'd rather do it by hand. Claude Code then gets tools for your running
instances: screenshots returned inline, reading what's on screen or its full accessibility tree, waiting
for text to appear or go away, tapping, swiping, typing (any language once the Androidbox helper is installed), installing and launching apps, listing, granting
and taking back an app's permissions (Android 6 and newer), reading and setting the clipboard, recording the
screen, and reading logs. The same folder also has a plain command-line version of the same
features, for scripting or when you'd rather not register an MCP server. Turn the switch off and the
helper is deleted, and it refuses to run either way while the switch is off.

Prefer a plugin? This repo is also a Claude Code marketplace. In Claude Code run
`/plugin marketplace add Wolklaw/Androidbox`, then `/plugin install androidbox@androidbox`. It ships the same
tools plus a skill that points Claude at them instead of raw `adb`, which can't see Androidbox's phones. You
still need Androidbox installed with the switch on, and Python on your PATH. With the plugin installed,
Androidbox stops registering its own copy.

### Everything else

- Screenshots, and screen recording with no time limit (saved in 3-minute parts)
- Drag and drop to install `.apk`, `.apks`, `.xapk` and `.apkm` files, game data included
- File import and export: add files to Android with a percentage while they copy, an automatic retry if a
  copy fails, and a check that the whole file arrived, or browse its storage and save files and folders to
  your PC
- A clipboard shared with your PC
- Your webcam as Android's camera, with a choice of which PC camera is the front one and which the back.
  OBS Virtual Camera is one of the choices
- Rotate, shake, volume and GPS location
- Full screen, an FPS counter that also shows how much processor and memory the emulator uses, and eco
  mode for idle games
- **Diagnostics**: one button saves Android's log, an instance's settings, a network check, the download log
  and a plain summary of anything that looks wrong, such as an ARM translator crash or a missing Android image
  file, to a zip you can attach to a bug report
- Move everything Androidbox stores to another drive when your system drive runs short, or choose a separate
  default folder for new instances
- Automatic updates that download in the background, with a check for new releases that you can turn off

<p align="center"><img src="docs/settings.png" alt="Per-instance settings" width="820"></p>

## How it works

<p align="center">
  <img src="docs/how-it-works.png" alt="The Androidbox window gets screen frames from the Android Emulator through shared memory. It sends touch, keys and sensors over gRPC, installs and settings over adb, and recording and shutdown over the emulator console. On the first run, the emulator is downloaded from dl.google.com." width="520">
</p>

1. **First run.** Androidbox reads Google's SDK package index (or a mirror's, if you added one), downloads the emulator, adb and the
   Android 16 system image (about 1.9 GB), checks every file's checksum, and unpacks them into
   `%LOCALAPPDATA%\Androidbox`. The Android 11 image (about 1.4 GB) only downloads the first time you
   start an instance that uses it.
2. **Starting Android.** Each instance is a standard Android virtual device. The emulator runs without
   a window of its own, uses your GPU, and resumes from a snapshot in a few seconds.
3. **Showing it.** Androidbox asks the emulator over gRPC to draw each frame, at the size of your window,
   straight into memory the two share, so frames arrive without being copied through a socket. Mouse,
   keyboard and controller input go back as multi-touch and key events.
4. **Game controls** turn keys, mouse movement and controller sticks into touches at the spots you
   placed, so they work in any game, even ones that were never built for a keyboard.
5. **Shutting down** saves a snapshot, so the next start picks up where you left off. Turn Quick Boot
   off in an instance's Settings to skip that and do a full boot every time.

## Using it

- **Mouse:** left-click taps, drag swipes, the wheel scrolls, right-click is Back, middle-click is Home.
- **Keyboard:** typing goes straight to Android, and Esc is Back.
- **Files:** drop them on the screen.

| Shortcut | Action |
|---|---|
| F11 | Full screen |
| Ctrl+Shift+S | Screenshot, saved to `Pictures\Androidbox` |
| Ctrl+Shift+R | Record the screen, saved to `Videos\Androidbox` |
| Ctrl+Shift+K | Game controls on or off |
| Ctrl+Shift+E | Edit game controls |
| Ctrl+Shift+M | Record a macro |
| Ctrl+Shift+O | Rotate |
| Ctrl+Shift+W | Open in its own window |
| Ctrl+K | Search everything |
| Ctrl+I | Show or hide the inspector |
| Ctrl+wheel | Pinch to zoom |

### Set up a game

Open the game, press Ctrl+Shift+E, click where a button is and press the key you want for it.
**Add control** at the top adds a joystick, aim, look, fire, scope, skill, turbo or swipe control. Drag
controls to move them (drag the tip of a swipe arrow to aim it), drag the edge of a joystick, tilt or
skill ring (or scroll over a control) to resize it, and right-click to remove it. Press Done, and the
layout is saved for that game.

### Record a macro

Press Ctrl+Shift+M, play, and press it again. On the Macros page you can rename a macro, change its
speed and click the hotkey box to give it a shortcut such as Ctrl+1. Macros belong to your profile and
remember the display they were recorded on, so they only play on instances with the same one.

### Pick a hotkey that works anywhere

Open **Macros**, click a macro's hotkey box and press something like Ctrl+1, then turn on **Works in any
program**. Windows only lets a program claim a shortcut that includes Ctrl, Alt, Shift or Win, and not
one another program already has.

### Share a profile between PCs

Open the profile menu at the top right, or Manage profiles for the full page. Choose **Choose a folder**
under Sync between PCs, on each PC, and pick a folder your cloud storage syncs. Instances, apps and
accounts inside Android are not part of a profile, use Back up for those.

## Tips

- **Google Play needs a Google account** to install or update apps, and some Google apps that come with
  Android ask for an update before they open. If you'd rather not sign in, install apps from `.apk`
  files and use the ad-free browser for YouTube.
- **Games need more?** Give the instance more cores and memory in Settings, or switch it to the Tablet
  display for landscape games. A game that won't install for lack of room needs more **Storage**, which
  is chosen when an instance is created, and changing it erases that instance.
- **Android crashes as it starts?** In Settings, set Graphics to Automatic, then Software.
- **Idle game in the background?** Turn on eco mode for that instance.
- **An instance gets slow after a while?** Use **Restart Android** in its Settings for a clean boot, or
  turn Quick Boot off so every start is one.
- **A game won't install or says the device isn't supported?** It probably ships 32-bit ARM code only.
  Create a new instance, pick Android 11, and install it there.
- **High refresh rate monitor?** Set the instance's frame rate to 144 or 240 FPS in Settings. Games
  that cap their own frame rate stay capped.

## FAQ

<details>
<summary><b>Is it really ad-free?</b></summary>

Androidbox itself has no ads and never will. Inside Android, Block ads stops ad networks in apps and
games, and the ad-free browser handles websites and YouTube. Ads that apps serve from their own servers
can't be filtered by any DNS blocker.

</details>

<details>
<summary><b>Does it support root?</b></summary>

No. The Google Play images can't be rooted. The upside is that banking apps and games with root
detection keep working.

</details>

<details>
<summary><b>Do I need an account?</b></summary>

No. A profile is just a name on your PC, with no password and no sign-in, and nothing about it leaves
your PC unless you pick a sync folder. Anyone who can open that folder can read the profile, so don't
share it with people you wouldn't hand your game layouts to.

</details>

<details>
<summary><b>Where is my data, and how do I remove it?</b></summary>

Everything lives in `%LOCALAPPDATA%\Androidbox` on Windows (or `~/.local/share/Androidbox` on Linux), apart
from the program itself. To keep it somewhere else, open **All instances** and use **Where Androidbox keeps
its files**: it copies everything to a drive you pick, restarts, and then removes the old copy. On Windows,
uninstalling Androidbox from **Settings > Apps** asks whether to delete that folder too, with all its
instances; on Linux, `packaging/linux/install.sh --uninstall` leaves your Androids in place. It keeps the
folder unless you say yes, because the Android images take a while to download again. If you turned on sync,
a copy of your profiles also sits in the folder you chose, in `Androidbox Profiles`.

</details>

<details>
<summary><b>Google's servers are slow or blocked for me. Can I download from somewhere else?</b></summary>

Yes. Choose **Slow or blocked? Use a mirror** on the first-run screen, or **Download mirrors** on the
**All instances** page, and add a mirror's address, such as `https://mirrors.cloud.tencent.com/AndroidSDK/`.
Androidbox still checks every download against its SHA-1 checksum. If Google can't be reached at all, the
checksums come from the mirror's own package list, so only use a mirror you trust.

</details>

<details>
<summary><b>Can I run it without Google Play?</b></summary>

Yes. Skip signing in and install apps from `.apk` files.

</details>

<details>
<summary><b>Does Pokémon GO work?</b></summary>

No, and it won't. Niantic blocks emulators on purpose: the game checks Play Integrity and its own
anti-cheat, and refuses to run on any of them. Getting around that means breaking their terms of service
and risking a ban, so Androidbox doesn't try. The GPS location tool is meant for testing apps and games
that allow it.

</details>

<details>
<summary><b>Clash of Clans (or another game) closes right after it starts</b></summary>

Some games, Clash of Clans among them, check at startup whether they are running on an emulator and
quit straight away if they are. You see the game open and close within a second, and the log shows the
game's own code exiting, not a crash in Android. Androidbox can't fix that, and it doesn't try to hide
the emulator from a game: that would mean getting around the game's own protection and its terms of
service. Other games that do the same include Pokémon GO. Try the game on a real phone, or on Google Play
Games on PC if the publisher supports it.

</details>

<details>
<summary><b>Android stays on Starting… and never finishes</b></summary>

The first start of a new instance takes a few minutes at most. If Android still hasn't finished after 15
minutes (30 for Android 4.1), Androidbox stops it and says so, rather than leaving it on **Starting…**.
Press **Save diagnostics** on that screen and attach the zip to an
[issue](https://github.com/Wolklaw/Androidbox/issues/new/choose): it has the emulator's own log, which usually
says why, and whether the Android image's files are all there. An image with missing files is downloaded again
the next time you start the instance.

</details>

<details>
<summary><b>I have an app called DroidCore, and it only sends me to a download page</b></summary>

DroidCore 1.9.0 and 1.9.1 were Androidbox under a short-lived name. They can tell that a newer version exists,
but they can't install it themselves, so they open the release page instead. Download the
[Androidbox installer](https://github.com/Wolklaw/Androidbox/releases/latest) from there and run it once. It
replaces DroidCore in place, so DroidCore disappears and Androidbox takes its place in the Start menu. It moves
your instances, profiles and Android images back to the Androidbox folder, and brings over the start-with-Windows
setting and the Claude Code registration. Updates arrive on their own after that.

</details>

<details>
<summary><b>Why Android 16, and not the newest Android?</b></summary>

Google publishes Play Store images for new versions long before they are stable enough for games.
Android 16 is the newest stable one, and its ARM translator runs games that crash on Android 15, such
as BitLife. Android 11 stays available because it's the last one that runs 32-bit ARM apps.

</details>

<details>
<summary><b>An ARM game crashes on my Android 15 instance</b></summary>

On a PC, Android runs ARM-only games through Google's ARM translator, and the one in Android 15 crashes
some Unity games a few seconds after they start. Create an Android 16 instance and install the game
there. Apps and accounts don't carry over between Android versions, so you sign in to Google Play
again on the new instance.

</details>

## Building

```powershell
.\build.ps1
```

This creates a virtual environment, installs the packages in `requirements.txt` plus PyInstaller, bundles
the app with PyInstaller, and wraps it in a setup wizard with [Inno Setup 6](https://jrsoftware.org/isinfo.php)
(`winget install JRSoftware.InnoSetup`). The installer lands in `dist\Androidbox-Setup-<version>.exe`, and
the version comes from `androidbox/__init__.py`. The wizard's artwork is drawn by `installer/make_art.py`,
and the PNGs it writes are committed. Raise `VERSION` and push to `main`, and
`.github/workflows/release.yml` builds the installer the same way and publishes it as release `v<version>`,
which installed copies then offer to download. Dependencies are pinned in `requirements.txt` so that
release builds match what was tested. To run from source instead:

```powershell
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
.venv\Scripts\pythonw Androidbox.pyw
```

On Linux, `python3 -m venv .venv && .venv/bin/pip install -r requirements.txt && .venv/bin/python Androidbox.pyw`
(or `python -m androidbox`). Everything that differs between the two systems lives in `androidbox/native.py`. The
interface's icons are Segoe MDL2 glyphs on Windows and a font made by `tools/make_icon_font.py` on Linux
(`assets/androidbox-icons.ttf`, which is committed); run the script again after changing an icon. The Linux tests are
in `tests/test_linux.py`.

<details>
<summary><b>What's in the source</b></summary>

- `androidbox/installer.py`: downloads and verifies the emulator, adb and the system image, from Google
  or your mirrors
- `androidbox/instances.py`: instances, ports, virtual hardware, backup and restore
- `androidbox/emulator.py`: starts and stops the emulator, adb and console commands
- `androidbox/bridge.py`: the gRPC link, with the screen stream, touch and key input, and sensors
- `androidbox/mirror.py`: connecting a real Android phone over USB or Wi-Fi with scrcpy's server, sound
  and separate screen
- `androidbox/keymap.py`, `gamepad.py`: game controls and controller input
- `androidbox/profiles.py`, `settings.py`: profiles, presets, per-game settings and the sync folder, plus
  preferences
- `androidbox/macros.py`, `vision.py`, `browser.py`: macros with smart screen matching and editing, and
  the ad-free browser
- `androidbox/gamelist.py`, `games/`, `tools/build_games.py`: the shared game list and local play drafts
- `androidbox/helper.py`, `helper/`, `tools/build_helper.py`: the optional Androidbox helper app for
  non-Latin typing and PC notifications
- `androidbox/remote.py`, `remote_page.py`, `qr.py`, `ui/remote.py`: remote play from a browser on your
  network, with QR codes
- `androidbox/socks_relay.py`: the local relay for SOCKS5 proxies
- `androidbox/system.py`, `native.py`, `dbus.py`, `relocate.py`, `hotkeys.py`: Windows and Linux platform
  code, shortcuts and startup, moving files to another drive, and global hotkeys
- `androidbox/diagnostics.py`: the zip of logs and findings for bug reports
- `androidbox/ui/palette.py`, `inspector.py`: the Ctrl+K search and the panel beside the screen
- `tools/ui_shots.py`: renders every page to PNG files, off-screen, to check a change to the UI by eye
- `androidbox/claude.py`: the Claude Code helper, as an MCP server and a command line
- `androidbox/cli.py`: the `androidbox` command. `packaging/windows/` has the PyInstaller spec that builds
  it as `androidbox-cli.exe` beside `Androidbox.exe`, and the `androidbox.cmd` the installer puts on PATH
- `plugin/`: the Claude Code plugin, rendered from `claude.py` by `tools/build_plugin.py`
- `androidbox/updates.py`: asks GitHub for the newest release, then downloads and verifies its installer
- `androidbox/ui/`: the windows. `window.py`, `controller.py`, `popout.py` and `host.py` run and lay them
  out, `phone.py` draws Android, `glitch.py` draws the Glitch theme overlay, and `files.py` browses
  Android's storage
- `androidbox/proto/`: bindings generated from the emulator's gRPC definition
- `build.ps1`, `setup.iss`, `installer/`, `packaging/`: build the app, its Windows installer and wizard art,
  and the Linux install script

</details>

## Contributing

Androidbox is my project, and I decide what goes in it. Pull requests are welcome. Send fixes and game list entries
straight away, and open an issue first for anything bigger. [CONTRIBUTING.md](CONTRIBUTING.md) lists what I accept,
what to ask about first, and what I won't merge. Opening a pull request shows a template to fill in.

## Credits

- The **Android Emulator**, its system images and its gRPC definition (`emulator_controller.proto`) are
  made by the Android Open Source Project and Google. The bindings in `androidbox/proto` are generated
  from that definition, which is licensed under the Apache License 2.0. The emulator and system images
  are downloaded from Google under the Android SDK License, which you accept on first run.
- The Android robot is reproduced or modified from work created and shared by Google and used according
  to terms described in the Creative Commons 3.0 Attribution License.
- **Firefox** is made by Mozilla, **uBlock Origin** by Raymond Hill and contributors, and **AdGuard DNS**
  by AdGuard. Androidbox only helps you install or use them.
- Built with **Qt for Python (PySide6)** and **gRPC**. Controller support comes from **SDL**, through
  PySDL2.
- Connecting your own phone uses the server from **scrcpy** by Genymobile and Romain Vimont (Apache
  License 2.0), and its video is decoded by **FFmpeg** through **PyAV**.
- Indexed as a worked example for AI coding agents by the
  [XERJ Corpus Hub](https://hub.xerj.org/contributors/Wolklaw):
  [![XERJ Corpus Hub contributor](https://hub.xerj.org/contributors/Wolklaw/badge.svg)](https://hub.xerj.org/contributors/Wolklaw)

## Code signing policy

Since 1.19.0, Androidbox's Windows installer is code-signed with Microsoft's
[Azure Artifact Signing](https://azure.microsoft.com/products/artifact-signing). Windows SmartScreen may still warn
you about a new release until enough people have downloaded it.

- **Who signs:** only releases built from this repository's `main` branch by the
  [release workflow](.github/workflows/release.yml) on GitHub Actions.
- **Who approves a release:** the project maintainer, [Wolklaw](https://github.com/Wolklaw).
- **Privacy:** Androidbox collects no data about you. It contacts Google to download Android, GitHub to
  check for updates, and Mozilla only when you install Firefox from it. See [Why Androidbox](#why-androidbox).

## License

Androidbox is released under the [MIT License](LICENSE).
