import dataclasses
import platform
import re
import zipfile

from . import VERSION, installer, instances, native, paths, socks_relay

# What to look for in the device log, in order of how likely it is to explain a game that crashes or closes
FINDINGS = [
    ("ARM 转译器崩溃",
     ("Cannot process signal 11", "libndk_translation_proxy_libc", "libproxy_arm64_to_x86_64_libc",
      "Forwarding signal 11"),
     "一个 ARM 游戏在 Android 的 ARM 转 x86 转译器里崩溃了 通常发生在它复制刚被保护起来的内存时 更新的 Android 镜像也修不了 只能由游戏本身避开"),
    ("应用崩溃", ("FATAL EXCEPTION", "AndroidRuntime: Shutting down VM"),
     "某个应用抛出了未处理的错误并关闭 附近的日志行写明了是哪个应用 什么错误"),
    ("应用无响应", ("ANR in ",), "某个应用卡住了好几秒 Android 提示要不要关闭它"),
    ("内存不足", ("OutOfMemoryError", "lowmemorykiller", "Out of memory: Kill"),
     "Android 内存不够 关闭了一个应用 请在这个实例的设置里给它更多内存"),
    ("图形问题", ("EGL_BAD_", "GLES: Failed", "Failed to create GL", "eglMakeCurrent"),
     "图形出了问题 请在这个实例的设置里试试 自动 或 软件 图形模式"),
    ("未通过 Play 认证", ("not Play Protect certified", "DEVICE_NOT_CERTIFIED"),
     "Google 认为这个镜像未经认证 在设置里重新下载镜像有时能解决"),
]
# What the emulator's own log says when Android never starts or the emulator dies, in order of likelihood. These
# need no running Android, so they can explain a crash after the fact
START_FINDINGS = [
    ("Windows 虚拟化无法工作",
     ("whpx: failed", "failed to create whpx", "whpx is not", "no hypervisor", "hypervisor is not",
      "haxm is not", "cannot find a hypervisor", "failed to start the hypervisor"),
     "Android 需要 Windows 虚拟机监控程序平台 请在 启用或关闭 Windows 功能 里打开它 重启电脑 并确认 BIOS 中已开启虚拟化 其他虚拟机软件也可能占用它"),
    ("KVM 无法工作",
     ("/dev/kvm", "kvm is not", "kvm: failed", "failed to open /dev/kvm", "kvm permission", "no hypervisor",
      "hypervisor is not", "failed to start the hypervisor"),
     "Android 需要 KVM 请确认 BIOS 中已开启虚拟化(SVM 或 VT-x) /dev/kvm 存在 且当前用户能打开它 通常默认允许 否则把自己加入 kvm 组并重新登录"),
    ("磁盘已满",
     ("no space left on device", "not enough disk space", "insufficient disk space", "disk is full",
      "enospc"),
     "这个实例所在的磁盘空间不足 请清理一些空间 或在设置里把实例移到别的磁盘"),
    ("电脑内存不足",
     ("std::bad_alloc", "failed to allocate", "unable to allocate", "cannot allocate memory", "not enough memory",
      "out of memory", "insufficient memory"),
     "电脑无法给这个实例分配它要求的内存 请关闭其他程序 或在设置里调低它的内存 特别是还有其他实例在运行时"),
    ("图形无法启动",
     ("failed to initialize opengles", "initialize gfxstream failed", "vkcreateinstance failed",
      "vkcreatedevice failed", "failed to create egl", "eglinitialize failed", "failed to create gl context",
      "no suitable vulkan"),
     "显卡或显卡驱动出错了 请更新显卡驱动 或在这个实例的设置里选择 自动 或 软件 图形模式"),
    ("Android 镜像损坏或缺失",
     ("cannot find system image", "could not open system image", "unknown avd name", "cannot open kernel",
      "invalid system image", "kernel image not found"),
     "Android 启动所需的某个文件缺失或损坏 请在设置里重新下载 Android 镜像"),
    ("这个实例的另一个副本正在运行",
     ("another emulator instance running", "running multiple emulators with the same avd",
      "multiinstance.lock"),
     "这个实例还在某处开着 也许是在一个正在关闭的窗口里 稍等一会儿 或在任务管理器里结束 qemu-system-x86_64 然后再启动"),
    ("模拟器崩溃",
     ("access violation", "unhandled exception", "stack overflow", "emulator: crash", "has crashed",
      "fatal error"),
     "模拟器程序本身崩溃了 请在这个实例的设置里试试 自动 或 软件 图形模式 并更新显卡驱动"),
]
# The virtualization advice that doesn't belong to this system is left out, so each one only sees its own
START_FINDINGS = [finding for finding in START_FINDINGS
                  if finding[0].startswith("Windows") == native.WINDOWS or not finding[0].endswith("无法工作")]
START_PATTERN = re.compile("|".join(re.escape(needle) for _, needles, _ in START_FINDINGS for needle in needles))
LOG_TAIL = 2 << 20
# What a failed step of reaching the proxy usually means, by the step that failed
PROXY_ADVICE = {
    "lookup": "这台电脑找不到代理的地址 检查一下拼写 或者直接填 IP 地址 Androidbox 是在这台电脑上解析地址 而不是在 Android 里",
    "connect": "这台电脑连不上代理 Androidbox 从这台电脑发起连接 而 v2rayNG 之类的应用是从 Android 内部连接 所以可能一个能用另一个不能 请检查端口和防火墙 并问问服务商是否只允许特定地区连接或需要中转",
    "proxy": "代理有响应但不转发流量 请检查代理类型(普通地址是 HTTP socks5://用户名:密码@主机:端口 是 SOCKS5)以及用户名和密码",
    "target": "代理接受了登录 但无法连接到互联网 可能是服务商屏蔽了 或者套餐流量用完了",
}
# Checks run inside Android, with their timeouts. The output goes into network.txt as it is
ANDROID_CHECKS = (
    ("Proxy set inside Android", ("shell", "settings", "get", "global", "http_proxy"), 10),
    ("Network interfaces", ("shell", "ls", "/sys/class/net"), 10),
    ("Ping example.com", ("shell", "ping", "-c", "1", "-W", "3", "example.com"), 20),
)
VPN_INTERFACES = ("tun", "ppp", "wg", "tap")
DNS_FAILURES = ("unknown host", "bad address", "name or service not known", "could not resolve",
                "temporary failure in name resolution", "unknown name")
SIGNATURES = re.compile("|".join(re.escape(needle) for _, needles, _ in FINDINGS for needle in needles))
LOG_COMMANDS = {
    "logcat.txt": ("logcat", "-d", "-b", "all", "-v", "threadtime"),
    "properties.txt": ("shell", "getprop"),
    "memory.txt": ("shell", "dumpsys", "meminfo"),
    "crashes.txt": ("shell", "dumpsys", "dropbox", "--print", "data_app_crash"),
}


def findings(logcat):
    # The log can run to tens of megabytes, so one regex pass over it finds every signature at once
    matches = {title: [] for title, _, _ in FINDINGS}
    for line in logcat.splitlines():
        if SIGNATURES.search(line):
            for title, needles, _ in FINDINGS:
                if any(needle in line for needle in needles):
                    matches[title].append(line.strip())
    return [(title, advice, matches[title]) for title, _, advice in FINDINGS if matches[title]]


def startup_findings(text):
    """(title, advice, line) for each known problem the emulator's own log mentions, likeliest first"""
    lowered = {}
    for line in text.splitlines():
        lower = line.lower()
        if START_PATTERN.search(lower):
            for title, needles, _ in START_FINDINGS:
                if title not in lowered and any(needle in lower for needle in needles):
                    lowered[title] = line.strip()[:240]
    return [(title, advice, lowered[title]) for title, _, advice in START_FINDINGS if title in lowered]


def startup_reason(instance):
    """The most likely reason this instance stopped, from the end of its emulator log, or None"""
    try:
        with open(instance.log, "rb") as handle:
            handle.seek(0, 2)
            handle.seek(max(0, handle.tell() - LOG_TAIL))
            text = handle.read().decode("utf-8", "replace")
    except OSError:
        return None
    found = startup_findings(text)
    return found[0] if found else None


def ping_verdict(output):
    """"found" if the ping got an answer, "dns" if the name couldn't be looked up, "silent" otherwise"""
    lowered = output.lower()
    if any(text in lowered for text in DNS_FAILURES):
        return "dns"
    if "bytes from" in lowered or " 1 received" in lowered or "1 packets received" in lowered:
        return "found"
    return "silent"


def vpn_interfaces(listing):
    return [name for name in listing.split() if name.startswith(VPN_INTERFACES)]


def mark(step):
    return f"  {'ok  ' if step.ok else 'FAIL'} {step.name}: {step.detail}"


def network_report(instance, adb=None):
    """(text, problems): what the PC and Android can reach, for bug reports about a game or app that can't get
    online. adb is the instance's adb function, or None when Android isn't running. problems are
    (title, advice, lines) like the log findings, and nothing in here carries the proxy login"""
    lines = []
    problems = []
    blank = not (instance.proxy or "").strip()
    proxy = None if blank else instances.effective_proxy(instance.proxy)
    lines.append(f"代理设置 {'无' if blank else instances.proxy_label(instance.proxy)}")
    if proxy:
        typed = instances.parse_proxy(instance.proxy)
        if typed[0] != proxy[0]:
            lines.append("它是按 HTTP 代理填写的 但应答像 SOCKS5 所以 Androidbox 通过这台电脑上的一个小型 SOCKS5 中转来转发")
        elif proxy[0] == "socks":
            lines.append("Androidbox 通过这台电脑上的一个小型 SOCKS5 中转来转发")
        steps = socks_relay.probe(*proxy)
        lines += ["", "从这台电脑经代理", *(mark(step) for step in steps)]
        failed = next((step for step in steps if not step.ok), None)
        if failed:
            problems.append(("这个代理在这台电脑上不能用", PROXY_ADVICE[failed.key],
                             [f"{failed.name}: {failed.detail}"]))
    elif not blank:
        problems.append(("无法识别代理设置",
                         "请填成 主机:端口 用户名:密码@主机:端口 主机:端口:用户名:密码 或 socks5://用户名:密码@主机:端口", [instances.proxy_label(instance.proxy)]))

    steps, sock = socks_relay.reach("example.com", 443, "example.com")
    if sock:
        sock.close()
    lines += ["", "从这台电脑直连互联网(不经代理)", *(mark(step) for step in steps)]
    if not sock and blank:
        failed = next(step for step in steps if not step.ok)
        problems.append(("这台电脑无法连接互联网",
                         "Android 使用这台电脑的网络 所以它也上不了网 请检查电脑的网络连接 防火墙以及电脑上的 VPN 或 DNS 设置",
                         [f"{failed.name}: {failed.detail}"]))

    lines += ["", "Inside Android:"]
    if adb is None:
        lines.append("  Android 没有在运行 所以没有检查它内部的情况")
        return "\n".join(lines) + "\n", problems
    results = {}
    for name, command, timeout in ANDROID_CHECKS:
        try:
            _, output = adb(*command, timeout=timeout)
        except Exception as problem:
            output = str(problem)
        results[name] = output.strip()
        lines.append(f"  {name}: {' '.join(output.split()) or '(nothing)'}")
    tunnels = vpn_interfaces(results["Network interfaces"])
    if tunnels:
        lines.append(f"  Android 内部有 VPN 或隧道在运行({', '.join(tunnels)}) 流量由它的应用转发 表现可能和上面的代理设置不同")
    verdict = ping_verdict(results["Ping example.com"])
    lines.append({"found": "  Android 能解析并访问 example.com",
                  "dns": "  Android 无法解析 example.com",
                  "silent": "  Android 没有收到 ping 回复 有些网络和代理不转发 ping 所以单凭这一点并不代表它断网了"}[verdict])
    if verdict == "dns":
        problems.append(("Android 无法解析网址",
                         "Android 通过这台电脑解析域名 请检查电脑能否解析(见上文) 重启 Android 并关掉 Android 里的 VPN 或 DNS 修改工具对比一下",
                         [f"Ping example.com: {' '.join(results['Ping example.com'].split())[:240]}"]))
    return "\n".join(lines) + "\n", problems


def summary(instance, running, logcat, found=None, network_problems=()):
    lines = [f"Androidbox {VERSION} on {platform.platform()}", f"Instance: {instance.name} ({instance.id}), "
             f"{instance.android}, {'运行中' if running else '未运行'}"]
    if not instance.real:
        missing = installer.missing_image_files(instance.api)
        lines.append(f"Android 镜像文件 缺少 {', '.join(missing)}" if missing else
                     "Android 镜像文件 齐全")
    lines.append("")
    if found is None:
        found = findings(logcat) if logcat else []
    reasons = startup_reason(instance)
    if reasons:
        lines += [f"== 来自模拟器自身日志 {reasons[0]}", reasons[1], f"   {reasons[2]}", ""]
    for title, advice, details in network_problems:
        lines += [f"== 网络 {title}", advice, *(f"   {line}" for line in details), "   详见 network.txt", ""]
    if not logcat:
        lines.append("没有设备日志 收集时 Android 没有在运行")
    elif not found:
        lines.append("设备日志中没有已知问题的特征")
    for title, advice, matches in found:
        lines += [f"== {title}({len(matches)} 行)", advice, *(f"   {line[:240]}" for line in matches[:5]), ""]
    return "\n".join(lines)


def collect(emulator, destination):
    """Zips the device log, the emulator's own log, this instance's settings and a network check, plus a plain
    summary of what looks wrong. Returns the number of problems it recognised."""
    instance = emulator.instance
    running = emulator.running()
    outputs = {}
    if running:
        for name, command in LOG_COMMANDS.items():
            code, output = emulator.adb(*command, timeout=90)
            if code == 0 or output:
                outputs[name] = output
    logcat = outputs.get("logcat.txt", "")
    found = findings(logcat) if logcat else []
    try:
        network, network_problems = network_report(instance, emulator.adb if running else None)
    except Exception as problem:
        # A network check that breaks mustn't cost the rest of the bundle
        network, network_problems = f"网络检查失败 {problem}\n", []
    with zipfile.ZipFile(destination, "w", zipfile.ZIP_DEFLATED) as bundle:
        bundle.writestr("summary.txt", summary(instance, running, logcat, found, network_problems))
        bundle.writestr("network.txt", network)
        for name, text in outputs.items():
            bundle.writestr(name, text)
        # A proxy address can carry a login, and this file is meant to be shared
        settings = {**dataclasses.asdict(instance), "proxy": instances.proxy_label(instance.proxy)}
        bundle.writestr("instance.txt", "\n".join(f"{key}={value}" for key, value in settings.items()))
        for name, path in (("emulator.log", instance.log), ("config.ini", instance.folder / "config.ini"),
                           ("downloads.log", paths.DOWNLOAD_LOG)):
            try:
                bundle.write(path, name)
            except OSError:
                pass
    return len(found) + len(network_problems)
