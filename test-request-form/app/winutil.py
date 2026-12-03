# -*- coding: utf-8 -*-
"""Windows 相關的小工具：AD 查詢、DPAPI 加密、MX 查詢、本機 IP。"""
import base64
import json
import os
import re
import socket
import subprocess
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
IS_WIN = os.name == "nt"
NO_WINDOW = 0x08000000 if IS_WIN else 0  # CREATE_NO_WINDOW


# ---------------------------------------------------------------- 本機 IP
def local_ip():
    """回傳對外（預設路由）那張網卡的 IPv4；不會真的送出封包。"""
    for target in ("10.255.255.255", "8.8.8.8"):
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.connect((target, 1))
            ip = s.getsockname()[0]
            s.close()
            if ip and not ip.startswith("127."):
                return ip
        except OSError:
            pass
    try:
        return socket.gethostbyname(socket.gethostname())
    except OSError:
        return "127.0.0.1"


def port_free(port):
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind(("0.0.0.0", port))
        return True
    except OSError:
        return False
    finally:
        s.close()


# ---------------------------------------------------------------- DPAPI（本機範圍，SYSTEM 服務也能解）
if IS_WIN:
    import ctypes
    from ctypes import wintypes

    class _BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    def _to_blob(data: bytes):
        buf = ctypes.create_string_buffer(data, len(data))
        return _BLOB(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), buf

    def _dpapi(data: bytes, protect: bool) -> bytes:
        inb, _keep = _to_blob(data)
        out = _BLOB()
        flags = 0x1 | 0x4  # UI_FORBIDDEN | LOCAL_MACHINE
        fn = ctypes.windll.crypt32.CryptProtectData if protect else ctypes.windll.crypt32.CryptUnprotectData
        ok = fn(ctypes.byref(inb), None, None, None, None, flags, ctypes.byref(out))
        if not ok:
            raise ctypes.WinError()
        try:
            return ctypes.string_at(out.pbData, out.cbData)
        finally:
            ctypes.windll.kernel32.LocalFree(ctypes.cast(out.pbData, ctypes.c_void_p))


def protect(secret: str) -> str:
    if not secret:
        return ""
    if IS_WIN:
        return "dpapi:" + base64.b64encode(_dpapi(secret.encode("utf-8"), True)).decode()
    return "b64:" + base64.b64encode(secret.encode("utf-8")).decode()


def unprotect(blob: str) -> str:
    if not blob:
        return ""
    kind, _, data = blob.partition(":")
    raw = base64.b64decode(data)
    if kind == "dpapi":
        return _dpapi(raw, False).decode("utf-8")
    if kind == "b64":
        return raw.decode("utf-8")
    return blob  # 明碼（手動填入）


# ---------------------------------------------------------------- PowerShell
def run_powershell_script(path, env_extra, timeout=300):
    """以 -EncodedCommand 執行 .ps1（不受 ExecutionPolicy 限制）。"""
    with open(path, encoding="utf-8-sig") as f:
        script = f.read()
    enc = base64.b64encode(script.encode("utf-16-le")).decode()
    env = dict(os.environ)
    env.update({k: v for k, v in env_extra.items() if v is not None})
    return subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-EncodedCommand", enc],
                          env=env, capture_output=True, timeout=timeout, creationflags=NO_WINDOW)


def ad_query(mode="users", server="", user="", password=""):
    """回傳 dict：{ok, error, domain, users:[...], me, exchange_servers}"""
    if not IS_WIN:
        return {"ok": False, "error": "非 Windows 環境，無法查詢 AD"}
    fd, out = tempfile.mkstemp(suffix=".json")
    os.close(fd)
    try:
        p = run_powershell_script(os.path.join(HERE, "ad_query.ps1"), {
            "TRF_MODE": mode, "TRF_OUT": out,
            "TRF_AD_SERVER": server or "", "TRF_AD_USER": user or "", "TRF_AD_PASS": password or ""})
        try:
            with open(out, encoding="utf-8-sig") as f:
                return json.load(f)
        except (OSError, ValueError):
            err = (p.stderr or b"").decode("utf-8", "replace") or (p.stdout or b"").decode("utf-8", "replace")
            return {"ok": False, "error": "PowerShell 執行失敗：" + err.strip()[:500]}
    except Exception as e:  # noqa
        return {"ok": False, "error": str(e)}
    finally:
        try:
            os.remove(out)
        except OSError:
            pass


def pick_id_attr(users):
    """自動判斷公司把『員工編號』放在哪個 AD 屬性。"""
    n = max(len(users), 1)
    c_id = sum(1 for u in users if u.get("employeeID"))
    c_no = sum(1 for u in users if u.get("employeeNumber"))
    if c_id >= c_no and c_id / n >= 0.3:
        return "employeeID"
    if c_no / n >= 0.3:
        return "employeeNumber"
    return "account"


def normalize_users(users, id_attr):
    rows, seen = [], set()
    for u in users:
        emp_id = (u.get(id_attr) if id_attr != "account" else "") or u.get("account") or ""
        emp_id = emp_id.strip()
        if not emp_id or emp_id.upper() in seen:
            continue
        seen.add(emp_id.upper())
        rows.append({"id": emp_id, "account": u.get("account", ""), "name": u.get("name", ""),
                     "dept": u.get("dept", ""), "email": u.get("email", ""), "title": u.get("title", "")})
    rows.sort(key=lambda r: r["id"])
    return rows


# ---------------------------------------------------------------- DNS MX
def lookup_mx(domain):
    hosts = []
    if IS_WIN:
        try:
            p = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                                f"(Resolve-DnsName -Type MX -Name '{domain}' -ErrorAction Stop | "
                                f"Where-Object {{ $_.NameExchange }} | Sort-Object Preference).NameExchange"],
                               capture_output=True, timeout=30, creationflags=NO_WINDOW)
            hosts = [h.strip() for h in p.stdout.decode("utf-8", "replace").splitlines() if h.strip()]
        except Exception:  # noqa
            pass
    if not hosts:
        try:
            p = subprocess.run(["nslookup", "-type=mx", domain], capture_output=True, timeout=30,
                               creationflags=NO_WINDOW)
            hosts = re.findall(r"mail exchanger\s*=\s*(\S+)", p.stdout.decode("utf-8", "replace"))
        except Exception:  # noqa
            pass
    return [h.rstrip(".") for h in hosts]
