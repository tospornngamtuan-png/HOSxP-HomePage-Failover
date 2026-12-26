from __future__ import annotations

import ctypes
import json
import os
import queue
import subprocess
import sys
import threading
import time
import tkinter as tk
from ctypes import wintypes
from pathlib import Path
from tkinter import messagebox, ttk
from typing import Any, Callable
from urllib.parse import urlsplit


APP_NAME = "HOSxP Home Page Failover"
CONFIG_PATH = Path(os.environ.get("APPDATA", Path.home())) / "HOSxPHomePageFailover" / "settings.json"
SYS_VAR_URL_KEY = "WEB_ANNOUNCE_URL"
SYS_VAR_WELCOME_PAGE_KEY = "welcome_page"
SYS_VAR_ENABLED_KEY = "use_web_announce"
SYS_VAR_ENABLED_VALUE = "Y"
AUTOSTART_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
AUTOSTART_VALUE_NAME = "HOSxPHomePageFailover"
MAX_PC_COUNT = 10


class DataBlob(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_byte))]


def _crypt(data: bytes, protect: bool) -> bytes:
    if os.name != "nt":
        raise OSError("การเข้ารหัสรหัสผ่านรองรับเฉพาะ Windows")

    source_buffer = ctypes.create_string_buffer(data)
    source = DataBlob(len(data), ctypes.cast(source_buffer, ctypes.POINTER(ctypes.c_byte)))
    destination = DataBlob()
    crypt32 = ctypes.windll.crypt32
    crypt_function = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
    blob_pointer = ctypes.POINTER(DataBlob)
    if protect:
        crypt_function.argtypes = [
            blob_pointer,
            wintypes.LPCWSTR,
            blob_pointer,
            wintypes.LPVOID,
            wintypes.LPVOID,
            wintypes.DWORD,
            blob_pointer,
        ]
    else:
        crypt_function.argtypes = [
            blob_pointer,
            ctypes.POINTER(wintypes.LPWSTR),
            blob_pointer,
            wintypes.LPVOID,
            wintypes.LPVOID,
            wintypes.DWORD,
            blob_pointer,
        ]
    crypt_function.restype = wintypes.BOOL
    if protect:
        success = crypt_function(ctypes.byref(source), "HOSxP Home Page Failover", None, None, None, 0x1, ctypes.byref(destination))
    else:
        success = crypt_function(ctypes.byref(source), None, None, None, None, 0x1, ctypes.byref(destination))
    if not success:
        raise ctypes.WinError()
    try:
        return ctypes.string_at(destination.pbData, destination.cbData)
    finally:
        local_free = ctypes.windll.kernel32.LocalFree
        local_free.argtypes = [wintypes.HLOCAL]
        local_free.restype = wintypes.HLOCAL
        local_free(ctypes.cast(destination.pbData, wintypes.HLOCAL))


def protect_password(password: str) -> str:
    import base64

    return base64.b64encode(_crypt(password.encode("utf-8"), True)).decode("ascii")


def unprotect_password(encoded: str) -> str:
    import base64

    return _crypt(base64.b64decode(encoded), False).decode("utf-8")


def validate_database_config(config: dict[str, Any]) -> None:
    required_fields = ("db_host", "db_name", "db_user")
    missing = [field for field in required_fields if not str(config.get(field, "")).strip()]
    if missing:
        raise ValueError("กรุณากรอก Host, Database และ Username ของ MySQL")
    try:
        port = int(config.get("db_port", "3306"))
    except (TypeError, ValueError) as exc:
        raise ValueError("MySQL port ต้องเป็นตัวเลข") from exc
    if not 1 <= port <= 65535:
        raise ValueError("MySQL port ต้องอยู่ระหว่าง 1 ถึง 65535")


def validate_config(config: dict[str, Any]) -> None:
    validate_database_config(config)
    pc_urls = [
        str(config.get(f"pc{index}_url") or "").strip()
        for index in range(1, MAX_PC_COUNT + 1)
    ]
    if not any(pc_urls):
        raise ValueError("กรุณากรอก IP ของ PC อย่างน้อย 1 เครื่อง")
    for index, url in enumerate(pc_urls, start=1):
        if not url:
            continue
        validate_pc_url(url, index)
    try:
        interval = int(config.get("interval", "10"))
    except (TypeError, ValueError) as exc:
        raise ValueError("ช่วงเวลาตรวจสอบต้องเป็นตัวเลข") from exc
    if not 5 <= interval <= 3600:
        raise ValueError("ช่วงเวลาตรวจสอบต้องอยู่ระหว่าง 5 ถึง 3600 วินาที")


def validate_pc_url(url: str, index: int) -> str:
    normalized = url.strip()
    try:
        parsed = urlsplit(normalized)
        port = parsed.port
    except ValueError as exc:
        raise ValueError(f"URL ของ PC{index} ไม่ถูกต้อง") from exc
    if (
        parsed.scheme not in ("http", "https")
        or not parsed.hostname
        or any(character.isspace() for character in normalized)
        or (port is not None and not 1 <= port <= 65535)
    ):
        raise ValueError(
            f"URL ของ PC{index} ต้องเป็น URL เต็ม เช่น http://172.16.12.251/pthos"
        )
    return normalized


def normalize_config(config: dict[str, Any]) -> dict[str, Any]:
    normalized = config.copy()
    legacy_path = str(normalized.get("url_path") or "/pthos")
    for index, legacy_key in ((1, "primary_ip"), (2, "backup_ip")):
        pc_key = f"pc{index}_url"
        if pc_key not in normalized:
            legacy_ip = str(normalized.get(legacy_key) or "").strip()
            normalized[pc_key] = f"http://{legacy_ip}{legacy_path}" if legacy_ip else ""
    for index in range(1, MAX_PC_COUNT + 1):
        key = f"pc{index}_url"
        normalized[key] = str(normalized.get(key) or "")
    normalized.pop("primary_ip", None)
    normalized.pop("backup_ip", None)
    normalized.pop("url_path", None)
    return normalized


def configured_hosts(config: dict[str, Any]) -> list[tuple[str, str, str]]:
    return [
        (f"PC{index}", url, urlsplit(url).hostname or "")
        for index in range(1, MAX_PC_COUNT + 1)
        if (url := str(config.get(f"pc{index}_url") or "").strip())
    ]


def choose_priority_host(
    hosts: list[tuple[str, str, str]], ping: Callable[[str], bool]
) -> tuple[str, str] | None:
    for pc_name, url, hostname in hosts:
        if ping(hostname):
            return pc_name, url
    return None


def windows_startup_enabled() -> bool:
    if os.name != "nt":
        return False
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, AUTOSTART_RUN_KEY) as key:
            winreg.QueryValueEx(key, AUTOSTART_VALUE_NAME)
    except FileNotFoundError:
        return False
    return True


def set_windows_startup(enabled: bool) -> None:
    if os.name != "nt":
        raise OSError("การตั้งค่าเริ่มพร้อม Windows รองรับเฉพาะ Windows")
    import winreg

    if enabled:
        if getattr(sys, "frozen", False):
            command = subprocess.list2cmdline([sys.executable])
        else:
            command = subprocess.list2cmdline(
                [sys.executable, str(Path(__file__).resolve())]
            )
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, AUTOSTART_RUN_KEY) as key:
            winreg.SetValueEx(key, AUTOSTART_VALUE_NAME, 0, winreg.REG_SZ, command)
        return

    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, AUTOSTART_RUN_KEY, 0, winreg.KEY_SET_VALUE
        ) as key:
            winreg.DeleteValue(key, AUTOSTART_VALUE_NAME)
    except FileNotFoundError:
        pass


def monitor_configuration_error(config: dict[str, Any]) -> str | None:
    try:
        validate_config(config)
    except ValueError as exc:
        return str(exc)
    return None


def ping_host(host: str, timeout_ms: int = 1500) -> bool:
    try:
        result = subprocess.run(
            ["ping", "-n", "1", "-w", str(timeout_ms), host],
            capture_output=True,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            timeout=(timeout_ms / 1000) + 2,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0


def _connect_database(config: dict[str, Any]):
    import mysql.connector

    return mysql.connector.connect(
        host=config["db_host"].strip(),
        port=int(config.get("db_port", "3306")),
        database=config["db_name"].strip(),
        user=config["db_user"].strip(),
        password=config["db_password"],
        connection_timeout=5,
    )


def _read_sys_var(cursor: Any, sys_name: str) -> str | None:
    cursor.execute(
        "SELECT sys_value FROM sys_var WHERE sys_name = %s LIMIT 2",
        (sys_name,),
    )
    rows = cursor.fetchall()
    if len(rows) > 1:
        raise RuntimeError(f"พบ sys_var ชื่อ {sys_name} มากกว่า 1 แถว")
    return rows[0][0] if rows else None


def read_homepage_settings(config: dict[str, Any]) -> dict[str, str | None]:
    connection = _connect_database(config)
    try:
        cursor = connection.cursor()
        try:
            return {
                "url": _read_sys_var(cursor, SYS_VAR_URL_KEY),
                "welcome_page": _read_sys_var(cursor, SYS_VAR_WELCOME_PAGE_KEY),
                "enabled": _read_sys_var(cursor, SYS_VAR_ENABLED_KEY),
            }
        finally:
            cursor.close()
    finally:
        connection.close()


def update_homepage_settings(config: dict[str, Any], desired_url: str) -> dict[str, Any]:
    connection = _connect_database(config)
    cursor = None
    try:
        cursor = connection.cursor()
        current_url = _read_sys_var(cursor, SYS_VAR_URL_KEY)
        if current_url is None:
            raise RuntimeError(f"ไม่พบ sys_var ชื่อ {SYS_VAR_URL_KEY}; ยังไม่ได้อัปเดต URL")
        current_welcome_page = _read_sys_var(cursor, SYS_VAR_WELCOME_PAGE_KEY)
        if current_welcome_page is None:
            raise RuntimeError(
                f"ไม่พบ sys_var ชื่อ {SYS_VAR_WELCOME_PAGE_KEY}; ยังไม่ได้อัปเดต URL"
            )
        current_enabled = _read_sys_var(cursor, SYS_VAR_ENABLED_KEY)

        url_changed = current_url != desired_url
        if url_changed:
            cursor.execute(
                "UPDATE sys_var SET sys_value = %s "
                "WHERE sys_name = %s AND sys_value <=> %s",
                (desired_url, SYS_VAR_URL_KEY, current_url),
            )
            if cursor.rowcount != 1:
                raise RuntimeError("อัปเดต URL ไม่สำเร็จ: แถว URL เปลี่ยนระหว่างดำเนินการ")

        welcome_page_changed = current_welcome_page != desired_url
        if welcome_page_changed:
            cursor.execute(
                "UPDATE sys_var SET sys_value = %s "
                "WHERE sys_name = %s AND sys_value <=> %s",
                (desired_url, SYS_VAR_WELCOME_PAGE_KEY, current_welcome_page),
            )
            if cursor.rowcount != 1:
                raise RuntimeError(
                    "อัปเดต welcome_page ไม่สำเร็จ: แถวเปลี่ยนระหว่างดำเนินการ"
                )

        enabled_changed = current_enabled != SYS_VAR_ENABLED_VALUE
        if current_enabled is None:
            cursor.execute(
                "INSERT INTO sys_var (sys_name, sys_value) VALUES (%s, %s)",
                (SYS_VAR_ENABLED_KEY, SYS_VAR_ENABLED_VALUE),
            )
        elif enabled_changed:
            cursor.execute(
                "UPDATE sys_var SET sys_value = %s "
                "WHERE sys_name = %s AND sys_value <=> %s",
                (SYS_VAR_ENABLED_VALUE, SYS_VAR_ENABLED_KEY, current_enabled),
            )
            if cursor.rowcount != 1:
                raise RuntimeError(
                    "เปิดใช้งานหน้าเว็บไม่สำเร็จ: แถว use_web_announce เปลี่ยนระหว่างดำเนินการ"
                )

        connection.commit()
        return {
            "url": desired_url,
            "welcome_page": desired_url,
            "enabled": SYS_VAR_ENABLED_VALUE,
            "url_changed": url_changed,
            "welcome_page_changed": welcome_page_changed,
            "enabled_changed": enabled_changed,
        }
    except Exception:
        connection.rollback()
        raise
    finally:
        if cursor is not None:
            cursor.close()
        connection.close()


def test_database_connection(config: dict[str, Any]) -> dict[str, str | None]:
    return read_homepage_settings(config)


def load_config() -> dict[str, Any] | None:
    if not CONFIG_PATH.exists():
        return None
    with CONFIG_PATH.open("r", encoding="utf-8") as config_file:
        config = json.load(config_file)
    config["db_password"] = unprotect_password(config.pop("protected_password", ""))
    return config


def save_config(config: dict[str, Any]) -> None:
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    saved = {key: value for key, value in config.items() if key != "db_password"}
    saved["protected_password"] = protect_password(config["db_password"])
    temporary_path = CONFIG_PATH.with_suffix(".tmp")
    with temporary_path.open("w", encoding="utf-8") as config_file:
        json.dump(saved, config_file, ensure_ascii=False, indent=2)
    temporary_path.replace(CONFIG_PATH)


class FailoverApp:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.root.title(APP_NAME)
        self.root.geometry("580x510")
        self.root.minsize(520, 460)
        self.events: queue.Queue[tuple[str, Any]] = queue.Queue()
        self.stop_event = threading.Event()
        self.worker: threading.Thread | None = None
        self.config: dict[str, Any] | None = None
        self.settings_window: tk.Toplevel | None = None
        self.settings_vars: dict[str, tk.StringVar] = {}
        self.settings_test_button: ttk.Button | None = None
        self.settings_test_status: tk.StringVar | None = None
        self.monitoring = False
        self.status_var = tk.StringVar(value="กรุณาตั้งค่า MySQL ก่อนเริ่มใช้งาน")
        self.host_label_var = tk.StringVar(value="MySQL Host / Database")
        self.host_var = tk.StringVar(value="ยังไม่ทราบ")
        self.url_label_var = tk.StringVar(value="สถานะ URL หน้าเว็บ")
        self.url_var = tk.StringVar(value="ยังไม่ได้ตรวจสอบ")
        self.welcome_page_var = tk.StringVar(value="ยังไม่ได้ตรวจสอบ")
        self.enabled_var = tk.StringVar(value="ยังไม่ได้ตรวจสอบ")
        self.autostart_var = tk.BooleanVar(value=windows_startup_enabled())
        self._build_ui()
        self._load_saved_settings()
        if self.autostart_var.get():
            self.root.after(500, self._start_monitor)
        self.root.after(200, self._process_events)
        self.root.protocol("WM_DELETE_WINDOW", self._close)

    def _build_ui(self) -> None:
        container = ttk.Frame(self.root, padding=20)
        container.pack(fill="both", expand=True)
        container.columnconfigure(0, weight=1)

        ttk.Label(
            container, text="สถานะระบบ Home Page", font=("TkDefaultFont", 15, "bold")
        ).grid(row=0, column=0, sticky="w", pady=(0, 14))
        ttk.Label(container, textvariable=self.status_var, font=("TkDefaultFont", 11, "bold")).grid(
            row=1, column=0, sticky="w", pady=4
        )
        ttk.Label(container, textvariable=self.host_label_var).grid(
            row=2, column=0, sticky="w", pady=(10, 0)
        )
        ttk.Label(container, textvariable=self.host_var, font=("TkDefaultFont", 12, "bold")).grid(
            row=3, column=0, sticky="w"
        )
        ttk.Label(container, textvariable=self.url_label_var).grid(
            row=4, column=0, sticky="w", pady=(10, 0)
        )
        ttk.Label(container, textvariable=self.url_var, wraplength=510).grid(
            row=5, column=0, sticky="w"
        )
        ttk.Label(container, text="URL หน้า welcome_page").grid(
            row=6, column=0, sticky="w", pady=(8, 0)
        )
        ttk.Label(container, textvariable=self.welcome_page_var, wraplength=510).grid(
            row=7, column=0, sticky="w"
        )
        ttk.Label(container, text="สถานะเปิดใช้งานหน้าเว็บ (use_web_announce)").grid(
            row=8, column=0, sticky="w", pady=(8, 0)
        )
        ttk.Label(
            container, textvariable=self.enabled_var, font=("TkDefaultFont", 10, "bold")
        ).grid(row=9, column=0, sticky="w")
        buttons = ttk.Frame(container)
        buttons.grid(row=10, column=0, sticky="ew", pady=(16, 8))
        self.start_button = ttk.Button(
            buttons, text="เริ่มตรวจสอบ", command=self._start_monitor, state="disabled"
        )
        self.start_button.pack(side="left", padx=(0, 6))
        self.stop_button = ttk.Button(
            buttons, text="หยุด", command=self._stop_monitor, state="disabled"
        )
        self.stop_button.pack(side="left", padx=6)
        self.settings_button = ttk.Button(
            buttons, text="ตั้งค่า / ทดสอบการเชื่อมต่อ", command=self._open_settings
        )
        self.settings_button.pack(side="right")
        ttk.Checkbutton(
            container,
            text="เปิดโปรแกรมและเริ่มตรวจสอบอัตโนมัติเมื่อเข้า Windows",
            variable=self.autostart_var,
            command=self._toggle_autostart,
        ).grid(row=11, column=0, sticky="w", pady=(2, 6))

        self.log = tk.Text(container, height=6, state="disabled", wrap="word")
        self.log.grid(row=12, column=0, sticky="nsew", pady=(4, 0))
        container.rowconfigure(12, weight=1)

    def _toggle_autostart(self) -> None:
        enabled = self.autostart_var.get()
        if enabled and self.config is not None:
            error = monitor_configuration_error(self.config)
            if error is not None:
                self.autostart_var.set(False)
                messagebox.showerror("ยังเปิดเริ่มพร้อม Windows ไม่ได้", error)
                return
        elif enabled:
            self.autostart_var.set(False)
            messagebox.showerror(
                "ยังเปิดเริ่มพร้อม Windows ไม่ได้",
                "กรุณาบันทึกการตั้งค่า MySQL และ URL ของ PC อย่างน้อย 1 เครื่องก่อน",
            )
            return
        try:
            set_windows_startup(enabled)
        except Exception as exc:
            self.autostart_var.set(not enabled)
            messagebox.showerror("ตั้งค่าเริ่มพร้อม Windows ไม่สำเร็จ", str(exc))
            return
        self._log(
            "INFO",
            "เปิดเริ่มพร้อม Windows แล้ว" if enabled else "ปิดเริ่มพร้อม Windows แล้ว",
        )
        if enabled:
            self._start_monitor()

    def _open_settings(self) -> None:
        if self.settings_window is not None and self.settings_window.winfo_exists():
            self.settings_window.lift()
            return
        window = tk.Toplevel(self.root)
        self.settings_window = window
        window.title("ตั้งค่าการเชื่อมต่อ")
        window.geometry("780x800")
        window.minsize(700, 650)
        window.transient(self.root)
        window.protocol("WM_DELETE_WINDOW", self._close_settings)
        container = ttk.Frame(window, padding=14)
        container.pack(fill="both", expand=True)
        container.columnconfigure(1, weight=1)

        fields = [
            ("db_host", "MySQL Host/IP", "localhost"),
            ("db_port", "MySQL Port", "3306"),
            ("db_name", "Database", ""),
            ("db_user", "Username", ""),
            ("db_password", "Password", ""),
            *[
                (f"pc{index}_url", f"PC{index} - ลำดับที่ {index} (URL เต็ม)", "")
                for index in range(1, MAX_PC_COUNT + 1)
            ],
            ("interval", "ตรวจสอบทุก (วินาที)", "10"),
        ]
        initial = self.config or {}
        self.settings_vars = {}
        for row, (key, label, default) in enumerate(fields):
            ttk.Label(container, text=label).grid(
                row=row, column=0, sticky="w", padx=(0, 12), pady=4
            )
            variable = tk.StringVar(value=str(initial.get(key, default)))
            self.settings_vars[key] = variable
            entry = ttk.Entry(
                container, textvariable=variable, show="*" if key == "db_password" else ""
            )
            entry.grid(row=row, column=1, sticky="ew", pady=4)

        ttk.Label(
            container,
            text="กรอก URL เต็มแยกแต่ละเครื่อง เช่น http://172.16.12.251/pthos\n"
            "ระบบ ping ตามลำดับ PC1 → PC10 แล้วใช้ URL ของเครื่องแรกที่ตอบสนอง",
            justify="left",
            wraplength=610,
        ).grid(row=len(fields), column=0, columnspan=2, sticky="w", pady=(8, 10))

        buttons = ttk.Frame(container)
        buttons.grid(row=len(fields) + 1, column=0, columnspan=2, sticky="ew")
        self.settings_test_button = ttk.Button(
            buttons, text="ทดสอบ MySQL", command=self._test_database
        )
        self.settings_test_button.pack(side="left", padx=(0, 6))
        ttk.Button(buttons, text="บันทึกการตั้งค่า", command=self._save_settings).pack(
            side="left", padx=6
        )
        ttk.Button(buttons, text="ปิด", command=self._close_settings).pack(
            side="right", padx=(6, 0)
        )
        self.settings_test_status = tk.StringVar(value="")
        ttk.Label(container, textvariable=self.settings_test_status, wraplength=610).grid(
            row=len(fields) + 2, column=0, columnspan=2, sticky="w", pady=(8, 0)
        )

    def _close_settings(self) -> None:
        if self.settings_window is not None and self.settings_window.winfo_exists():
            self.settings_window.destroy()
        self.settings_window = None
        self.settings_vars = {}
        self.settings_test_button = None
        self.settings_test_status = None

    def _collect_config(
        self,
        variables: dict[str, tk.StringVar] | None = None,
        require_failover: bool = True,
    ) -> dict[str, Any]:
        selected_vars = variables if variables is not None else self.settings_vars
        config = {key: variable.get().strip() for key, variable in selected_vars.items()}
        if require_failover:
            validate_config(config)
        else:
            validate_database_config(config)
        return config

    def _load_saved_settings(self) -> None:
        try:
            config = load_config()
        except Exception as exc:
            self._log("ERROR", f"โหลดการตั้งค่าไม่สำเร็จ: {exc}")
            return
        if config is None:
            return
        config = normalize_config(config)
        try:
            validate_database_config(config)
        except ValueError:
            return
        self.config = config
        error = monitor_configuration_error(config)
        self.start_button.configure(state="normal" if error is None else "disabled")
        self.status_var.set(
            "บันทึกการตั้งค่าแล้ว • ยังไม่ได้ทดสอบการเชื่อมต่อ"
            if error is None
            else "ตั้งค่า MySQL แล้ว • " + error
        )

    def _save_settings(self) -> None:
        if self.monitoring:
            messagebox.showerror("กำลังตรวจสอบ", "กรุณาหยุดการตรวจสอบก่อนเปลี่ยนการตั้งค่า")
            return
        try:
            config = self._collect_config(self.settings_vars, require_failover=False)
            if any(config.get(f"pc{index}_url") for index in range(1, MAX_PC_COUNT + 1)):
                validate_config(config)
            save_config(config)
        except Exception as exc:
            messagebox.showerror("บันทึกไม่สำเร็จ", str(exc))
            return
        self.config = config
        error = monitor_configuration_error(config)
        self.start_button.configure(state="normal" if error is None else "disabled")
        self.status_var.set(
            "บันทึกการตั้งค่าแล้ว • กรุณาทดสอบการเชื่อมต่อ"
            if error is None
            else "บันทึกการตั้งค่าแล้ว • " + error
        )
        self.host_var.set("ยังไม่ได้ตรวจสอบ")
        self.host_label_var.set("MySQL Host / Database")
        self.url_label_var.set("สถานะ URL หน้าเว็บ")
        self.url_var.set("ยังไม่ได้ตรวจสอบ")
        self.welcome_page_var.set("ยังไม่ได้ตรวจสอบ")
        self.enabled_var.set("ยังไม่ได้ตรวจสอบ")
        if self.settings_test_status is not None:
            self.settings_test_status.set("บันทึกการตั้งค่าแล้ว")
        self._log("INFO", f"บันทึกการตั้งค่าแล้ว ({CONFIG_PATH})")

    def _test_database(self) -> None:
        if self.monitoring:
            messagebox.showerror("กำลังตรวจสอบ", "กรุณาหยุดระบบตรวจสอบก่อนทดสอบการเชื่อมต่อ")
            return
        try:
            config = self._collect_config(self.settings_vars, require_failover=False)
        except ValueError as exc:
            messagebox.showerror("ข้อมูลไม่ครบ", str(exc))
            return
        if self.settings_test_button is not None:
            self.settings_test_button.configure(state="disabled")
        if self.settings_test_status is not None:
            self.settings_test_status.set("กำลังทดสอบการเชื่อมต่อ MySQL...")
        threading.Thread(
            target=self._test_database_worker, args=(config,), daemon=True
        ).start()

    def _test_database_worker(self, config: dict[str, Any]) -> None:
        try:
            settings = test_database_connection(config)
            self.events.put(("DATABASE_CONNECTED", (config, settings)))
            self.events.put(
                (
                    "INFO",
                    f"ทดสอบ MySQL สำเร็จ: URL={settings['url']}; "
                    f"welcome_page={settings['welcome_page']}; "
                    f"use_web_announce={settings['enabled']}",
                )
            )
        except Exception as exc:
            self.events.put(("CONNECTION_ERROR", str(exc)))
            self.events.put(("ERROR", f"ทดสอบ MySQL ไม่สำเร็จ: {exc}"))
        finally:
            self.events.put(("TEST_DONE", ""))

    def _start_monitor(self) -> None:
        if self.worker and self.worker.is_alive():
            return
        if self.config is None:
            messagebox.showerror("ยังไม่มีการตั้งค่า", "กรุณาตั้งค่าและบันทึกก่อนเริ่มใช้งาน")
            return
        error = monitor_configuration_error(self.config)
        if error is not None:
            messagebox.showerror("ยังเริ่มระบบสลับ URL ไม่ได้", error)
            return
        config = self.config.copy()
        self.monitoring = True
        self.stop_event.clear()
        self.worker = threading.Thread(target=self._monitor, args=(config,), daemon=True)
        self.worker.start()
        self.start_button.configure(state="disabled")
        self.stop_button.configure(state="normal")
        self.settings_button.configure(state="disabled")
        self.status_var.set("กำลังตรวจสอบ PC ตามลำดับ...")

    def _monitor(self, config: dict[str, Any]) -> None:
        hosts = configured_hosts(config)
        interval = int(config["interval"])
        while not self.stop_event.is_set():
            selected_host = choose_priority_host(hosts, ping_host)
            if selected_host is None:
                self.events.put(("ALL_HOSTS_DOWN", hosts))
                self.events.put(
                    ("ERROR", "PC ทุกเครื่องไม่ตอบสนอง; คง URL ในฐานข้อมูลไว้ตามเดิม")
                )
            else:
                pc_name, desired_url = selected_host
                host_ip = urlsplit(desired_url).hostname or ""
                try:
                    result = update_homepage_settings(config, desired_url)
                    self.events.put(
                        ("HOMEPAGE_CONNECTED", (desired_url, pc_name, host_ip))
                    )
                    update_note = (
                        "ซิงค์ URL แล้ว: "
                        if result["url_changed"] or result["welcome_page_changed"]
                        else "URL ทั้งสองค่าถูกต้องแล้ว: "
                    )
                    if result["enabled_changed"]:
                        update_note += "เปิด use_web_announce=Y; "
                    self.events.put(
                        (
                            "INFO",
                            f"{pc_name} ({host_ip}) ตอบสนอง; {update_note}{desired_url}",
                        )
                    )
                except Exception as exc:
                    self.events.put(("CONNECTION_ERROR", str(exc)))
                    self.events.put(("ERROR", f"ตรวจสอบ/อัปเดต MySQL ไม่สำเร็จ: {exc}"))
            self.stop_event.wait(interval)
        self.events.put(("STOPPED", ""))

    def _stop_monitor(self) -> None:
        self.stop_event.set()
        self.stop_button.configure(state="disabled")
        self.status_var.set("กำลังหยุด...")

    def _process_events(self) -> None:
        while True:
            try:
                level, text = self.events.get_nowait()
            except queue.Empty:
                break
            if level in ("INFO", "ERROR"):
                self._log(level, text)
            elif level == "DATABASE_CONNECTED":
                config, settings = text
                self._show_database_connected(config, settings)
            elif level == "HOMEPAGE_CONNECTED":
                current_url, pc_name, host_ip = text
                self._show_homepage_connected(current_url, pc_name, host_ip)
            elif level == "ALL_HOSTS_DOWN":
                self.status_var.set("ไม่มี PC ตอบสนอง • คง URL เดิมไว้")
                self.host_label_var.set("สถานะ Host")
                self.host_var.set(", ".join(name for name, _ in text) + " ไม่ตอบสนอง")
            elif level == "CONNECTION_ERROR":
                self.status_var.set("ทดสอบ MySQL / sys_var ไม่สำเร็จ")
                self.host_label_var.set("MySQL Host / Database")
                self.host_var.set("ไม่ทราบ")
                self.url_label_var.set("สถานะ URL หน้าเว็บ")
                self.url_var.set("ไม่ทราบ")
                self.welcome_page_var.set("ไม่ทราบ")
                self.enabled_var.set("ไม่ทราบ")
                if self.settings_test_status is not None:
                    self.settings_test_status.set(f"ทดสอบไม่สำเร็จ: {text}")
            elif level == "TEST_DONE":
                if (
                    self.settings_test_button is not None
                    and self.settings_test_button.winfo_exists()
                ):
                    self.settings_test_button.configure(state="normal")
            elif level == "STOPPED":
                self.monitoring = False
                ready = (
                    self.config is not None
                    and monitor_configuration_error(self.config) is None
                )
                self.start_button.configure(state="normal" if ready else "disabled")
                self.stop_button.configure(state="disabled")
                self.settings_button.configure(state="normal")
                if self.status_var.get() != "ทดสอบ MySQL / sys_var ไม่สำเร็จ":
                    self.status_var.set("หยุดตรวจสอบ • แสดงสถานะการเชื่อมต่อล่าสุด")
        self.root.after(200, self._process_events)

    def _show_database_connected(
        self, config: dict[str, Any], settings: dict[str, str | None]
    ) -> None:
        self.status_var.set("เชื่อมต่อ MySQL แล้ว")
        self.host_label_var.set("MySQL Host / Database")
        self.host_var.set(
            f"{config['db_host']}:{config.get('db_port', '3306')} / {config['db_name']}"
        )
        self.url_label_var.set("สถานะ URL หน้าเว็บ")
        self.url_var.set(settings["url"] or "ไม่พบแถว WEB_ANNOUNCE_URL")
        self.welcome_page_var.set(
            settings["welcome_page"] or "ไม่พบแถว welcome_page"
        )
        self.enabled_var.set(self._format_enabled_status(settings["enabled"]))
        if self.settings_test_status is not None:
            self.settings_test_status.set(
                f"MySQL เชื่อมต่อแล้ว • URL: {settings['url'] or 'ไม่พบแถว'} • "
                f"welcome_page: {settings['welcome_page'] or 'ไม่พบแถว'} • "
                f"use_web_announce: {self._format_enabled_status(settings['enabled'])}"
            )

    @staticmethod
    def _format_enabled_status(value: str | None) -> str:
        if value is None:
            return "ไม่พบแถว"
        if value == SYS_VAR_ENABLED_VALUE:
            return "เปิดใช้งาน (Y)"
        return f"ปิด/ค่าไม่ใช่ Y ({value})"

    def _show_homepage_connected(
        self, current_url: str, pc_name: str, host_ip: str
    ) -> None:
        self.status_var.set("เชื่อมต่อ MySQL แล้ว")
        self.host_label_var.set("Host หน้าเว็บที่ใช้งาน")
        self.url_label_var.set("URL หน้าเว็บในฐานข้อมูล")
        self.url_var.set(current_url or "(ไม่มี URL)")
        self.welcome_page_var.set(current_url or "(ไม่มี URL)")
        self.enabled_var.set("เปิดใช้งาน (Y)")
        self.host_var.set(f"{pc_name} ({host_ip})")
        if self.settings_test_status is not None:
            self.settings_test_status.set("เชื่อมต่อ MySQL สำเร็จ")

    def _log(self, level: str, text: str) -> None:
        self.log.configure(state="normal")
        self.log.insert("end", f"[{time.strftime('%H:%M:%S')}] {level}: {text}\n")
        self.log.see("end")
        self.log.configure(state="disabled")

    def _close(self) -> None:
        self.stop_event.set()
        self.root.destroy()


def main() -> None:
    root = tk.Tk()
    FailoverApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
