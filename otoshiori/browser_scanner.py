"""Windows local browser auto-scanner (registry + common paths) with cache & manual refresh."""

from __future__ import annotations

from dataclasses import asdict, dataclass
import json
import os
from pathlib import Path
import re
import sys


@dataclass
class BrowserEntry:
    name: str
    path: str
    exe_name: str
    is_default: bool = False

    def display_label(self, default_suffix: str = "★") -> str:
        prefix = f"{default_suffix} " if self.is_default else ""
        return f"{prefix}{self.name} ({self.exe_name})"


_CMD_EXE_RE = re.compile(r'^\s*(?:"([^"]+\.exe)"|([^\s"]+\.exe))', re.IGNORECASE)

_KNOWN_BROWSER_PATHS: list[tuple[str, str]] = [
    ("Microsoft Edge", r"Microsoft\Edge\Application\msedge.exe"),
    ("Google Chrome", r"Google\Chrome\Application\chrome.exe"),
    ("Mozilla Firefox", r"Mozilla Firefox\firefox.exe"),
    ("Brave", r"BraveSoftware\Brave-Browser\Application\brave.exe"),
    ("Vivaldi", r"Vivaldi\Application\vivaldi.exe"),
    ("Opera", r"Programs\Opera\opera.exe"),
    ("Opera GX", r"Programs\Opera GX\opera.exe"),
    ("CentBrowser", r"CentBrowser\Application\chrome.exe"),
]


def extract_exe_from_command(cmd_str: str) -> str:
    m = _CMD_EXE_RE.match(cmd_str or "")
    if not m:
        return ""
    candidate = (m.group(1) or m.group(2) or "").strip()
    if candidate and Path(candidate).is_file():
        return str(Path(candidate).resolve())
    return ""


def _detect_default_https_exe() -> str:
    """Resolve system default HTTPS browser executable path via UserChoice ProgId."""
    if sys.platform != "win32":
        return ""
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\Shell\Associations\UrlAssociations\https\UserChoice",
        ) as key:
            prog_id, _ = winreg.QueryValueEx(key, "ProgId")
        if not prog_id:
            return ""
        for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            try:
                with winreg.OpenKey(
                    root, rf"Software\Classes\{prog_id}\shell\open\command"
                ) as ckey:
                    cmd, _ = winreg.QueryValueEx(ckey, "")
                    exe = extract_exe_from_command(str(cmd))
                    if exe:
                        return exe
            except OSError:
                continue
    except Exception:
        pass
    return ""


def scan_installed_browsers() -> list[BrowserEntry]:
    """Scan Windows StartMenuInternet registry keys + common install folders."""
    found_by_lower_path: dict[str, BrowserEntry] = {}
    default_exe = _detect_default_https_exe()
    default_lower = default_exe.lower() if default_exe else ""

    if sys.platform == "win32":
        try:
            import winreg

            reg_locations = [
                (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Clients\StartMenuInternet"),
                (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Clients\StartMenuInternet"),
                (
                    winreg.HKEY_LOCAL_MACHINE,
                    r"SOFTWARE\WOW6432Node\Clients\StartMenuInternet",
                ),
            ]
            for hive, base_subkey in reg_locations:
                try:
                    with winreg.OpenKey(hive, base_subkey) as base_key:
                        idx = 0
                        while True:
                            try:
                                sub_name = winreg.EnumKey(base_key, idx)
                                idx += 1
                            except OSError:
                                break
                            # Ignore legacy Internet Explorer
                            if "iexplore" in sub_name.lower():
                                continue
                            disp_name = sub_name
                            try:
                                with winreg.OpenKey(
                                    hive, rf"{base_subkey}\{sub_name}"
                                ) as sk:
                                    val, _ = winreg.QueryValueEx(sk, "")
                                    if val:
                                        disp_name = str(val).strip()
                            except OSError:
                                pass
                            try:
                                with winreg.OpenKey(
                                    hive,
                                    rf"{base_subkey}\{sub_name}\shell\open\command",
                                ) as ck:
                                    cmd, _ = winreg.QueryValueEx(ck, "")
                                    exe = extract_exe_from_command(str(cmd))
                                    if exe and "iexplore.exe" not in exe.lower():
                                        k = exe.lower()
                                        if k not in found_by_lower_path:
                                            found_by_lower_path[k] = BrowserEntry(
                                                name=disp_name,
                                                path=exe,
                                                exe_name=Path(exe).name,
                                                is_default=(k == default_lower),
                                            )
                            except OSError:
                                pass
                except OSError:
                    continue
        except Exception:
            pass

    # Fallback scan across standard Windows directories
    roots = [
        os.environ.get("ProgramFiles", ""),
        os.environ.get("ProgramFiles(x86)", ""),
        os.environ.get("LOCALAPPDATA", ""),
    ]
    for label, rel_path in _KNOWN_BROWSER_PATHS:
        for r in roots:
            if not r:
                continue
            cand = Path(r) / rel_path
            if cand.is_file():
                resolved = str(cand.resolve())
                k = resolved.lower()
                if k not in found_by_lower_path:
                    found_by_lower_path[k] = BrowserEntry(
                        name=label,
                        path=resolved,
                        exe_name=cand.name,
                        is_default=(k == default_lower),
                    )

    # Ensure default HTTPS browser is included even if registered outside StartMenuInternet
    if default_exe and default_lower not in found_by_lower_path:
        p = Path(default_exe)
        if p.is_file():
            found_by_lower_path[default_lower] = BrowserEntry(
                name=p.stem.capitalize(),
                path=default_exe,
                exe_name=p.name,
                is_default=True,
            )

    entries = list(found_by_lower_path.values())
    entries.sort(key=lambda b: (0 if b.is_default else 1, b.name.lower()))
    return entries


def serialize_browsers(entries: list[BrowserEntry]) -> str:
    return json.dumps([asdict(e) for e in entries], ensure_ascii=False)


def deserialize_browsers(raw_json: str) -> list[BrowserEntry]:
    if not raw_json:
        return []
    try:
        arr = json.loads(raw_json)
        if not isinstance(arr, list):
            return []
        out: list[BrowserEntry] = []
        for item in arr:
            if isinstance(item, dict) and item.get("path"):
                out.append(
                    BrowserEntry(
                        name=str(item.get("name") or Path(item["path"]).stem),
                        path=str(item["path"]),
                        exe_name=str(
                            item.get("exe_name") or Path(item["path"]).name
                        ),
                        is_default=bool(item.get("is_default", False)),
                    )
                )
        return out
    except Exception:
        return []
