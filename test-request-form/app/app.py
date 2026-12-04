# -*- coding: utf-8 -*-
"""
送測申請單系統（Test Request Form）

- 產品管理部 / 產品研發部：新增、修改、查詢送測申請單
- 送出後 EMAIL 通知產品驗證部全體同仁（含單號連結）
- 產品驗證部：單筆或日期區間列印 / 匯出 Excel；填寫測試結果、上傳報告
- 測試結果送出後 EMAIL 通知申請人（含單號連結）

執行：  python app.py            （開發用）
       python app.py --prod     （正式用，waitress）
"""
import configparser
import csv
import io
import json
import os
import re
import smtplib
import sqlite3
import sys
import threading
import urllib.parse
import urllib.request
import base64
import logging
from datetime import datetime, date
from email.message import EmailMessage
from email.utils import formataddr

from flask import (Flask, jsonify, request, send_from_directory, send_file,
                   abort)
from werkzeug.utils import secure_filename

import winutil

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

# ---------------------------------------------------------------- 設定
cfg = configparser.ConfigParser(interpolation=None)
cfg_path = os.path.join(BASE_DIR, "config.ini")
if not os.path.exists(cfg_path):
    cfg_path = os.path.join(BASE_DIR, "config.example.ini")
cfg.read(cfg_path, encoding="utf-8")


def c(section, key, default=""):
    return cfg.get(section, key, fallback=default).strip()


HOST = c("server", "host", "0.0.0.0")
PORT = int(c("server", "port", "8080"))
AUTO_IP = c("server", "auto_ip", "true").lower() in ("1", "true", "yes", "on")
BASE_URL = c("server", "base_url", "auto").rstrip("/")
if AUTO_IP or BASE_URL in ("", "auto"):
    _url = f"http://{winutil.local_ip()}" + ("" if PORT == 80 else f":{PORT}")
    if _url != BASE_URL and os.path.basename(cfg_path) == "config.ini":
        # 這台機器的 IP 變了：自動更新 config.ini 與 URL.txt
        with open(cfg_path, encoding="utf-8") as _f:
            _txt = _f.read()
        _txt = re.sub(r"(?m)^base_url\s*=.*$", f"base_url = {_url}", _txt)
        with open(cfg_path, "w", encoding="utf-8") as _f:
            _f.write(_txt)
    BASE_URL = _url
try:
    with open(os.path.join(os.path.dirname(BASE_DIR), "URL.txt"), "w", encoding="utf-8-sig") as _f:
        _f.write(f"送測申請單系統 連線網址：\r\n{BASE_URL}\r\n")
except OSError:
    pass
DB_PATH = os.path.join(BASE_DIR, c("server", "db_file", "data/test_requests.db"))
UPLOAD_DIR = os.path.join(BASE_DIR, c("server", "upload_dir", "data/uploads"))
MAX_UPLOAD_MB = int(c("server", "max_upload_mb", "50"))

APPLY_DEPTS = [d.strip() for d in c("departments", "apply", "產品管理部,產品研發部").split(",") if d.strip()]
QA_DEPT = c("departments", "qa", "產品驗證部")
QA_DEPT_MATCH = [d.strip() for d in c("departments", "qa_match", QA_DEPT).split(",") if d.strip()]
# 指定一定要收通知的驗證部同仁（AD 帳號或 Email 前綴，逗號分隔）
QA_MEMBERS = [m.strip().lower() for m in c("departments", "qa_members", "").split(",") if m.strip()]
QA_EXTRA_MAILS = [m.strip() for m in c("departments", "qa_extra_mails", "").split(",") if m.strip()]

DIR_SOURCE = c("directory", "source", "csv").lower()          # ad / csv
DIR_ID_ATTR = c("directory", "id_attr", "employeeID")
DIR_REFRESH_HOURS = float(c("directory", "refresh_hours", "6") or 6)
DIR_JSON = os.path.join(BASE_DIR, "data", "directory.json")
EMPLOYEE_CSV = os.path.join(BASE_DIR, c("directory", "employee_csv", "employees.csv"))

SHAREPOINT_FOLDER_URL = c("sharepoint", "folder_url", "")

os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
os.makedirs(UPLOAD_DIR, exist_ok=True)

app = Flask(__name__, static_folder="static", static_url_path="/static")
app.config["MAX_CONTENT_LENGTH"] = MAX_UPLOAD_MB * 1024 * 1024
app.json.ensure_ascii = False

# ---------------------------------------------------------------- 資料庫
db_lock = threading.Lock()


def get_db():
    conn = sqlite3.connect(DB_PATH, timeout=30, isolation_level=None)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    with get_db() as conn:
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS requests (
            req_no          TEXT PRIMARY KEY,
            req_date        TEXT NOT NULL,          -- YYYY-MM-DD
            seq             INTEGER NOT NULL,
            dept            TEXT NOT NULL,
            applicant_id    TEXT NOT NULL,
            applicant_name  TEXT NOT NULL,
            applicant_email TEXT,
            item            TEXT NOT NULL,
            version         TEXT,
            model           TEXT,
            description     TEXT,
            status          TEXT NOT NULL DEFAULT '待測試',  -- 待測試 / 已完成
            created_at      TEXT NOT NULL,
            updated_at      TEXT NOT NULL,
            tester_id       TEXT,
            tester_name     TEXT,
            test_end_date   TEXT,
            result          TEXT,                   -- PASS / FAIL
            fail_reason     TEXT,
            report_name     TEXT,
            report_path     TEXT,                   -- 本機檔名
            report_url      TEXT,                   -- SharePoint 網址（若有上傳）
            completed_at    TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_req_date ON requests(req_date);
        CREATE TABLE IF NOT EXISTS history (
            id        INTEGER PRIMARY KEY AUTOINCREMENT,
            req_no    TEXT NOT NULL,
            action    TEXT NOT NULL,
            detail    TEXT,
            at        TEXT NOT NULL
        );
        """)


def now_str():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def log_history(conn, req_no, action, detail=None):
    conn.execute("INSERT INTO history(req_no, action, detail, at) VALUES (?,?,?,?)",
                 (req_no, action, json.dumps(detail, ensure_ascii=False) if detail else None, now_str()))


def next_req_no(conn, today: date):
    """申請單號 = YYYYMMDD + 2 碼流水號；以申請日分組，換日自動從 01 開始。"""
    d = today.strftime("%Y-%m-%d")
    row = conn.execute("SELECT COALESCE(MAX(seq),0) FROM requests WHERE req_date=?", (d,)).fetchone()
    seq = row[0] + 1
    if seq > 99:
        raise ValueError("今日申請單已達 99 筆上限")
    return today.strftime("%Y%m%d") + f"{seq:02d}", d, seq


# ---------------------------------------------------------------- 通訊錄
_emp_cache = {"key": None, "rows": []}


def _load_csv():
    rows = []
    for enc in ("utf-8-sig", "cp950"):
        try:
            with open(EMPLOYEE_CSV, encoding=enc, newline="") as f:
                for r in csv.DictReader(f):
                    r = {k.strip(): (v or "").strip() for k, v in r.items() if k}
                    if r.get("員工編號"):
                        rows.append({"id": r.get("員工編號"), "account": "", "name": r.get("姓名", ""),
                                     "dept": r.get("部門", ""), "email": r.get("Email", ""), "title": ""})
            return rows
        except UnicodeDecodeError:
            rows = []
    return rows


def load_employees():
    """通訊錄：source=ad 讀 data/directory.json（由 AD 定期同步），否則讀 employees.csv。檔案變動自動重讀。"""
    path = DIR_JSON if DIR_SOURCE == "ad" else EMPLOYEE_CSV
    if not os.path.exists(path):
        return []
    key = (path, os.path.getmtime(path))
    if _emp_cache["key"] != key:
        if DIR_SOURCE == "ad":
            with open(path, encoding="utf-8-sig") as f:
                rows = json.load(f).get("users", [])
        else:
            rows = _load_csv()
        _emp_cache.update(key=key, rows=rows)
    return _emp_cache["rows"]


def find_employee(emp_id):
    q = (emp_id or "").strip().upper()
    if not q:
        return None
    for e in load_employees():
        if e["id"].upper() == q or (e.get("account") or "").upper() == q or (e.get("email") or "").upper() == q:
            return e
    return None


def _member_key(e):
    acc = (e.get("account") or "").lower()
    local = (e.get("email") or "").split("@")[0].lower()
    return {acc, local} - {""}


def is_qa(e):
    if _member_key(e) & set(QA_MEMBERS):
        return True
    return any(m == e.get("dept") or m in (e.get("dept") or "") for m in QA_DEPT_MATCH)


def mail_domain():
    for addr in [c("smtp", "from_addr")] + [e.get("email") or "" for e in load_employees()[:50]]:
        if "@" in addr:
            return addr.split("@", 1)[1]
    return ""


def qa_recipients():
    """驗證部收件人：部門符合 + 指定同仁；指定同仁若通訊錄找不到，直接用 帳號@公司網域。"""
    emps = load_employees()
    mails = [e["email"] for e in emps if is_qa(e) and e.get("email")]
    found = set()
    for e in emps:
        found |= _member_key(e)
    dom = mail_domain()
    for m in QA_MEMBERS:
        if m not in found:
            if "@" in m:
                mails.append(m)
            elif dom:
                mails.append(f"{m}@{dom}")
    return mails + QA_EXTRA_MAILS


def sync_directory():
    """從 AD 抓通訊錄存成 data/directory.json。"""
    if DIR_SOURCE != "ad":
        return False, "通訊錄來源不是 AD"
    res = winutil.ad_query("users", c("directory", "ad_server"), c("directory", "ad_user"),
                           winutil.unprotect(c("directory", "ad_password")))
    if not res.get("ok"):
        app.logger.error("AD 通訊錄同步失敗：%s", res.get("error"))
        return False, res.get("error")
    users = winutil.normalize_users(res.get("users") or [], DIR_ID_ATTR)
    if not users:
        return False, "AD 回傳 0 筆"
    tmp = DIR_JSON + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"synced_at": now_str(), "domain": res.get("domain"), "users": users}, f, ensure_ascii=False)
    os.replace(tmp, DIR_JSON)
    app.logger.info("AD 通訊錄同步完成：%d 人", len(users))
    return True, len(users)


def _sync_loop():
    import time
    while True:
        try:
            sync_directory()
        except Exception:  # noqa
            app.logger.exception("AD 通訊錄同步例外")
        time.sleep(max(DIR_REFRESH_HOURS, 0.25) * 3600)


# ---------------------------------------------------------------- Email
def mail_enabled():
    return c("smtp", "enabled", "false").lower() in ("1", "true", "yes", "on")


def send_mail(to_list, subject, html):
    to_list = sorted({t for t in to_list if t})
    if not to_list:
        app.logger.warning("無收件人，略過寄信：%s", subject)
        return False, "無收件人"
    if not mail_enabled():
        app.logger.info("[SMTP 未啟用] 應寄給 %s：%s", to_list, subject)
        return False, "SMTP 未啟用（請設定 config.ini 的 [smtp]）"
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = formataddr((c("smtp", "from_name", "送測申請系統"), c("smtp", "from_addr")))
    msg["To"] = ", ".join(to_list)
    msg.set_content("請使用支援 HTML 的郵件軟體檢視此信。")
    msg.add_alternative(html, subtype="html")
    try:
        smtp_send(msg)
        return True, "已寄出"
    except Exception as e:  # noqa
        app.logger.exception("寄信失敗")
        return False, f"寄信失敗：{e}"


def smtp_send(msg, host=None, port=None, security=None, user=None, password=None):
    """security: auto（伺服器支援就 STARTTLS）/ starttls / ssl / none"""
    host = host or c("smtp", "host")
    port = int(port or c("smtp", "port", "25"))
    security = (security or c("smtp", "security", "auto")).lower()
    user = c("smtp", "username") if user is None else user
    if password is None:
        password = winutil.unprotect(c("smtp", "password_enc")) or c("smtp", "password")
    if security == "ssl":
        s = smtplib.SMTP_SSL(host, port, timeout=30)
    else:
        s = smtplib.SMTP(host, port, timeout=30)
        s.ehlo()
        if security == "starttls" or (security == "auto" and s.has_extn("starttls")):
            s.starttls()
            s.ehlo()
    try:
        if user:
            s.login(user, password)
        s.send_message(msg)
    finally:
        try:
            s.quit()
        except Exception:  # noqa
            pass


def send_mail_async(to_list, subject, html):
    threading.Thread(target=send_mail, args=(to_list, subject, html), daemon=True).start()


def esc(s):
    return (str(s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace("\n", "<br>"))


def req_link(no):
    return f"{BASE_URL}/#/view/{no}"


def mail_table(rows):
    tr = "".join(f"<tr><th style='text-align:left;background:#f2f4f7;padding:6px 10px;border:1px solid #d0d5dd;white-space:nowrap'>{k}</th>"
                 f"<td style='padding:6px 10px;border:1px solid #d0d5dd'>{v}</td></tr>" for k, v in rows)
    return f"<table style='border-collapse:collapse;font-size:14px;font-family:Microsoft JhengHei,Arial'>{tr}</table>"


def notify_qa_new(r):
    qa = qa_recipients()
    link = req_link(r["req_no"])
    html = f"""<div style='font-family:Microsoft JhengHei,Arial'>
<p>產品驗證部 各位同仁好，</p>
<p>{esc(r['dept'])} {esc(r['applicant_name'])} 已提出送測申請，單號 <b>{r['req_no']}</b>，內容如下：</p>
{mail_table([('申請單號', r['req_no']), ('申請日期', r['req_date']), ('申請部門', esc(r['dept'])),
             ('送測人員', f"{esc(r['applicant_name'])}（{esc(r['applicant_id'])}）"),
             ('送測項目', esc(r['item'])), ('版本', esc(r['version'])), ('機種', esc(r['model'])),
             ('說明', esc(r['description']))])}
<p>查詢 / 填寫測試結果：<a href='{link}'>{link}</a></p>
<p style='color:#888;font-size:12px'>此信由送測申請系統自動發送，請勿直接回覆。</p></div>"""
    send_mail_async(qa, f"[送測申請] {r['req_no']} {r['item']} {r['version'] or ''}".strip(), html)
    return len(set(qa))


def notify_applicant_result(r):
    link = req_link(r["req_no"])
    color = "#067647" if r["result"] == "PASS" else "#b42318"
    rows = [('申請單號', r['req_no']), ('送測項目', esc(r['item'])), ('版本', esc(r['version'])),
            ('機種', esc(r['model'])), ('測試結束日期', r['test_end_date']),
            ('送測結果', f"<b style='color:{color}'>{r['result']}</b>")]
    if r["result"] == "FAIL":
        rows.append(('FAIL 原因', esc(r['fail_reason'])))
    rows.append(('測試人員', esc(r['tester_name'] or r['tester_id'])))
    if r["report_url"]:
        rows.append(('測試報告', f"<a href='{r['report_url']}'>{esc(r['report_name'])}</a>"))
    elif r["report_path"]:
        u = f"{BASE_URL}/api/requests/{r['req_no']}/report"
        rows.append(('測試報告', f"<a href='{u}'>{esc(r['report_name'])}</a>"))
    html = f"""<div style='font-family:Microsoft JhengHei,Arial'>
<p>{esc(r['applicant_name'])} 您好，</p>
<p>您的送測申請 <b>{r['req_no']}</b> 已完成測試，結果為 <b style='color:{color}'>{r['result']}</b>。</p>
{mail_table(rows)}
<p>申請單連結：<a href='{link}'>{link}</a></p>
<p style='color:#888;font-size:12px'>此信由送測申請系統自動發送，請勿直接回覆。</p></div>"""
    to = [r["applicant_email"]]
    send_mail_async(to, f"[送測結果 {r['result']}] {r['req_no']} {r['item']}", html)


# ---------------------------------------------------------------- SharePoint（選用）
def sharepoint_enabled():
    return c("sharepoint", "upload_enabled", "false").lower() in ("1", "true", "yes", "on")


def _graph_token():
    tenant = c("sharepoint", "tenant_id")
    data = urllib.parse.urlencode({
        "client_id": c("sharepoint", "client_id"),
        "client_secret": c("sharepoint", "client_secret"),
        "scope": "https://graph.microsoft.com/.default",
        "grant_type": "client_credentials",
    }).encode()
    req = urllib.request.Request(f"https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token", data=data)
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.load(resp)["access_token"]


def upload_to_sharepoint(local_path, filename):
    """以 Microsoft Graph 上傳到分享連結所指的資料夾（需 Azure AD App：Files.ReadWrite.All 應用程式權限）。
    回傳檔案的 webUrl；失敗則丟出例外。檔案 < 250MB 用 upload session。"""
    token = _graph_token()
    h = {"Authorization": f"Bearer {token}"}
    share_id = "u!" + base64.urlsafe_b64encode(SHAREPOINT_FOLDER_URL.encode()).decode().rstrip("=")
    req = urllib.request.Request(f"https://graph.microsoft.com/v1.0/shares/{share_id}/driveItem", headers=h)
    with urllib.request.urlopen(req, timeout=30) as resp:
        item = json.load(resp)
    drive_id, folder_id = item["parentReference"]["driveId"], item["id"]
    name_q = urllib.parse.quote(filename)
    sess_url = f"https://graph.microsoft.com/v1.0/drives/{drive_id}/items/{folder_id}:/{name_q}:/createUploadSession"
    body = json.dumps({"item": {"@microsoft.graph.conflictBehavior": "rename"}}).encode()
    req = urllib.request.Request(sess_url, data=body, method="POST",
                                 headers={**h, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        upload_url = json.load(resp)["uploadUrl"]
    size = os.path.getsize(local_path)
    chunk = 5 * 1024 * 1024  # 必須為 320KiB 的倍數
    result = None
    with open(local_path, "rb") as f:
        start = 0
        while start < size:
            data = f.read(chunk)
            end = start + len(data) - 1
            req = urllib.request.Request(upload_url, data=data, method="PUT", headers={
                "Content-Length": str(len(data)), "Content-Range": f"bytes {start}-{end}/{size}"})
            with urllib.request.urlopen(req, timeout=120) as resp:
                result = json.load(resp)
            start = end + 1
    return result.get("webUrl", "")


# ---------------------------------------------------------------- 工具
FIELDS_EDITABLE = ["dept", "applicant_id", "applicant_name", "applicant_email",
                   "item", "version", "model", "description"]


def row_to_dict(r):
    return dict(r) if r else None


def validate_apply(data):
    errs = []
    if data.get("dept") not in APPLY_DEPTS:
        errs.append(f"申請部門須為：{'、'.join(APPLY_DEPTS)}")
    if not data.get("applicant_name"):
        errs.append("請填寫送測人員")
    if not data.get("item"):
        errs.append("請填寫送測項目")
    em = data.get("applicant_email") or ""
    if em and not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", em):
        errs.append("Email 格式不正確")
    return errs


def clean(data):
    out = {}
    for k in FIELDS_EDITABLE:
        v = data.get(k)
        out[k] = (str(v).strip() if v is not None else "")
    out["applicant_id"] = out["applicant_id"].upper()
    emp = find_employee(out["applicant_id"])
    if not emp and not out["applicant_id"] and out["applicant_name"]:
        same = [e for e in load_employees() if e["name"] == out["applicant_name"]]
        if len(same) == 1:
            emp = same[0]
            out["applicant_id"] = emp["id"]
    if emp:  # 以通訊錄為準
        out["applicant_name"] = out["applicant_name"] or emp["name"]
        out["applicant_email"] = out["applicant_email"] or emp["email"]
    return out


def query_requests(args):
    sql = "SELECT * FROM requests WHERE 1=1"
    p = []
    if args.get("no"):
        sql += " AND req_no LIKE ?"
        p.append(f"%{args['no'].strip()}%")
    if args.get("from"):
        sql += " AND req_date >= ?"
        p.append(args["from"])
    if args.get("to"):
        sql += " AND req_date <= ?"
        p.append(args["to"])
    if args.get("status"):
        sql += " AND status = ?"
        p.append(args["status"])
    if args.get("dept"):
        sql += " AND dept = ?"
        p.append(args["dept"])
    if args.get("q"):
        kw = f"%{args['q'].strip()}%"
        sql += " AND (item LIKE ? OR version LIKE ? OR model LIKE ? OR applicant_name LIKE ? OR applicant_id LIKE ? OR description LIKE ?)"
        p += [kw] * 6
    sql += " ORDER BY req_no DESC LIMIT 1000"
    with get_db() as conn:
        return [dict(r) for r in conn.execute(sql, p).fetchall()]


# ---------------------------------------------------------------- 路由
@app.get("/")
def index():
    return send_from_directory(os.path.join(BASE_DIR, "static"), "index.html")


@app.get("/api/config")
def api_config():
    return jsonify(apply_depts=APPLY_DEPTS, qa_dept=QA_DEPT, sharepoint_folder=SHAREPOINT_FOLDER_URL,
                   sharepoint_upload=sharepoint_enabled(), mail_enabled=mail_enabled(),
                   max_upload_mb=MAX_UPLOAD_MB)


@app.get("/api/employees")
def api_employees():
    q = (request.args.get("q") or "").strip().lower()
    rows = load_employees()
    if request.args.get("qa"):
        rows = [e for e in rows if is_qa(e)]
    if q:
        rows = [e for e in rows if q in e["id"].lower() or q in e["name"].lower()
                or q in (e.get("account") or "").lower()]
    return jsonify(rows[:3000])


@app.get("/api/employees/<emp_id>")
def api_employee(emp_id):
    e = find_employee(emp_id)
    return (jsonify(e), 200) if e else (jsonify(error="查無此員工編號"), 404)


@app.get("/api/health")
def api_health():
    return jsonify(ok=True, base_url=BASE_URL, employees=len(load_employees()), directory=DIR_SOURCE)


@app.get("/api/next-no")
def api_next_no():
    with get_db() as conn:
        no, _, _ = next_req_no(conn, date.today())
    return jsonify(req_no=no)


@app.get("/api/requests")
def api_list():
    return jsonify(query_requests(request.args))


@app.get("/api/requests/<no>")
def api_get(no):
    with get_db() as conn:
        r = conn.execute("SELECT * FROM requests WHERE req_no=?", (no,)).fetchone()
        if not r:
            return jsonify(error="查無此單號"), 404
        hist = [dict(h) for h in conn.execute(
            "SELECT action, detail, at FROM history WHERE req_no=? ORDER BY id", (no,)).fetchall()]
    d = dict(r)
    d["history"] = hist
    return jsonify(d)


@app.post("/api/requests")
def api_create():
    data = clean(request.get_json(force=True) or {})
    errs = validate_apply(data)
    if errs:
        return jsonify(error="；".join(errs)), 400
    ts = now_str()
    with db_lock:
        conn = get_db()
        try:
            conn.execute("BEGIN IMMEDIATE")
            no, d, seq = next_req_no(conn, date.today())
            conn.execute(f"""INSERT INTO requests(req_no, req_date, seq, {', '.join(FIELDS_EDITABLE)},
                             status, created_at, updated_at)
                             VALUES (?,?,?,{','.join('?' * len(FIELDS_EDITABLE))},'待測試',?,?)""",
                         [no, d, seq] + [data[k] for k in FIELDS_EDITABLE] + [ts, ts])
            log_history(conn, no, "新增", {"by": data["applicant_name"]})
            conn.execute("COMMIT")
        except ValueError as e:
            conn.execute("ROLLBACK")
            return jsonify(error=str(e)), 400
        except Exception:
            conn.execute("ROLLBACK")
            raise
        r = dict(conn.execute("SELECT * FROM requests WHERE req_no=?", (no,)).fetchone())
        conn.close()
    n = notify_qa_new(r)
    return jsonify(req_no=no, mailed_to=n, mail_enabled=mail_enabled(), link=req_link(no)), 201


@app.put("/api/requests/<no>")
def api_update(no):
    body = request.get_json(force=True) or {}
    data = clean(body)
    errs = validate_apply(data)
    if errs:
        return jsonify(error="；".join(errs)), 400
    with db_lock, get_db() as conn:
        old = conn.execute("SELECT * FROM requests WHERE req_no=?", (no,)).fetchone()
        if not old:
            return jsonify(error="查無此單號"), 404
        if old["status"] == "已完成":
            return jsonify(error="此單已完成測試，無法修改申請內容"), 409
        changes = {k: [old[k], data[k]] for k in FIELDS_EDITABLE if (old[k] or "") != data[k]}
        if changes:
            conn.execute(f"UPDATE requests SET {', '.join(k + '=?' for k in FIELDS_EDITABLE)}, updated_at=? WHERE req_no=?",
                         [data[k] for k in FIELDS_EDITABLE] + [now_str(), no])
            log_history(conn, no, "修改", changes)
    if changes and str(body.get("notify_qa", "")).lower() in ("1", "true"):
        with get_db() as conn:
            notify_qa_new(dict(conn.execute("SELECT * FROM requests WHERE req_no=?", (no,)).fetchone()))
    return jsonify(ok=True, changed=list(changes.keys()))


@app.post("/api/requests/<no>/result")
def api_result(no):
    f = request.form
    result = (f.get("result") or "").upper()
    end_date = (f.get("test_end_date") or "").strip()
    reason = (f.get("fail_reason") or "").strip()
    tester_id = (f.get("tester_id") or "").strip().upper()
    tester_name = (f.get("tester_name") or "").strip()
    if tester_id and not tester_name:
        emp = find_employee(tester_id)
        tester_name = emp["name"] if emp else ""
    errs = []
    if result not in ("PASS", "FAIL"):
        errs.append("請勾選送測結果 PASS 或 FAIL")
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", end_date):
        errs.append("請填寫測試結束日期")
    if result == "FAIL" and not reason:
        errs.append("結果為 FAIL 時必須填寫原因")
    if not tester_id:
        errs.append("請填寫測試人員員工編號")
    with get_db() as conn:
        old = conn.execute("SELECT * FROM requests WHERE req_no=?", (no,)).fetchone()
    if not old:
        return jsonify(error="查無此單號"), 404
    file = request.files.get("report")
    if (not file or not file.filename) and not old["report_path"] and not old["report_url"]:
        errs.append("請上傳測試報告")
    if errs:
        return jsonify(error="；".join(errs)), 400

    report_name, report_path, report_url, sp_msg = old["report_name"], old["report_path"], old["report_url"], ""
    if file and file.filename:
        orig = os.path.basename(file.filename)
        ext = os.path.splitext(orig)[1]
        safe = secure_filename(os.path.splitext(orig)[0]) or "report"
        report_name = f"{no}_{orig}"
        report_path = f"{no}_{datetime.now():%H%M%S}_{safe}{ext}"
        full = os.path.join(UPLOAD_DIR, report_path)
        file.save(full)
        report_url = ""
        if sharepoint_enabled():
            try:
                report_url = upload_to_sharepoint(full, report_name)
                sp_msg = "已上傳至 SharePoint"
            except Exception as e:  # noqa
                app.logger.exception("SharePoint 上傳失敗")
                sp_msg = f"SharePoint 上傳失敗，報告已保存在伺服器：{e}"

    with db_lock, get_db() as conn:
        conn.execute("""UPDATE requests SET status='已完成', tester_id=?, tester_name=?, test_end_date=?,
                        result=?, fail_reason=?, report_name=?, report_path=?, report_url=?,
                        completed_at=?, updated_at=? WHERE req_no=?""",
                     (tester_id, tester_name, end_date, result, reason if result == "FAIL" else "",
                      report_name, report_path, report_url, now_str(), now_str(), no))
        log_history(conn, no, "填寫測試結果", {"result": result, "by": tester_name or tester_id,
                                           "report": report_name})
        r = dict(conn.execute("SELECT * FROM requests WHERE req_no=?", (no,)).fetchone())
    notify_applicant_result(r)
    return jsonify(ok=True, sharepoint=sp_msg, mail_enabled=mail_enabled(),
                   mailed_to=r["applicant_email"] or "")


@app.get("/api/requests/<no>/report")
def api_report(no):
    with get_db() as conn:
        r = conn.execute("SELECT report_name, report_path FROM requests WHERE req_no=?", (no,)).fetchone()
    if not r or not r["report_path"]:
        abort(404)
    return send_from_directory(UPLOAD_DIR, r["report_path"], as_attachment=True,
                               download_name=r["report_name"])


@app.get("/api/export.xlsx")
def api_export():
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill, Border, Side

    rows = query_requests(request.args)
    wb = Workbook()
    ws = wb.active
    ws.title = "送測申請單"
    cols = [("申請單號", "req_no", 13), ("申請日期", "req_date", 12), ("申請部門", "dept", 12),
            ("送測人員編號", "applicant_id", 13), ("送測人員", "applicant_name", 10),
            ("送測項目", "item", 24), ("版本", "version", 12), ("機種", "model", 14),
            ("說明", "description", 40), ("狀態", "status", 9), ("測試人員", "tester_name", 10),
            ("測試結束日期", "test_end_date", 13), ("送測結果", "result", 9),
            ("FAIL 原因", "fail_reason", 30), ("測試報告", "report_name", 30), ("申請單連結", "_link", 40)]
    title = "送測申請單"
    a = request.args
    if a.get("from") or a.get("to"):
        title += f"（{a.get('from', '')} ~ {a.get('to', '')}）"
    ws.append([title])
    ws["A1"].font = Font(bold=True, size=14)
    ws.append([f"匯出時間：{now_str()}　共 {len(rows)} 筆"])
    ws.append([h for h, _, _ in cols])
    thin = Side(style="thin", color="999999")
    for i, (_, _, w) in enumerate(cols, 1):
        cell = ws.cell(row=3, column=i)
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="1F4E79")
        cell.alignment = Alignment(horizontal="center", vertical="center")
        ws.column_dimensions[cell.column_letter].width = w
    for r in rows:
        r["_link"] = req_link(r["req_no"])
        ws.append([r.get(k) or "" for _, k, _ in cols])
    for row in ws.iter_rows(min_row=3, max_row=ws.max_row, max_col=len(cols)):
        for cell in row:
            cell.border = Border(top=thin, bottom=thin, left=thin, right=thin)
            if cell.row > 3:
                cell.alignment = Alignment(vertical="top", wrap_text=True)
                if cell.column == 13 and cell.value:
                    cell.font = Font(bold=True, color="067647" if cell.value == "PASS" else "B42318")
                if cell.column == len(cols) and cell.value:
                    cell.hyperlink = cell.value
                    cell.font = Font(color="0563C1", underline="single")
    ws.freeze_panes = "B4"
    ws.auto_filter.ref = f"A3:{ws.cell(row=3, column=len(cols)).column_letter}{ws.max_row}"
    bio = io.BytesIO()
    wb.save(bio)
    bio.seek(0)
    if a.get("no") and len(rows) == 1:
        fname = f"送測申請單_{rows[0]['req_no']}.xlsx"
    else:
        fname = f"送測申請單_{a.get('from') or 'all'}_{a.get('to') or ''}.xlsx".replace("_.", ".")
    return send_file(bio, as_attachment=True, download_name=fname,
                     mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


@app.errorhandler(413)
def too_large(_):
    return jsonify(error=f"檔案超過 {MAX_UPLOAD_MB}MB 上限"), 413


init_db()

if __name__ == "__main__":
    if "--prod" in sys.argv:
        from logging.handlers import RotatingFileHandler
        os.makedirs(os.path.join(BASE_DIR, "data"), exist_ok=True)
        h = RotatingFileHandler(os.path.join(BASE_DIR, "data", "server.log"), maxBytes=2_000_000,
                                backupCount=3, encoding="utf-8")
        h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        for lg in (logging.getLogger(), app.logger):
            lg.addHandler(h)
            lg.setLevel(logging.INFO)
        if DIR_SOURCE == "ad":
            threading.Thread(target=_sync_loop, daemon=True).start()
        from waitress import serve
        app.logger.info("送測申請系統啟動：%s:%s（對外網址 %s）", HOST, PORT, BASE_URL)
        serve(app, host=HOST, port=PORT, threads=8)
    else:
        app.run(host=HOST, port=PORT, debug=False)
