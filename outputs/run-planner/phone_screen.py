"""Capture a single screenshot of the authorized USB device for local preview."""

import json
import subprocess
import sys
import tempfile
from pathlib import Path


def _count_apple_usb_processes() -> int:
    try:
        out = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq AppleMobileDeviceProcess.exe", "/NH"],
            capture_output=True, text=True, encoding="gbk", errors="replace",
            stdin=subprocess.DEVNULL, timeout=4,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return sum(1 for line in out.stdout.splitlines() if "AppleMobileDeviceProcess" in line)
    except Exception:
        return 0


def capture_usb_screen() -> bytes:
    pmd = Path(sys.executable).with_name("pymobiledevice3.exe")
    if not pmd.is_file():
        raise RuntimeError("当前 Python 环境缺少 pymobiledevice3。可以继续手动填写打卡点。")

    options = {
        "capture_output": True,
        "stdin": subprocess.DEVNULL,
        "creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0),
    }
    try:
        device_list = subprocess.run(
            [str(pmd), "usbmux", "list", "--usb", "--simple"], timeout=12, **options
        )
        if device_list.returncode:
            raise RuntimeError(
                "无法连接 Apple USB 服务（127.0.0.1:27015）。"
                "请在菜单点「工具 → 重启 Apple USB 服务」，或重新打开 Apple Devices 后重试。"
            )
        devices = json.loads(device_list.stdout)
        if not isinstance(devices, list) or len(devices) == 0:
            stale = _count_apple_usb_processes()
            if stale >= 2:
                raise RuntimeError(
                    f"未识别到 USB 连接的 iPhone（检测到 {stale} 个残留的 Apple USB 进程抢占端口）。"
                    "请在菜单点「工具 → 重启 Apple USB 服务」，然后拔插数据线并在手机上点「信任」。"
                )
            raise RuntimeError("未识别到 USB 连接的 iPhone。请检查数据线、解锁手机并在弹窗里点「信任」。")
        if len(devices) > 1:
            raise RuntimeError(f"检测到 {len(devices)} 台 USB 设备，请只连接一台 iPhone 后重试。")
        with tempfile.TemporaryDirectory(prefix="run-planner-screen-") as temp:
            destination = Path(temp) / "screen.png"
            result = subprocess.run(
                [str(pmd), "developer", "dvt", "screenshot", "--udid", devices[0], str(destination)],
                timeout=20,
                **options,
            )
            if result.returncode or not destination.is_file():
                err = (result.stderr or b"").decode("utf-8", errors="replace")
                low = err.lower()
                if "apple removed this service" in low or "invalidservice" in low or "developer mode" in low or "tunneld" in low:
                    raise RuntimeError(
                        "手机尚未开启「开发者模式」（或开发镜像未挂载）。"
                        "请在 iPhone「设置 → 隐私与安全性 → 开发者模式」打开并重启手机后再试。"
                    )
                if "passcode" in low or "locked" in low:
                    raise RuntimeError("手机已锁屏，请解锁 iPhone 屏幕后重试。")
                detail = err.strip().splitlines()[-1][:120] if err.strip() else ""
                raise RuntimeError(
                    "截图未返回。请确认手机已解锁且开发者模式已开启。"
                    + (f"（{detail}）" if detail else "")
                )
            return destination.read_bytes()
    except subprocess.TimeoutExpired:
        raise RuntimeError("读取手机画面超时。请检查 USB 连接后重试。") from None
    except (OSError, ValueError):
        raise RuntimeError("读取手机画面失败。请检查连接或手动标点。") from None
