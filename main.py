from __future__ import annotations

import ctypes
import ipaddress
import json
import os
import queue
import re
import subprocess
import threading
import time
import tkinter as tk
from ctypes import wintypes
from pathlib import Path
from tkinter import messagebox, ttk
from typing import Any


APP_NAME = "HOSxP Home Page Failover"
CONFIG_PATH = Path(os.environ.get("APPDATA", Path.home())) / "HOSxPHomePageFailover" / "settings.json"
IDENTIFIER_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
HOMEPAGE_TABLE = ""
HOMEPAGE_URL_COLUMN = ""
HOMEPAGE_FILTER_COLUMN = ""
HOMEPAGE_FILTER_VALUE = ""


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
    required_fields = ("primary_ip", "backup_ip", "url_path")
    missing = [field for field in required_fields if not str(config.get(field, "")).strip()]
    if missing:
        raise ValueError("กรุณากรอก IP หลัก, IP สำรอง และ URL path")
    for field in ("primary_ip", "backup_ip"):
        try:
            ipaddress.ip_address(config[field].strip())
        except ValueError as exc:
            raise ValueError(f"{field} ต้องเป็น IP address ที่ถูกต้อง") from exc
    if config["primary_ip"].strip() == config["backup_ip"].strip():
        raise ValueError("IP หลักและ IP สำรองต้องไม่เหมือนกัน")
    if not config["url_path"].startswith("/"):
        raise ValueError("URL path ต้องขึ้นต้นด้วย / เช่น /pthos")
    try:
        interval = int(config.get("interval", "10"))
    except (TypeError, ValueError) as exc:
        raise ValueError("ช่วงเวลาตรวจสอบต้องเป็นตัวเลข") from exc
    if not 5 <= interval <= 3600:
        raise ValueError("ช่วงเวลาตรวจสอบต้องอยู่ระหว่าง 5 ถึง 3600 วินาที")


def homepage_sql_target() -> dict[str, str]:
    target = {
        "table": HOMEPAGE_TABLE.strip(),
        "url_column": HOMEPAGE_URL_COLUMN.strip(),
        "filter_column": HOMEPAGE_FILTER_COLUMN.strip(),
        "filter_value": HOMEPAGE_FILTER_VALUE,
    }
    if not all(target.values()):
        raise RuntimeError(
            "ยังไม่ได้ตั้งค่า SQL สำหรับ URL หน้าเว็บในโค้ด "
            "(HOMEPAGE_TABLE, HOMEPAGE_URL_COLUMN, HOMEPAGE_FILTER_COLUMN, HOMEPAGE_FILTER_VALUE)"
        )
    for field in ("table", "url_column", "filter_column"):
        if not IDENTIFIER_PATTERN.fullmatch(target[field]):
            raise RuntimeError(f"ค่า {field} ใน SQL สำหรับ URL หน้าเว็บไม่ถูกต้อง")
    return target


def monitor_configuration_error(config: dict[str, Any]) -> str | None:
    try:
        validate_config(config)
        homepage_sql_target()
    except (ValueError, RuntimeError) as exc:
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


def update_url_if_needed(config: dict[str, Any], desired_url: str) -> bool:
    import mysql.connector

    target = homepage_sql_target()
    connection = mysql.connector.connect(
        host=config["db_host"].strip(),
        port=int(config.get("db_port", "3306")),
        database=config["db_name"].strip(),
        user=config["db_user"].strip(),
        password=config["db_password"],
        connection_timeout=5,
    )
    table = f"`{target['table']}`"
    url_column = f"`{target['url_column']}`"
    filter_column = f"`{target['filter_column']}`"
    cursor = connection.cursor()
    try:
        cursor.execute(
            f"SELECT {url_column} FROM {table} WHERE {filter_column} = %s LIMIT 2",
            (target["filter_value"],),
        )
        rows = cursor.fetchall()
        if len(rows) != 1:
            raise RuntimeError(f"เงื่อนไขค้นหาแถวต้องพบข้อมูล 1 แถว แต่พบ {len(rows)} แถว")
        if rows[0][0] == desired_url:
            return False
        cursor.execute(
            f"UPDATE {table} SET {url_column} = %s WHERE {filter_column} = %s AND {url_column} <=> %s",
            (desired_url, target["filter_value"], rows[0][0]),
        )
        if cursor.rowcount != 1:
            raise RuntimeError("อัปเดตไม่สำเร็จ: ข้อมูลแถวเปลี่ยนระหว่างดำเนินการ")
        connection.commit()
        return True
    finally:
        cursor.close()
        connection.close()


def test_database_connection(config: dict[str, Any]) -> None:
    import mysql.connector

    connection = mysql.connector.connect(
        host=config["db_host"].strip(),
        port=int(config.get("db_port", "3306")),
        database=config["db_name"].strip(),
        user=config["db_user"].strip(),
        password=config["db_password"],
        connection_timeout=5,
    )
    connection.close()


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
        self.root.geometry("560x390")
        self.root.minsize(500, 350)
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
        self._build_ui()
        self._load_saved_settings()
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

        buttons = ttk.Frame(container)
        buttons.grid(row=6, column=0, sticky="ew", pady=(16, 8))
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

        self.log = tk.Text(container, height=6, state="disabled", wrap="word")
        self.log.grid(row=7, column=0, sticky="nsew", pady=(4, 0))
        container.rowconfigure(7, weight=1)

    def _open_settings(self) -> None:
        if self.settings_window is not None and self.settings_window.winfo_exists():
            self.settings_window.lift()
            return
        window = tk.Toplevel(self.root)
        self.settings_window = window
        window.title("ตั้งค่าการเชื่อมต่อ")
        window.geometry("650x690")
        window.minsize(600, 620)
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
            ("primary_ip", "Host หลัก (IP)", ""),
            ("backup_ip", "Host สำรอง (IP)", ""),
            ("url_path", "URL path", "/pthos"),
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
            text="ปุ่มทดสอบจะตรวจเฉพาะการเชื่อมต่อ MySQL ไม่อ่านหรือแก้ไขตาราง\n"
            "ระบบสลับ URL ยังไม่พร้อมจนกว่าจะกำหนด SQL ในโค้ดเมื่อทราบ schema",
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
            if config.get("primary_ip") or config.get("backup_ip"):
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
        if self.settings_test_status is not None:
            self.settings_test_status.set("บันทึกการตั้งค่าแล้ว")
        self._log("INFO", f"บันทึกการตั้งค่าแล้ว ({CONFIG_PATH})")

    def _test_database(self) -> None:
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
            test_database_connection(config)
            self.events.put(("DATABASE_CONNECTED", config))
            self.events.put(
                ("INFO", f"ทดสอบ MySQL สำเร็จ: {config['db_host']} / {config['db_name']}")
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
        self.status_var.set("กำลังตรวจสอบการเชื่อมต่อ...")

    def _monitor(self, config: dict[str, Any]) -> None:
        primary_url = f"http://{config['primary_ip']}{config['url_path']}"
        backup_url = f"http://{config['backup_ip']}{config['url_path']}"
        interval = int(config["interval"])
        while not self.stop_event.is_set():
            primary_up = ping_host(config["primary_ip"])
            desired_url = primary_url if primary_up else backup_url
            try:
                changed = update_url_if_needed(config, desired_url)
                state = "Host หลักตอบสนอง" if primary_up else "Host หลักไม่ตอบสนอง ใช้ Host สำรอง"
                self.events.put(("HOMEPAGE_CONNECTED", (desired_url, config)))
                self.events.put(("INFO", f"{state}; " + ("เปลี่ยน URL เป็น " if changed else "URL ถูกต้องแล้ว: ") + desired_url))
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
                self._show_database_connected(text)
            elif level == "HOMEPAGE_CONNECTED":
                current_url, config = text
                self._show_homepage_connected(current_url, config)
            elif level == "CONNECTION_ERROR":
                self.status_var.set("เชื่อมต่อ MySQL ไม่สำเร็จ")
                self.host_label_var.set("MySQL Host / Database")
                self.host_var.set("ไม่ทราบ")
                self.url_label_var.set("สถานะ URL หน้าเว็บ")
                self.url_var.set("ไม่ทราบ")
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
                if self.status_var.get() != "เชื่อมต่อ MySQL ไม่สำเร็จ":
                    self.status_var.set("หยุดตรวจสอบ • แสดงสถานะการเชื่อมต่อล่าสุด")
        self.root.after(200, self._process_events)

    def _show_database_connected(self, config: dict[str, Any]) -> None:
        self.status_var.set("เชื่อมต่อ MySQL แล้ว")
        self.host_label_var.set("MySQL Host / Database")
        self.host_var.set(
            f"{config['db_host']}:{config.get('db_port', '3306')} / {config['db_name']}"
        )
        self.url_label_var.set("สถานะ URL หน้าเว็บ")
        self.url_var.set("ยังไม่ได้ตรวจสอบ URL (ทดสอบเฉพาะการเชื่อมต่อ MySQL)")
        if self.settings_test_status is not None:
            self.settings_test_status.set("เชื่อมต่อ MySQL สำเร็จ")

    def _show_homepage_connected(self, current_url: str, config: dict[str, Any]) -> None:
        self.status_var.set("เชื่อมต่อ MySQL แล้ว")
        self.host_label_var.set("Host หน้าเว็บที่ใช้งาน")
        self.url_label_var.set("URL หน้าเว็บในฐานข้อมูล")
        self.url_var.set(current_url or "(ไม่มี URL)")
        primary_url = f"http://{config['primary_ip']}{config['url_path']}"
        backup_url = f"http://{config['backup_ip']}{config['url_path']}"
        if current_url == primary_url:
            self.host_var.set(f"Host หลัก ({config['primary_ip']})")
        elif current_url == backup_url:
            self.host_var.set(f"Host สำรอง ({config['backup_ip']})")
        else:
            self.host_var.set("URL ไม่ตรงกับ Host หลักหรือสำรอง")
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
