# -*- coding: utf-8 -*-
"""
送測申請單系統（Test Request Form）

- 產品管理部 / 產品研發部：新增、修改、查詢送測申請單
- 送出後 EMAIL 通知產品驗證部全體同仁（含單號連結）
- 產品驗證部：單筆或日期區間列印 / 匯出 Excel；填寫測試結果、上傳報告
- 測試結果送出後 EMAIL 通知申請人（含單號連結）
- 簽核流程（核准送測申請）：申請人員 → 測試部門主管/人員 → PM → 申請部門主管/人員，
  每關以個人簽核連結 EMAIL 通知，任一人簽核即到下一關
- 全部簽核後 EMAIL 通知申請人與測試部門所有人開始測試；測試部門測完後查詢單號、上傳報告並結案，
  結案後 EMAIL 通知申請人測試結果；全程保留簽核紀錄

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
import secrets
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

# 表單選項
DEFAULT_MODELS = "U2Diesel,U2Smart,U2Pro,U2ProS,U2SmartONE,U2MobileONE,U2MobileS,X1,A1,SPH,X1-Lite"
MODELS = [m.strip() for m in c("form", "models", DEFAULT_MODELS).split(",") if m.strip()]
URGENCIES = ["普通", "急件"]
IMPACTS = [("軟體", "sw"), ("硬體", "hw"), ("機構", "me"), ("其他", "other")]
IMPACT_KEYS = dict(IMPACTS)

# 簽核：每一關由清單中任一人簽核即可（AD 帳號或 Email 前綴）
APPROVAL_DEFAULTS = {
    "qa_signers": ",".join(QA_MEMBERS) or "raye.lee,rollin.liang,wei.tsai,cheng.jiang,allen",
    "pm_sw": "shelly.huang,lumi.chou", "pm_hw": "martin.chang,miranda.wang",
    "pm_me": "martin.chang,miranda.wang", "pm_other": "walon.ma,zach.lin",
    "mgr_sw": "tony.jiang,nick.hsiao", "mgr_hw": "tony.jiang,ron.tsai",
    "mgr_me": "tony.jiang,cs.chen", "mgr_other": "tony.jiang,raye.lee,walon.ma",
}


def approval_list(key):
    return [a.strip().lower() for a in c("approval", key, APPROVAL_DEFAULTS[key]).split(",") if a.strip()]


# 關卡：0 申請 → 1~3 簽核 → 4 測試中 → 5 結案
STAGES = {0: "申請人員", 1: "測試部門主管/人員", 2: "PM", 3: "申請部門主管/人員", 4: "測試部門（結案）"}
STAGE_STATUS = {1: "測試部門簽核中", 2: "PM簽核中", 3: "主管簽核中", 4: "待測試", 5: "已結案"}
STATUSES = ["測試部門簽核中", "PM簽核中", "主管簽核中", "待測試", "已結案", "已退回"]
EDITABLE_STATUSES = ("測試部門簽核中", "已退回")
SCHEMA_VERSION = 2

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
        CREATE TABLE IF NOT EXISTS signoffs (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            req_no     TEXT NOT NULL,
            round      INTEGER NOT NULL,
            stage      INTEGER NOT NULL,
            stage_name TEXT NOT NULL,
            account    TEXT,
            name       TEXT,
            action     TEXT NOT NULL,        -- 送出 / 重新送出 / 測試完成 / 核准 / 退回
            comment    TEXT,
            at         TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_sign_req ON signoffs(req_no);
        CREATE TABLE IF NOT EXISTS sign_tokens (
            token      TEXT PRIMARY KEY,
            req_no     TEXT NOT NULL,
            round      INTEGER NOT NULL,
            stage      INTEGER NOT NULL,
            account    TEXT,
            name       TEXT,
            email      TEXT,
            created_at TEXT NOT NULL,
            used_at    TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_tok_req ON sign_tokens(req_no);
        CREATE TABLE IF NOT EXISTS attachments (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            req_no      TEXT NOT NULL,
            kind        TEXT NOT NULL,       -- self_test：申請人自測報告
            name        TEXT NOT NULL,
            path        TEXT NOT NULL,
            size        INTEGER,
            uploaded_by TEXT,
            at          TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_att_req ON attachments(req_no);
        """)
        cols = {r[1] for r in conn.execute("PRAGMA table_info(requests)")}
        new_cols = {"urgency": "TEXT DEFAULT '普通'", "fw_version": "TEXT", "pcba_version": "TEXT",
                    "impact": "TEXT", "stage": "INTEGER DEFAULT 1", "round": "INTEGER DEFAULT 1"}
        added = False
        for col, typ in new_cols.items():
            if col not in cols:
                conn.execute(f"ALTER TABLE requests ADD COLUMN {col} {typ}")
                added = True
        if added:
            conn.execute("UPDATE requests SET urgency='普通' WHERE urgency IS NULL")
        ver = conn.execute("PRAGMA user_version").fetchone()[0]
        if ver < 2:
            # 第 2 版流程：簽核在測試之前。舊資料轉換：
            #  已完成 → 已結案；沒有簽核紀錄的待測試（最早的版本）→ 視為已核准、待測試；
            #  有簽核紀錄的待測試 → 回到測試部門簽核
            conn.execute("UPDATE requests SET status='已結案', stage=5 WHERE status='已完成'")
            conn.execute("""UPDATE requests SET stage=4 WHERE status='待測試'
                            AND req_no NOT IN (SELECT req_no FROM signoffs)""")
            conn.execute("UPDATE requests SET status='測試部門簽核中', stage=1 WHERE status='待測試' AND stage=1")
            conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")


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


FOOT = "<p style='color:#888;font-size:12px'>此信由送測申請系統自動發送，請勿直接回覆。</p></div>"


def subj_prefix(r):
    return "【急件】" if r.get("urgency") == "急件" else ""


def versions_text(r):
    parts = []
    if r.get("fw_version"):
        parts.append(f"F/W {r['fw_version']}")
    if r.get("pcba_version"):
        parts.append(f"PCBA {r['pcba_version']}")
    if not parts and r.get("version"):
        parts.append(r["version"])
    return "　".join(parts)


def request_rows(r):
    urg = "<b style='color:#b42318'>急件</b>" if r.get("urgency") == "急件" else "普通"
    rows = [('申請單號', r['req_no']), ('急件', urg), ('申請日期', r['req_date']), ('申請部門', esc(r['dept'])),
            ('送測人員', esc(r['applicant_name'])), ('送測項目', esc(r['item'])),
            ('影響屬性', esc(r.get('impact'))), ('機種', esc(r['model'])),
            ('F/W 版本', esc(r.get('fw_version'))), ('PCBA 版本', esc(r.get('pcba_version')))]
    if r.get("version"):
        rows.append(('版本', esc(r['version'])))
    rows.append(('說明', esc(r['description'])))
    return rows


def resolve_account(acc):
    """AD 帳號 / Email 前綴 → {account, name, email}；通訊錄找不到時用 帳號@公司網域。"""
    a = acc.strip().lower()
    for e in load_employees():
        if a in _member_key(e) or a == (e.get("email") or "").lower():
            return {"account": a, "name": e["name"], "email": e.get("email") or ""}
    dom = mail_domain()
    return {"account": a, "name": a, "email": a if "@" in a else (f"{a}@{dom}" if dom else "")}


def stage_signers(r, stage):
    if stage == 1:
        accs = approval_list("qa_signers")
    else:
        prefix = "pm_" if stage == 2 else "mgr_"
        accs = []
        for imp in [x for x in (r.get("impact") or "").split(",") if x]:
            key = IMPACT_KEYS.get(imp)
            if key:
                accs += [a for a in approval_list(prefix + key) if a not in accs]
        if not accs:  # 沒勾影響屬性時用「其他」
            accs = approval_list(prefix + "other")
    return [resolve_account(a) for a in accs]


def issue_tokens(conn, r, stage):
    """為該關每位簽核人產生個人簽核連結（同一輪同一關已存在就沿用）。"""
    out = []
    for p in stage_signers(r, stage):
        row = conn.execute("SELECT token FROM sign_tokens WHERE req_no=? AND round=? AND stage=? AND account=?",
                           (r["req_no"], r["round"], stage, p["account"])).fetchone()
        tok = row["token"] if row else secrets.token_urlsafe(18)
        if not row:
            conn.execute("""INSERT INTO sign_tokens(token, req_no, round, stage, account, name, email, created_at)
                            VALUES (?,?,?,?,?,?,?,?)""",
                         (tok, r["req_no"], r["round"], stage, p["account"], p["name"], p["email"], now_str()))
        out.append({**p, "token": tok})
    return out


def sign_link(no, token):
    return f"{BASE_URL}/#/view/{no}?t={token}"


def mail_stage(r, stage, signers, note=""):
    """寄個人簽核連結給該關每位簽核人。"""
    what = {1: "測試部門簽核（確認接收此送測申請）", 2: "PM 簽核", 3: "申請部門主管簽核"}[stage]
    for p in signers:
        link = sign_link(r["req_no"], p["token"])
        html = f"""<div style='font-family:Microsoft JhengHei,Arial'>
<p>{esc(p['name'])} 您好，</p>
<p>送測申請單 <b>{r['req_no']}</b> 需要您<b>{what}</b>。{note}</p>
{mail_table(request_rows(r))}
<p style='margin:18px 0'><a href='{link}' style='background:#1f4e79;color:#fff;padding:10px 22px;border-radius:6px;text-decoration:none'>開啟申請單並簽核</a></p>
<p style='font-size:12px;color:#666'>此連結為您個人的簽核連結，請勿轉寄。任一位簽核人簽核後即進入下一關。<br>{link}</p>
{FOOT}"""
        send_mail_async([p["email"]], f"{subj_prefix(r)}[送測簽核] {r['req_no']} {r['item']}（{STAGES[stage]}）", html)


def qa_all_mails():
    """測試部門所有人：驗證部同仁 + 測試部門簽核人。"""
    mails = list(qa_recipients()) + [p["email"] for p in stage_signers({}, 1)]
    seen, out = set(), []
    for m in mails:
        if m and m.lower() not in seen:
            seen.add(m.lower())
            out.append(m)
    return out


def notify_qa_new(r, signers):
    """新申請：寄個人簽核連結給測試部門簽核人。"""
    mail_stage(r, 1, signers)
    return len(signers)


def notify_signoff_done(r, signs):
    """全部簽核完成：通知測試部門所有人開始測試，並通知申請人。"""
    link = req_link(r["req_no"])
    html = f"""<div style='font-family:Microsoft JhengHei,Arial'>
<p>測試部門 各位同仁好，</p>
<p>送測申請單 <b>{r['req_no']}</b> 已完成簽核，<b>請開始執行測試</b>。測試完成後請開啟申請單上傳測試報告並結案。</p>
{mail_table(request_rows(r))}
<p>簽核紀錄：</p>{signoff_table_html(signs)}
<p>申請單：<a href='{link}'>{link}</a></p>{FOOT}"""
    send_mail_async(qa_all_mails(), f"{subj_prefix(r)}[開始測試] {r['req_no']} {r['item']}", html)
    html2 = f"""<div style='font-family:Microsoft JhengHei,Arial'>
<p>{esc(r['applicant_name'])} 您好，</p>
<p>您的送測申請 <b>{r['req_no']}</b>（{esc(r['item'])}）<b style='color:#067647'>已完成簽核</b>，已通知測試部門開始測試。</p>
<p>簽核紀錄：</p>{signoff_table_html(signs)}
<p>申請單連結：<a href='{link}'>{link}</a></p>{FOOT}"""
    send_mail_async([r["applicant_email"]], f"{subj_prefix(r)}[送測簽核完成] {r['req_no']} {r['item']}", html2)


def notify_applicant_result(r):
    link = req_link(r["req_no"])
    color = "#067647" if r["result"] == "PASS" else "#b42318"
    rows = [('申請單號', r['req_no']), ('送測項目', esc(r['item'])), ('版本', esc(versions_text(r))),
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
<p>您的送測申請 <b>{r['req_no']}</b> 已完成測試並結案，結果為 <b style='color:{color}'>{r['result']}</b>。</p>
{mail_table(rows)}
<p>申請單連結：<a href='{link}'>{link}</a></p>{FOOT}"""
    send_mail_async([r["applicant_email"]], f"{subj_prefix(r)}[送測結案 {r['result']}] {r['req_no']} {r['item']}", html)


def signoff_table_html(signs):
    rows = "".join(f"<tr><td style='padding:5px 10px;border:1px solid #d0d5dd'>{esc(s['stage_name'])}</td>"
                   f"<td style='padding:5px 10px;border:1px solid #d0d5dd'>{esc(s['name'])}</td>"
                   f"<td style='padding:5px 10px;border:1px solid #d0d5dd'>{esc(s['action'])}</td>"
                   f"<td style='padding:5px 10px;border:1px solid #d0d5dd'>{esc(s['comment'])}</td>"
                   f"<td style='padding:5px 10px;border:1px solid #d0d5dd;white-space:nowrap'>{s['at']}</td></tr>"
                   for s in signs)
    th = "".join(f"<th style='padding:5px 10px;border:1px solid #d0d5dd;background:#f2f4f7'>{h}</th>"
                 for h in ("關卡", "簽核人", "動作", "意見", "時間"))
    return f"<table style='border-collapse:collapse;font-size:13px;font-family:Microsoft JhengHei,Arial'><tr>{th}</tr>{rows}</table>"


def notify_applicant_rejected(r, who, stage_name, comment):
    link = req_link(r["req_no"])
    html = f"""<div style='font-family:Microsoft JhengHei,Arial'>
<p>{esc(r['applicant_name'])} 您好，</p>
<p>您的送測申請 <b>{r['req_no']}</b>（{esc(r['item'])}）在「{esc(stage_name)}」被 <b>{esc(who)}</b> <b style='color:#b42318'>退回</b>。</p>
<p>退回原因：{esc(comment)}</p>
<p>請開啟申請單修改後按「重新送出」：<a href='{link}'>{link}</a></p>{FOOT}"""
    send_mail_async([r["applicant_email"]], f"{subj_prefix(r)}[送測退回] {r['req_no']} {r['item']}", html)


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
FIELDS_EDITABLE = ["dept", "applicant_id", "applicant_name", "applicant_email", "urgency",
                   "item", "fw_version", "pcba_version", "model", "impact", "description"]


def validate_apply(data):
    errs = []
    if data.get("dept") not in APPLY_DEPTS:
        errs.append(f"申請部門須為：{'、'.join(APPLY_DEPTS)}")
    if not data.get("applicant_name"):
        errs.append("請填寫送測人員")
    if not data.get("item"):
        errs.append("請填寫送測項目")
    if not data.get("impact"):
        errs.append("請勾選影響屬性")
    if not data.get("model"):
        errs.append("請選擇或輸入機種")
    em = data.get("applicant_email") or ""
    if em and not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", em):
        errs.append("Email 格式不正確")
    return errs


def clean(data):
    out = {}
    for k in FIELDS_EDITABLE:
        v = data.get(k)
        if isinstance(v, list):
            v = ",".join(v)
        out[k] = (str(v).strip() if v is not None else "")
    out["applicant_id"] = out["applicant_id"].upper()
    out["urgency"] = out["urgency"] if out["urgency"] in URGENCIES else "普通"
    imp = [x.strip() for x in out["impact"].split(",") if x.strip() in IMPACT_KEYS]
    out["impact"] = ",".join(i for i, _ in IMPACTS if i in imp)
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
    if args.get("urgency"):
        sql += " AND urgency = ?"
        p.append(args["urgency"])
    if args.get("q"):
        kw = f"%{args['q'].strip()}%"
        sql += (" AND (item LIKE ? OR version LIKE ? OR fw_version LIKE ? OR pcba_version LIKE ? OR model LIKE ?"
                " OR applicant_name LIKE ? OR applicant_id LIKE ? OR description LIKE ? OR impact LIKE ?)")
        p += [kw] * 9
    sql += " ORDER BY req_no DESC LIMIT 1000"
    with get_db() as conn:
        return [dict(r) for r in conn.execute(sql, p).fetchall()]


def get_req(conn, no):
    r = conn.execute("SELECT * FROM requests WHERE req_no=?", (no,)).fetchone()
    return dict(r) if r else None


def get_signs(conn, no):
    return [dict(x) for x in conn.execute(
        "SELECT round, stage, stage_name, account, name, action, comment, at FROM signoffs WHERE req_no=? ORDER BY id",
        (no,)).fetchall()]


def add_sign(conn, r, stage, who, action, comment=""):
    conn.execute("""INSERT INTO signoffs(req_no, round, stage, stage_name, account, name, action, comment, at)
                    VALUES (?,?,?,?,?,?,?,?,?)""",
                 (r["req_no"], r["round"], stage, STAGES[stage], who.get("account", ""), who.get("name", ""),
                  action, comment, now_str()))


def check_token(conn, r, token, stage=None):
    """回傳簽核人（dict）或 None：token 必須屬於這張單目前這一輪、目前這一關。"""
    if not token:
        return None
    t = conn.execute("SELECT * FROM sign_tokens WHERE token=? AND req_no=?", (token, r["req_no"])).fetchone()
    if not t or t["round"] != r["round"] or t["stage"] != r["stage"] or r["status"] == "已退回":
        return None
    if stage is not None and t["stage"] != stage:
        return None
    return dict(t)


def applicant_who(r):
    return {"account": r.get("applicant_id") or "", "name": r.get("applicant_name") or ""}


def save_upload(file, no, prefix):
    orig = os.path.basename(file.filename)
    ext = os.path.splitext(orig)[1]
    safe = secure_filename(os.path.splitext(orig)[0]) or "file"
    path = f"{no}_{prefix}_{datetime.now():%H%M%S%f}_{safe}{ext}"
    full = os.path.join(UPLOAD_DIR, path)
    file.save(full)
    return orig, path, full


# ---------------------------------------------------------------- 路由
@app.get("/")
def index():
    return send_from_directory(os.path.join(BASE_DIR, "static"), "index.html")


@app.get("/api/config")
def api_config():
    flow = {k: [resolve_account(a)["name"] for a in approval_list(k)] for k in APPROVAL_DEFAULTS}
    return jsonify(apply_depts=APPLY_DEPTS, qa_dept=QA_DEPT, sharepoint_folder=SHAREPOINT_FOLDER_URL,
                   sharepoint_upload=sharepoint_enabled(), mail_enabled=mail_enabled(),
                   max_upload_mb=MAX_UPLOAD_MB, models=MODELS, urgencies=URGENCIES,
                   impacts=[i for i, _ in IMPACTS], statuses=STATUSES, stages=STAGES, flow=flow,
                   editable_statuses=list(EDITABLE_STATUSES), testers=tester_list())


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
        r = get_req(conn, no)
        if not r:
            return jsonify(error="查無此單號"), 404
        r["history"] = [dict(h) for h in conn.execute(
            "SELECT action, detail, at FROM history WHERE req_no=? ORDER BY id", (no,)).fetchall()]
        r["signoffs"] = get_signs(conn, no)
        r["attachments"] = [dict(a) for a in conn.execute(
            "SELECT id, kind, name, size, uploaded_by, at FROM attachments WHERE req_no=? ORDER BY id", (no,))]
        me = check_token(conn, r, request.args.get("t"))
    r["me"] = {"name": me["name"], "account": me["account"], "stage": me["stage"]} if me else None
    # 目前這一關、以及之後各關的簽核人名單（顯示用）
    r["signers"] = {st: [p["name"] for p in stage_signers(r, st)] for st in (1, 2, 3)}
    r["signer_accounts"] = ([{"account": p["account"], "name": p["name"]} for p in stage_signers(r, r["stage"])]
                            if r["stage"] in (1, 2, 3) and r["status"] != "已退回" else [])
    return jsonify(r)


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
                             status, stage, round, created_at, updated_at)
                             VALUES (?,?,?,{','.join('?' * len(FIELDS_EDITABLE))},'測試部門簽核中',1,1,?,?)""",
                         [no, d, seq] + [data[k] for k in FIELDS_EDITABLE] + [ts, ts])
            r = get_req(conn, no)
            add_sign(conn, r, 0, applicant_who(r), "送出")
            signers = issue_tokens(conn, r, 1)
            log_history(conn, no, "新增", {"by": data["applicant_name"]})
            conn.execute("COMMIT")
        except ValueError as e:
            conn.execute("ROLLBACK")
            return jsonify(error=str(e)), 400
        except Exception:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()
    n = notify_qa_new(r, signers)
    return jsonify(req_no=no, mailed_to=n, mail_enabled=mail_enabled(), link=req_link(no)), 201


@app.put("/api/requests/<no>")
def api_update(no):
    body = request.get_json(force=True) or {}
    data = clean(body)
    errs = validate_apply(data)
    if errs:
        return jsonify(error="；".join(errs)), 400
    with db_lock, get_db() as conn:
        old = get_req(conn, no)
        if not old:
            return jsonify(error="查無此單號"), 404
        if old["status"] not in EDITABLE_STATUSES:
            return jsonify(error="此單已有人簽核，無法修改申請內容（如需修改請簽核人退回）"), 409
        changes = {k: [old[k], data[k]] for k in FIELDS_EDITABLE if (old[k] or "") != data[k]}
        if changes:
            conn.execute(f"UPDATE requests SET {', '.join(k + '=?' for k in FIELDS_EDITABLE)}, updated_at=? WHERE req_no=?",
                         [data[k] for k in FIELDS_EDITABLE] + [now_str(), no])
            log_history(conn, no, "修改", changes)
    if changes and old["status"] == "測試部門簽核中" and str(body.get("notify_qa", "")).lower() in ("1", "true"):
        with db_lock, get_db() as conn:
            r = get_req(conn, no)
            signers = issue_tokens(conn, r, 1)
        notify_qa_new(r, signers)
    return jsonify(ok=True, changed=list(changes.keys()))


@app.post("/api/requests/<no>/resubmit")
def api_resubmit(no):
    """被退回的單，申請人修改後重新送出：整個流程重新開始。"""
    with db_lock, get_db() as conn:
        r = get_req(conn, no)
        if not r:
            return jsonify(error="查無此單號"), 404
        if r["status"] != "已退回":
            return jsonify(error="只有被退回的單可以重新送出"), 409
        conn.execute("""UPDATE requests SET status='測試部門簽核中', stage=1, round=round+1, result=NULL, fail_reason=NULL,
                        tester_id=NULL, tester_name=NULL, test_end_date=NULL, completed_at=NULL, updated_at=?
                        WHERE req_no=?""", (now_str(), no))
        r = get_req(conn, no)
        add_sign(conn, r, 0, applicant_who(r), "重新送出")
        signers = issue_tokens(conn, r, 1)
        log_history(conn, no, "重新送出", {"round": r["round"]})
    n = notify_qa_new(r, signers)
    return jsonify(ok=True, mailed_to=n)


def tester_list():
    """可結案的測試部門人員：測試部門簽核人 + 通訊錄中的驗證部同仁。"""
    out, seen = [], set()
    for p in stage_signers({}, 1):
        if p["account"] not in seen:
            seen.add(p["account"])
            out.append({"account": p["account"], "name": p["name"]})
    for e in load_employees():
        if is_qa(e):
            acc = (e.get("account") or e.get("email", "").split("@")[0] or e["id"]).lower()
            if acc not in seen:
                seen.add(acc)
                out.append({"account": acc, "name": e["name"]})
    return out


@app.post("/api/requests/<no>/close")
def api_close(no):
    """測試部門：測試完成後上傳測試報告並結案。"""
    f = request.form
    result = (f.get("result") or "").upper()
    end_date = (f.get("test_end_date") or "").strip()
    reason = (f.get("fail_reason") or "").strip()
    acc = (f.get("tester") or "").strip().lower()
    tester = next((t for t in tester_list() if t["account"] == acc), None)
    with get_db() as conn:
        old = get_req(conn, no)
    if not old:
        return jsonify(error="查無此單號"), 404
    if old["status"] != "待測試":
        return jsonify(error="此單尚未完成簽核，或已結案" if old["status"] != "已結案" else "此單已結案"), 409
    errs = []
    if not tester:
        errs.append("請選擇測試人員（測試部門）")
    if result not in ("PASS", "FAIL"):
        errs.append("請勾選送測結果 PASS 或 FAIL")
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", end_date):
        errs.append("請填寫測試結束日期")
    if result == "FAIL" and not reason:
        errs.append("結果為 FAIL 時必須填寫原因")
    file = request.files.get("report")
    if (not file or not file.filename) and not old["report_path"] and not old["report_url"]:
        errs.append("請上傳測試報告")
    if errs:
        return jsonify(error="；".join(errs)), 400

    report_name, report_path, report_url, sp_msg = old["report_name"], old["report_path"], old["report_url"], ""
    if file and file.filename:
        orig, report_path, full = save_upload(file, no, "report")
        report_name = f"{no}_{orig}"
        report_url = ""
        if sharepoint_enabled():
            try:
                report_url = upload_to_sharepoint(full, report_name)
                sp_msg = "已上傳至 SharePoint"
            except Exception as e:  # noqa
                app.logger.exception("SharePoint 上傳失敗")
                sp_msg = f"SharePoint 上傳失敗，報告已保存在伺服器：{e}"

    with db_lock, get_db() as conn:
        conn.execute("""UPDATE requests SET status='已結案', stage=5, tester_id=?, tester_name=?, test_end_date=?,
                        result=?, fail_reason=?, report_name=?, report_path=?, report_url=?, completed_at=?, updated_at=?
                        WHERE req_no=?""",
                     (tester["account"], tester["name"], end_date, result, reason if result == "FAIL" else "",
                      report_name, report_path, report_url, now_str(), now_str(), no))
        r = get_req(conn, no)
        add_sign(conn, r, 4, tester, "測試結案", f"{result}" + (f"：{reason}" if result == "FAIL" else ""))
        log_history(conn, no, "測試結案", {"result": result, "by": tester["name"], "report": report_name})
    notify_applicant_result(r)
    return jsonify(ok=True, sharepoint=sp_msg, mail_enabled=mail_enabled(), mailed_to=r["applicant_email"] or "")


@app.post("/api/requests/<no>/sign")
def api_sign(no):
    """測試部門 / PM / 申請部門主管簽核：action = approve / reject"""
    body = request.get_json(force=True) or {}
    action = body.get("action")
    comment = (body.get("comment") or "").strip()
    if action not in ("approve", "reject"):
        return jsonify(error="action 錯誤"), 400
    if action == "reject" and not comment:
        return jsonify(error="退回時請填寫原因"), 400
    with db_lock, get_db() as conn:
        r = get_req(conn, no)
        if not r:
            return jsonify(error="查無此單號"), 404
        me = check_token(conn, r, body.get("t"))
        if not me or me["stage"] not in (1, 2, 3):
            return jsonify(error="簽核連結已失效（可能已有其他人簽核），請重新整理頁面"), 403
        stage = me["stage"]
        conn.execute("UPDATE sign_tokens SET used_at=? WHERE token=?", (now_str(), me["token"]))
        if action == "reject":
            conn.execute("UPDATE requests SET status='已退回', updated_at=? WHERE req_no=?", (now_str(), no))
            add_sign(conn, r, stage, me, "退回", comment)
            log_history(conn, no, "退回", {"by": me["name"], "stage": STAGES[stage]})
            r = get_req(conn, no)
            nxt = None
        else:
            add_sign(conn, r, stage, me, "核准", comment)
            log_history(conn, no, "核准", {"by": me["name"], "stage": STAGES[stage]})
            if stage < 3:
                conn.execute("UPDATE requests SET status=?, stage=?, updated_at=? WHERE req_no=?",
                             (STAGE_STATUS[stage + 1], stage + 1, now_str(), no))
                r = get_req(conn, no)
                nxt = issue_tokens(conn, r, stage + 1)
            else:  # 簽核完成 → 待測試
                conn.execute("UPDATE requests SET status='待測試', stage=4, updated_at=? WHERE req_no=?",
                             (now_str(), no))
                r = get_req(conn, no)
                nxt = []
        signs = get_signs(conn, no)
    if action == "reject":
        notify_applicant_rejected(r, me["name"], STAGES[stage], comment)
        return jsonify(ok=True, status=r["status"])
    if nxt:
        mail_stage(r, r["stage"], nxt)
    else:
        notify_signoff_done(r, [x for x in signs if x["round"] == r["round"]])
    return jsonify(ok=True, status=r["status"], next=[p["name"] for p in nxt])


@app.post("/api/requests/<no>/remind")
def api_remind(no):
    """重寄目前這一關的簽核連結：指定 account 只寄給那個人（「寄簽核連結給我」），否則寄給該關所有人。"""
    body = request.get_json(force=True) or {}
    acc = (body.get("account") or "").strip().lower()
    with db_lock, get_db() as conn:
        r = get_req(conn, no)
        if not r:
            return jsonify(error="查無此單號"), 404
        if r["status"] == "已退回" or r["stage"] not in (1, 2, 3):
            return jsonify(error="此單目前不需要簽核"), 409
        signers = issue_tokens(conn, r, r["stage"])
    if acc:
        signers = [p for p in signers if p["account"] == acc]
        if not signers:
            return jsonify(error="您不是這一關的簽核人"), 403
    mail_stage(r, r["stage"], signers, "（重新寄送）")
    return jsonify(ok=True, sent=[p["name"] for p in signers], mail_enabled=mail_enabled())


@app.post("/api/requests/<no>/attachments")
def api_attach(no):
    with get_db() as conn:
        r = get_req(conn, no)
    if not r:
        return jsonify(error="查無此單號"), 404
    if r["status"] not in EDITABLE_STATUSES:
        return jsonify(error="此單已進入簽核，無法再上傳附件"), 409
    files = [f for f in request.files.getlist("files") if f and f.filename]
    saved = []
    with db_lock, get_db() as conn:
        for f in files:
            orig, path, full = save_upload(f, no, "att")
            conn.execute("INSERT INTO attachments(req_no, kind, name, path, size, uploaded_by, at) VALUES (?,?,?,?,?,?,?)",
                         (no, "self_test", orig, path, os.path.getsize(full), r["applicant_name"], now_str()))
            saved.append(orig)
        if saved:
            log_history(conn, no, "上傳自測報告", {"files": saved})
    return jsonify(ok=True, saved=saved)


@app.get("/api/attachments/<int:aid>")
def api_attach_get(aid):
    with get_db() as conn:
        a = conn.execute("SELECT * FROM attachments WHERE id=?", (aid,)).fetchone()
    if not a:
        abort(404)
    return send_from_directory(UPLOAD_DIR, a["path"], as_attachment=True, download_name=a["name"])


@app.delete("/api/attachments/<int:aid>")
def api_attach_del(aid):
    with db_lock, get_db() as conn:
        a = conn.execute("SELECT a.*, r.status FROM attachments a JOIN requests r ON r.req_no=a.req_no WHERE a.id=?",
                         (aid,)).fetchone()
        if not a:
            return jsonify(error="查無附件"), 404
        if a["status"] not in EDITABLE_STATUSES:
            return jsonify(error="已進入簽核，無法刪除附件"), 409
        conn.execute("DELETE FROM attachments WHERE id=?", (aid,))
        log_history(conn, a["req_no"], "刪除自測報告", {"file": a["name"]})
    try:
        os.remove(os.path.join(UPLOAD_DIR, a["path"]))
    except OSError:
        pass
    return jsonify(ok=True)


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
    cols = [("申請單號", "req_no", 13), ("急件", "urgency", 7), ("申請日期", "req_date", 12), ("申請部門", "dept", 12),
            ("送測人員", "applicant_name", 14), ("送測項目", "item", 24), ("影響屬性", "impact", 14),
            ("機種", "model", 14), ("F/W 版本", "fw_version", 12), ("PCBA 版本", "pcba_version", 12),
            ("說明", "description", 40), ("自測報告", "_att", 26), ("狀態", "status", 11),
            ("測試人員", "tester_name", 14), ("測試結束日期", "test_end_date", 13), ("送測結果", "result", 9),
            ("FAIL 原因", "fail_reason", 30), ("測試報告", "report_name", 30),
            ("測試部門簽核", "_s1", 22), ("PM 簽核", "_s2", 22), ("申請部門主管簽核", "_s3", 22),
            ("申請單連結", "_link", 40)]
    result_col = [k for _, k, _ in cols].index("result") + 1
    all_signs = {}
    with get_db() as conn:
        for r in rows:
            r["_att"] = "\n".join(a["name"] for a in conn.execute(
                "SELECT name FROM attachments WHERE req_no=? ORDER BY id", (r["req_no"],)))
            signs = get_signs(conn, r["req_no"])
            all_signs[r["req_no"]] = signs
            cur = [x for x in signs if x["round"] == r["round"]]
            for st in (1, 2, 3):
                last = [x for x in cur if x["stage"] == st]
                r[f"_s{st}"] = f"{last[-1]['name']} {last[-1]['action']}\n{last[-1]['at']}" if last else ""
            if not r.get("fw_version") and r.get("version"):
                r["fw_version"] = r["version"]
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
                if cell.column == result_col and cell.value:
                    cell.font = Font(bold=True, color="067647" if cell.value == "PASS" else "B42318")
                if cell.column == len(cols) and cell.value:
                    cell.hyperlink = cell.value
                    cell.font = Font(color="0563C1", underline="single")
    ws.freeze_panes = "B4"
    ws.auto_filter.ref = f"A3:{ws.cell(row=3, column=len(cols)).column_letter}{ws.max_row}"
    # 第二頁：完整簽核紀錄
    ws2 = wb.create_sheet("簽核紀錄")
    hdr = [("申請單號", 13), ("輪次", 6), ("關卡", 18), ("簽核人", 18), ("動作", 10), ("意見", 40), ("時間", 20)]
    ws2.append([h for h, _ in hdr])
    for i, (_, w) in enumerate(hdr, 1):
        cell = ws2.cell(row=1, column=i)
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="1F4E79")
        ws2.column_dimensions[cell.column_letter].width = w
    for no in [r["req_no"] for r in rows]:
        for x in all_signs.get(no, []):
            ws2.append([no, x["round"], x["stage_name"], x["name"], x["action"], x["comment"] or "", x["at"]])
    ws2.freeze_panes = "A2"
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
