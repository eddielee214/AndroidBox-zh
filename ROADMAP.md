# Roadmap

What is planned for Androidbox, roughly in order. Nothing here is a promise or a date.

## Done recently
- Remote play: open a running instance in a browser on your network, with touch, keys and typing, keeping
  current on slow connections. No sound yet
- The Androidbox helper, an optional app inside Android: typing any language and emoji, and Android
  notifications shown on the PC
- Memory use per app on the Apps page
- Play a macro on every instance in a group at once, from the Macros page or with `androidbox macro play --group`
- `androidbox create` and `androidbox setup`, so a fresh PC or CI runner needs no window, and `--json` for apps,
  groups and macro lists
- Video of each run in the macro report, next to its screenshot
- Claude helper: get_clipboard and set_clipboard
- Game list entries can suggest an instance for their game, made with one click on the Game list page
- Turn Quick Boot off per instance for a clean boot every time, and make Restart Android a full boot
- Run a real phone's games on a separate screen while keeping the phone's own screen free, play its sound on
  the PC, reconnect over Wi-Fi even when its address or port changes, and resize controls by dragging their edge
- An `androidbox` command for terminals and scripts: list, start, stop and wait for instances (by name, by
  group or all of them), install and open apps, run shell commands, take screenshots, record the screen, and
  play a macro several times with a report of screenshots and crashes. On PATH after the Windows installer or
  install.sh
- Groups of instances that start and stop together, from All instances or with `androidbox start --group`
- A processor limit per instance, applied while it runs. Memory was already capped by the Memory setting
- Claude helper: app_permissions, grant_permission and revoke_permission
- Your own phone as an instance, with the same controls, keymaps, macros and recordings as the emulator
- Clone an instance, tile instances side by side, and send the same input to several at once
- Clipboard shared both ways, and dropping files onto the window to copy them into Android
- Game list drafts, off unless you turn them on: Androidbox notes how long you play each game and whether it
  crashes, then offers that game's entry filled in, to check and send to GitHub as a pull request
- Linux: the Android 4.1 image for OUYA and GameStick games, on the Linux build of the older emulator
- Game list: a shared list on GitHub of how well games run, with a frame rate and controls to start from. Browse
  it from the sidebar, see it on the Apps page, get a game's setup offered the first time you open it, and share
  your own setup as a file for a pull request or a game report
- Internet trouble in Android: the diagnostics export checks the proxy step by step, the PC's own connection,
  and DNS and VPN inside Android
- Macro smart steps: wait until a marked part of the screen looks the same or until the screen stops changing,
  If ... End if, Repeat ... until, and tapping a marked picture wherever it shows up, each with a limit and
  editable settings
- Apps page: search, running apps first, Stop, Stop all, Force stop, Clear data, Install APK
- Claude helper: list_apps, current_app, wait_for_app, open_url, clear_app_data, push_file, pull_file, rotate,
  and type_text that quotes special characters
- Readable non-Latin screen text for Claude (UTF-8 output)
- Linux build for SparkOS, checked by tests and a headless start in CI
- Linux: global shortcuts and the boss key (GlobalShortcuts portal, X11 key grabs, or the keyboards for the input
  group), self-update for copies installed with install.sh, and eco mode that can be turned off again
- Separate front and back cameras when the PC has two webcams

## Next
- Check the Linux build on a real SparkOS desktop: start an instance, controllers, the tray and desktop shortcuts, the
  Graphics card setting under Wayland
- Linux: check global shortcuts through the GlobalShortcuts portal on KDE Plasma and GNOME, and a self-update from
  one published release to the next
- Check macro smart steps on a running instance and tune how strict Strict, Normal and Loose are, and how fast
  the picture search is on a busy game screen
- Check every new feature on a running instance, on Android 16 and on the Android 4.1 image
- Split the main window and pages code into smaller parts before the bigger work below adds to them

## Bigger work

### 1. More on the game list
- Check the list's frame rates and controls on a running instance with real games, and grow the list past the
  first entries
- Macros in an entry, for games where a recorded routine is the setup that matters. They only play on the display
  they were recorded on, so an entry needs to say which one

### 2. More from the Androidbox helper
- Check it on a real phone and on Android 11 and 15 images
- Faster and more reliable screen text for Claude

### 3. Scripts on top of macros
Macros stay as they are. For people who outgrow them: a script runtime with picture search, reading text off
the screen ("tap Collect"), variables and schedules, across several instances. A recorded macro can be turned
into a script to start from. Scripts play by the game's rules; nothing here hides the emulator from a game.

### 4. Testing apps from the command line and CI
- A GitHub Action that starts an instance on a runner and runs a test script or a Claude session

### 5. macOS on Apple Silicon
On an M-series Mac the Android Emulator runs ARM apps natively instead of through a translator, so ARM-only
games run faster. Most of the platform work done for Linux carries over. It needs an arm64 build, a notarised
download and testing on a real Mac.

### 6. More remote play
- Sound, and a controller connected to the phone or tablet you play on
- HTTPS or a password on top of the link
- Check the page on real phone and tablet browsers

## Not planned
- Bundling software we have no licence to redistribute, such as the OUYA framework. Install it from your own file
  with Install APK
- Hiding the emulator from games that refuse to run on one
