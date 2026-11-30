"""Android emulator housekeeping for the Quartr source (Windows laptop, run through the desk).

  python run.py android-doctor               where the SDK and the virtual phones live, free space on C:/E:,
                                             hardware acceleration, the emulator's last error lines
  python run.py android-move --to E:\\Android  move the SDK and the virtual phones (AVDs) to E:, point Windows
                                             and Android Studio at the new place, check the emulator sees the phone

The move copies first, checks every file arrived (count and bytes), and only then removes the copy on C:.
It refuses to run while the emulator or Android Studio is open. Nothing outside the Android folders is touched.
"""

from __future__ import annotations

import glob
import os
import re
import shutil
import subprocess
from pathlib import Path


def _user_env(name: str) -> str:
    """User environment variable as stored in the registry (the desk's own environment may be older)."""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as k:
            return str(winreg.QueryValueEx(k, name)[0])
    except (OSError, ImportError):
        return os.environ.get(name, "")


def _set_user_env(name: str, value: str):
    subprocess.run(["setx", name, value], capture_output=True, text=True, check=True)
    os.environ[name] = value


def studio_options() -> list[Path]:
    base = Path(os.environ.get("APPDATA", "")) / "Google"
    return sorted(base.glob("AndroidStudio*/options/other.xml"))


def sdk_path() -> Path | None:
    for name in ("ANDROID_HOME", "ANDROID_SDK_ROOT"):
        v = _user_env(name)
        if v and Path(v).exists():
            return Path(v)
    for opt in studio_options():
        m = re.search(r'name="android\.sdk\.path"\s+value="([^"]+)"', opt.read_text(encoding="utf-8", errors="replace"))
        if m and Path(m.group(1)).exists():
            return Path(m.group(1))
    p = Path(os.environ.get("LOCALAPPDATA", "")) / "Android" / "Sdk"
    return p if p.exists() else None


def avd_home() -> Path:
    v = _user_env("ANDROID_AVD_HOME")
    if v:
        return Path(v)
    return Path(os.environ.get("USERPROFILE", str(Path.home()))) / ".android" / "avd"


def size_of(p: Path) -> tuple[int, int]:
    n = b = 0
    for root, _, files in os.walk(p):
        for f in files:
            try:
                b += os.path.getsize(os.path.join(root, f))
                n += 1
            except OSError:
                pass
    return n, b


def gb(b: int) -> str:
    return f"{b / 1024 ** 3:.1f} GB"


def running(names=("emulator.exe", "qemu-system-x86_64.exe", "studio64.exe")) -> list[str]:
    try:
        out = subprocess.run(["tasklist"], capture_output=True, text=True).stdout.lower()
    except OSError:
        return []
    return [n for n in names if n in out]


def last_emulator_errors(n: int = 25) -> list[str]:
    logs = sorted(glob.glob(os.path.join(os.environ.get("LOCALAPPDATA", ""), "Google", "AndroidStudio*", "log", "idea.log")),
                  key=os.path.getmtime)
    if not logs:
        return []
    lines = Path(logs[-1]).read_text(encoding="utf-8", errors="replace").splitlines()
    hits = [l for l in lines if re.search(r"emulator|avd|qemu|hax|whpx|aehd|hypervisor|disk|space", l, re.I)
            and re.search(r"error|fatal|fail|terminat|not enough|insufficient|cannot|unable|warn", l, re.I)]
    return hits[-n:]


def doctor(log=print) -> dict:
    sdk, avd = sdk_path(), avd_home()
    info = {"sdk": str(sdk) if sdk else None, "avd_home": str(avd)}
    for drive in ("C:\\", "E:\\"):
        try:
            u = shutil.disk_usage(drive)
            log(f"free {drive:4} {gb(u.free)} of {gb(u.total)}")
            info[f"free_{drive[0]}"] = u.free
        except OSError:
            pass
    if sdk:
        n, b = size_of(sdk)
        log(f"SDK          {sdk}  ({gb(b)}, {n} files)")
        info["sdk_bytes"] = b
    else:
        log("SDK          not found")
    if avd.exists():
        n, b = size_of(avd)
        avds = [p.stem for p in avd.glob("*.ini")]
        log(f"AVD folder   {avd}  ({gb(b)}; phones: {', '.join(avds) or 'none'})")
        info["avd_bytes"] = b
    else:
        log(f"AVD folder   {avd} (missing)")
    log(f"ANDROID_AVD_HOME={_user_env('ANDROID_AVD_HOME') or '(not set)'}  ANDROID_HOME={_user_env('ANDROID_HOME') or '(not set)'}")
    if sdk and (sdk / "emulator" / "emulator.exe").exists():
        r = subprocess.run([str(sdk / "emulator" / "emulator.exe"), "-accel-check"], capture_output=True, text=True, timeout=60)
        acc = (r.stdout + r.stderr).strip().splitlines()
        log("accel check  " + " | ".join(acc[-3:]))
        r = subprocess.run([str(sdk / "emulator" / "emulator.exe"), "-list-avds"], capture_output=True, text=True,
                           timeout=60, env={**os.environ, "ANDROID_AVD_HOME": str(avd)})
        log("emulator sees " + (", ".join(r.stdout.split()) or "no phones"))
    log(f"open now     {', '.join(running()) or 'nothing (emulator and Android Studio closed)'}")
    errs = last_emulator_errors()
    log("last emulator error lines in Android Studio's log:" if errs else "no emulator error lines in Android Studio's log")
    for l in errs:
        log("  " + l[-300:])
    return info


def stop_adb(log=print):
    """adb keeps a background server running (started by Android Studio); its exe cannot be removed while it runs."""
    for exe in filter(None, [shutil.which("adb"), str(Path(os.environ.get("LOCALAPPDATA", "")) / "Android" / "Sdk" /
                                                       "platform-tools" / "adb.exe")]):
        if Path(exe).exists():
            subprocess.run([exe, "kill-server"], capture_output=True, timeout=30)
    subprocess.run(["taskkill", "/IM", "adb.exe", "/F"], capture_output=True)
    log("  stopped the adb background server")


def remove_tree(p: Path, log=print):
    import stat
    import time

    def onerror(func, path, exc):           # read-only files / a process letting go a moment later
        try:
            os.chmod(path, stat.S_IWRITE)
            func(path)
        except OSError:
            time.sleep(1)
            func(path)
    shutil.rmtree(p, onerror=onerror)
    log(f"  removed old {p}")


def _copy_verified(src: Path, dst: Path, log=print):
    n0, b0 = size_of(src)
    log(f"  copying {src} -> {dst} ({gb(b0)}, {n0} files)")
    shutil.copytree(src, dst, dirs_exist_ok=True)
    n1, b1 = size_of(dst)
    if n1 < n0 or b1 < b0:
        raise RuntimeError(f"copy incomplete ({n1}/{n0} files, {gb(b1)}/{gb(b0)}): nothing removed from C:")
    log(f"  verified {n1} files, {gb(b1)}")


OLD_SDKS = [r"C:\Users\{u}\AppData\Local\Android\Sdk"]


def fix_avds(log=print) -> int:
    """Point each phone's settings at the SDK where it now lives (skin, system image) and report what each one holds."""
    sdk, avd = sdk_path(), avd_home()
    if not sdk or not avd.exists():
        log("fix: SDK or phones folder not found")
        return 0
    user = os.environ.get("USERNAME", "")
    olds = [o.format(u=user) for o in OLD_SDKS] + [str(Path(os.environ.get("LOCALAPPDATA", "")) / "Android" / "Sdk")]
    olds = sorted({v for o in olds for v in (o, o.replace("\\", "/"), o.replace("\\", "\\\\"))}, key=len, reverse=True)
    fixed = 0
    for ini in sorted(avd.glob("*.ini")):
        top = ini.read_text(encoding="utf-8", errors="replace")
        log(f"phone {ini.stem}: " + " | ".join(l.strip() for l in top.splitlines() if l.strip()))
        folder = avd / (ini.stem + ".avd")
        new_top = re.sub(r"(?m)^path=.*$", lambda m: f"path={folder}", top)
        if "path=" not in top:
            new_top = f"path={folder}\n" + new_top
        if new_top != top:
            ini.write_text(new_top, encoding="utf-8")
            log("  fixed path= line")
        if not folder.exists():
            log(f"  folder {folder} is MISSING")
            continue
        log(f"  files: {', '.join(sorted(p.name for p in folder.iterdir()))}")
        for name in ("config.ini", "hardware-qemu.ini"):
            f = folder / name
            if not f.exists():
                if name == "config.ini":
                    log("  config.ini is MISSING")
                continue
            txt = f.read_text(encoding="utf-8", errors="replace")
            new = txt
            for o in olds:
                new = re.sub(re.escape(o), lambda m: str(sdk) if "\\" in o else str(sdk).replace("\\", "/"), new, flags=re.I)
            if name == "config.ini":
                m = re.search(r"(?m)^skin\.path\s*=\s*(.+)$", new)
                if m:
                    sp = m.group(1).strip()
                    if sp not in ("_no_skin",) and not Path(sp).is_absolute():
                        cand = sdk / "skins" / sp
                        sp_new = str(cand) if cand.exists() else "_no_skin"
                    elif sp != "_no_skin" and not Path(sp).exists():
                        cand = sdk / "skins" / re.split(r"[\\/]", sp.rstrip("\\/"))[-1]
                        sp_new = str(cand) if cand.exists() else "_no_skin"
                    else:
                        sp_new = sp
                    if sp_new != sp:
                        new = new.replace(m.group(0), f"skin.path={sp_new}")
                        if sp_new == "_no_skin":
                            new = re.sub(r"(?m)^skin\.name\s*=.*$", "skin.name=1080x2400", new)
                keys = ("image.sysdir.1", "skin.name", "skin.path", "tag.id", "abi.type", "hw.gpu.mode", "disk.dataPartition.size")
                for k in keys:
                    mm = re.search(rf"(?m)^{re.escape(k)}\s*=\s*(.*)$", new)
                    log(f"  {k} = {mm.group(1).strip() if mm else '(none)'}")
                sd = re.search(r"(?m)^image\.sysdir\.1\s*=\s*(.*)$", new)
                if sd:
                    sysdir = Path(sd.group(1).strip().replace("/", os.sep))
                    if not sysdir.is_absolute():
                        sysdir = sdk / sysdir
                    log(f"  system image {'found' if sysdir.exists() else 'MISSING'}: {sysdir}")
            if new != txt:
                f.write_text(new, encoding="utf-8")
                fixed += 1
                log(f"  updated {name}")
    log(f"fix done: {fixed} settings files updated")
    return fixed


def move(to: str, log=print) -> bool:
    target = Path(to.replace("/", os.sep))
    if not target.is_absolute():
        log(f"target must be a full path like E:/Android (got {to!r})")
        return False
    busy = running()
    if busy:
        log(f"close these first, then rerun: {', '.join(busy)}")
        return False
    sdk, avd = sdk_path(), avd_home()
    new_sdk, new_avd = target / "Sdk", target / "avd"
    need = 0
    if sdk and sdk.resolve() != new_sdk.resolve():
        need += size_of(sdk)[1]
    if avd.exists() and avd.resolve() != new_avd.resolve():
        need += size_of(avd)[1]
    free = shutil.disk_usage(target.anchor).free
    if need * 1.1 > free:
        log(f"not enough space on {target.anchor}: need {gb(need)}, free {gb(free)}")
        return False
    target.mkdir(parents=True, exist_ok=True)
    # 1. virtual phones
    if avd.exists() and avd.resolve() != new_avd.resolve():
        _copy_verified(avd, new_avd, log)
        for ini in new_avd.glob("*.ini"):            # each phone's .ini holds the absolute path of its folder
            txt = ini.read_text(encoding="utf-8", errors="replace")
            new_path = f"path={new_avd / (ini.stem + '.avd')}"
            new_rel = f"path.rel=avd\\{ini.stem}.avd"
            txt = re.sub(r"(?m)^path=.*$", lambda m: new_path, txt)          # lambdas: Windows paths hold backslashes
            txt = re.sub(r"(?m)^path\.rel=.*$", lambda m: new_rel, txt)
            ini.write_text(txt, encoding="utf-8")
        remove_tree(avd, log)
    _set_user_env("ANDROID_AVD_HOME", str(new_avd))
    # 2. SDK (resumable: a finished copy on the target is only cleaned up)
    if sdk and sdk.resolve() != new_sdk.resolve():
        if not (new_sdk / "emulator" / "emulator.exe").exists() or size_of(new_sdk)[1] < size_of(sdk)[1]:
            _copy_verified(sdk, new_sdk, log)
        else:
            log(f"  {new_sdk} already holds the full SDK")
        stop_adb(log)
        remove_tree(sdk, log)
    if new_sdk.exists():
        _set_user_env("ANDROID_HOME", str(new_sdk))
        _set_user_env("ANDROID_SDK_ROOT", str(new_sdk))
        for opt in studio_options():                 # Android Studio's own SDK location setting
            txt = opt.read_text(encoding="utf-8", errors="replace")
            if "android.sdk.path" in txt:
                txt = re.sub(r'(name="android\.sdk\.path"\s+value=")[^"]+(")', lambda m: m.group(1) +
                             str(new_sdk).replace("\\", "/") + m.group(2), txt)
                opt.write_text(txt, encoding="utf-8")
                log(f"  Android Studio SDK path updated in {opt}")
    log("  set ANDROID_AVD_HOME / ANDROID_HOME / ANDROID_SDK_ROOT for your user (new windows pick them up)")
    # 3. check
    emu = new_sdk / "emulator" / "emulator.exe"
    if emu.exists():
        r = subprocess.run([str(emu), "-list-avds"], capture_output=True, text=True, timeout=60,
                           env={**os.environ, "ANDROID_AVD_HOME": str(new_avd), "ANDROID_HOME": str(new_sdk),
                                "ANDROID_SDK_ROOT": str(new_sdk)})
        log("emulator now sees: " + (", ".join(r.stdout.split()) or "NO PHONES (tell Claude)"))
    log(f"adb is now at {new_sdk / 'platform-tools' / 'adb.exe'} (use this folder in PATH)")
    return True


def _recycle(paths: list[Path]) -> bool:
    """Send files/folders to the Windows Recycle Bin (undoable) instead of deleting them outright."""
    import ctypes
    from ctypes import wintypes

    class SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [("hwnd", wintypes.HWND), ("wFunc", wintypes.UINT), ("pFrom", wintypes.LPCWSTR),
                    ("pTo", wintypes.LPCWSTR), ("fFlags", ctypes.c_uint16), ("fAnyOperationsAborted", wintypes.BOOL),
                    ("hNameMappings", ctypes.c_void_p), ("lpszProgressTitle", wintypes.LPCWSTR)]
    FO_DELETE, FOF_SILENT, FOF_NOCONFIRMATION, FOF_ALLOWUNDO, FOF_NOERRORUI = 3, 4, 16, 64, 1024
    src = "".join(str(p) + "\0" for p in paths) + "\0"
    op = SHFILEOPSTRUCTW(None, FO_DELETE, src, None, FOF_SILENT | FOF_NOCONFIRMATION | FOF_ALLOWUNDO | FOF_NOERRORUI,
                         False, None, None)
    return ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op)) == 0 and not op.fAnyOperationsAborted


def clean(log=print) -> bool:
    """Remove the emulator (phones, system images, emulator, build tools) but keep adb (platform-tools), which
    the phone connection needs. Everything goes to the Recycle Bin, so it can be restored until emptied."""
    busy = running()
    if busy:
        log(f"close these first, then rerun: {', '.join(busy)}")
        return False
    sdk, avd = sdk_path(), avd_home()
    targets: list[Path] = []
    stray = Path(__file__).resolve().parents[1] / "Android"          # copy left by the first move attempt
    if stray.exists():
        targets.append(stray)
    if avd.exists():
        targets.append(avd)
    if sdk and sdk.exists():
        targets += [p for p in sdk.iterdir() if p.name.lower() != "platform-tools"]
    local_google = Path(os.environ.get("LOCALAPPDATA", "")) / "Google"
    targets += [Path(p) for p in glob.glob(str(local_google / "AndroidStudio*"))]   # Studio caches/logs on C:
    if not targets:
        log("nothing to clean")
        return True
    total = 0
    for t in targets:
        b = size_of(t)[1] if t.is_dir() else t.stat().st_size
        total += b
        log(f"  to Recycle Bin: {t}  ({gb(b)})")
    subprocess.run([str(sdk / "platform-tools" / "adb.exe"), "kill-server"], capture_output=True) if sdk else None
    ok = _recycle(targets)
    left = [t for t in targets if t.exists()]
    for t in left:
        log(f"  could not move: {t}")
    try:                                               # the phones folder setting is no longer needed
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment", 0, winreg.KEY_SET_VALUE) as k:
            winreg.DeleteValue(k, "ANDROID_AVD_HOME")
        log("  removed ANDROID_AVD_HOME")
    except OSError:
        pass
    log(f"moved {gb(total)} to the Recycle Bin ({'all' if ok and not left else 'partly'}); "
        f"kept adb at {sdk / 'platform-tools' if sdk else '?'}")
    return ok and not left
