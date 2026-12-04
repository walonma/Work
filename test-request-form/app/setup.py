# -*- coding: utf-8 -*-
"""
送測申請單系統 一鍵安裝 / 啟動（由 Start.bat 以系統管理員身分執行）

流程：
  1. 偵測本機 IP、挑選可用連接埠
  2. 連公司 AD 讀通訊錄（加入網域的電腦免帳密）、找出產品驗證部同仁
  3. 自動找公司 Exchange（地端伺服器或 Exchange Online MX）並寄測試信確認
  4. 寫入 config.ini、開防火牆、註冊開機自動啟動（工作排程器，SYSTEM 身分）
  5. 啟動並顯示大家可以連線的網址

  python setup.py            安裝 / 重新啟動
  python setup.py --stop     停止服務
  python setup.py --uninstall 移除自動啟動與防火牆規則（資料保留）
"""
import configparser
import getpass
import json
import os
import smtplib
import socket
import subprocess
import sys
import time
import urllib.request
from collections import Counter
from datetime import datetime
from email.message import EmailMessage
from email.utils import formataddr
from xml.sax.saxutils import escape as xml_escape

import winutil

APP_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(APP_DIR)
CFG_PATH = os.path.join(APP_DIR, "config.ini")
EXAMPLE_PATH = os.path.join(APP_DIR, "config.example.ini")
DATA_DIR = os.path.join(APP_DIR, "data")
TASK = "TestRequestForm"
FW_RULE = "TestRequestForm"
PORT_CANDIDATES = [8080, 8081, 8088, 8090, 8000, 8888]
NO_WINDOW = winutil.NO_WINDOW


# ---------------------------------------------------------------- 介面
def title(t):
    print("\n" + "=" * 64 + f"\n  {t}\n" + "=" * 64)


def info(t):
    print("  " + t)


def ok(t):
    print("  [OK] " + t)


def warn(t):
    print("  [!!] " + t)


def ask(prompt, default=""):
    s = input(f"  > {prompt}" + (f" [{default}]" if default else "") + "：").strip()
    return s or default


def ask_yes(prompt, default=True):
    s = ask(prompt + (" (Y/n)" if default else " (y/N)")).lower()
    return default if not s else s.startswith("y")


def run(cmd):
    return subprocess.run(cmd, capture_output=True, creationflags=NO_WINDOW)


# ---------------------------------------------------------------- 設定檔
def read_cfg():
    cp = configparser.ConfigParser(interpolation=None)
    cp.read(CFG_PATH if os.path.exists(CFG_PATH) else EXAMPLE_PATH, encoding="utf-8")
    return cp


def g(cp, sec, key, default=""):
    return cp.get(sec, key, fallback=default).strip()


def write_cfg(st):
    text = f"""; 送測申請系統設定檔（由 Start.bat 自動產生，可手動修改後重新執行 Start.bat 生效）
; 產生時間：{datetime.now():%Y-%m-%d %H:%M}

[setup]
done = 1
installed_by = {st['installed_by']}

[server]
host = 0.0.0.0
port = {st['port']}
; auto_ip = true：每次啟動自動偵測本機 IP 並更新 base_url（EMAIL 連結用）
auto_ip = true
base_url = {st['base_url']}
db_file = data/test_requests.db
upload_dir = data/uploads
max_upload_mb = 50

[departments]
apply = {st['apply']}
qa = {st['qa']}
; 通訊錄「部門」欄位含有下列任一字串者，視為驗證部同仁（逗號分隔）
qa_match = {st['qa_match']}
; 一定要收新申請通知的同仁（AD 帳號或 Email 前綴，逗號分隔）
qa_members = {st['qa_members']}
qa_extra_mails = {st['qa_extra_mails']}

[directory]
; ad：自動從公司 AD 同步；csv：讀 employees.csv
source = {st['dir_source']}
; 員工編號使用的 AD 屬性：employeeID / employeeNumber / account（登入帳號）
id_attr = {st['id_attr']}
refresh_hours = 6
; 電腦未加入網域時才需要（密碼已加密，只有這台電腦能解開）
ad_server = {st['ad_server']}
ad_user = {st['ad_user']}
ad_password = {st['ad_password']}
employee_csv = employees.csv

[smtp]
enabled = {'true' if st['mail_enabled'] else 'false'}
; 模式：{st['mail_mode']}
host = {st['smtp_host']}
port = {st['smtp_port']}
; auto / starttls / ssl / none
security = {st['smtp_security']}
username = {st['smtp_user']}
password_enc = {st['smtp_password']}
from_addr = {st['from_addr']}
from_name = 送測申請系統

[form]
; 機種下拉選單（逗號分隔，使用者也可以自行輸入其他機種）
models = {st['models']}

[approval]
; 簽核流程：申請人員 → 測試部門主管/人員 → PM → 申請部門主管/人員
; 每一關由清單中「任一人」簽核即可；填 AD 帳號或 Email 前綴，逗號分隔
; 依「影響屬性」決定 PM 與申請部門主管（勾多個屬性時取聯集）
qa_signers = {st['qa_signers']}
pm_sw = {st['pm_sw']}
pm_hw = {st['pm_hw']}
pm_me = {st['pm_me']}
pm_other = {st['pm_other']}
mgr_sw = {st['mgr_sw']}
mgr_hw = {st['mgr_hw']}
mgr_me = {st['mgr_me']}
mgr_other = {st['mgr_other']}

[sharepoint]
folder_url = {st['sp_folder']}
upload_enabled = {st['sp_upload']}
tenant_id = {st['sp_tenant']}
client_id = {st['sp_client']}
client_secret = {st['sp_secret']}
"""
    with open(CFG_PATH, "w", encoding="utf-8") as f:
        f.write(text)


# ---------------------------------------------------------------- 1. 網路
def step_network(st, cp):
    title("1/5 偵測網路")
    stop_task(quiet=True)
    time.sleep(1)
    ip = winutil.local_ip()
    ok(f"本機 IP：{ip}")
    prefer = int(g(cp, "server", "port", "0") or 0) if os.path.exists(CFG_PATH) else 0
    for p in ([prefer] if prefer else []) + PORT_CANDIDATES:
        if winutil.port_free(p):
            st["port"] = p
            break
    else:
        st["port"] = int(ask("找不到可用的連接埠，請輸入一個", "9000"))
    ok(f"使用連接埠：{st['port']}")
    st["ip"] = ip
    st["base_url"] = f"http://{ip}" + ("" if st["port"] == 80 else f":{st['port']}")


# ---------------------------------------------------------------- 2. 通訊錄
def step_directory(st, cp):
    title("2/5 連線公司 AD 通訊錄")
    st.update(dir_source="csv", id_attr="employeeID", ad_server="", ad_user="", ad_password="", me=None,
              exchange_servers=[])
    info("以目前登入的網域帳號讀取 AD（不需要密碼）…")
    res = winutil.ad_query("probe")
    server = user = pw = ""
    while not res.get("ok"):
        warn("無法直接讀取 AD：" + (res.get("error") or "未知錯誤"))
        info("可能這台電腦沒有加入公司網域。可以改用 AD 帳號密碼連線（只用來讀取通訊錄）。")
        server = ask("AD 網域名稱或網域控制站（例 anser.local，直接按 Enter 改用 employees.csv）",
                     g(cp, "directory", "ad_server"))
        if not server:
            warn("改用 app\\employees.csv 當通訊錄，請自行維護。")
            return
        user = ask("AD 帳號（例 ANSER\\walon.ma 或 walon.ma@anser-coding.com）", g(cp, "directory", "ad_user"))
        pw = getpass.getpass("  > AD 密碼（輸入時不會顯示）：")
        res = winutil.ad_query("probe", server, user, pw)

    raw = res.get("users") or []
    st["id_attr"] = winutil.pick_id_attr(raw)
    users = winutil.normalize_users(raw, st["id_attr"])
    st.update(dir_source="ad", ad_server=server, ad_user=user, ad_password=winutil.protect(pw) if pw else "",
              me=res.get("me"), exchange_servers=res.get("exchange_servers") or [], users=users)
    ok(f"AD 網域：{res.get('domain')}，讀到 {len(users)} 位啟用中的員工")
    label = {"employeeID": "AD 的 employeeID 欄位", "employeeNumber": "AD 的 employeeNumber 欄位",
             "account": "登入帳號（AD 沒有填員工編號）"}[st["id_attr"]]
    ok(f"「員工編號」使用：{label}")
    if users:
        u = users[0]
        info(f"範例：{u['id']}  {u['name']}  {u['dept']}  {u['email']}")

    # 找產品驗證部
    depts = Counter(u["dept"] for u in users if u["dept"])
    qa = st["qa"]
    if qa in depts:
        st["qa_match"] = qa
    else:
        cands = [d for d in depts if "驗證" in d or "QA" in d.upper() or "品保" in d]
        warn(f"AD 裡找不到部門名稱完全等於「{qa}」的人。")
        if cands:
            for i, d in enumerate(cands, 1):
                info(f"  {i}. {d}（{depts[d]} 人）")
            s = ask("請輸入驗證部對應的編號（可多個，用逗號分隔），或直接輸入部門名稱", "1")
            picked = []
            for part in s.split(","):
                part = part.strip()
                picked.append(cands[int(part) - 1] if part.isdigit() and 0 < int(part) <= len(cands) else part)
            st["qa_match"] = ",".join(p for p in picked if p)
        else:
            info("AD 中的部門有：" + "、".join(list(depts)[:40]))
            st["qa_match"] = ask("請輸入驗證部在 AD 中的部門名稱", qa)
    match = [m.strip() for m in st["qa_match"].split(",") if m.strip()]
    members = {m.strip().lower() for m in st.get("qa_members", "").split(",") if m.strip()}
    qa_people = [u for u in users if any(m in u["dept"] for m in match)
                 or {u["account"].lower(), u["email"].split("@")[0].lower()} & members]
    ok(f"驗證部同仁 {len(qa_people)} 位，其中 {sum(1 for u in qa_people if u['email'])} 位有 Email："
       + "、".join(u["name"] for u in qa_people[:15]) + ("…" if len(qa_people) > 15 else ""))

    os.makedirs(DATA_DIR, exist_ok=True)
    with open(os.path.join(DATA_DIR, "directory.json"), "w", encoding="utf-8") as f:
        json.dump({"synced_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "domain": res.get("domain"),
                   "users": users}, f, ensure_ascii=False)


# ---------------------------------------------------------------- 3. Email
def try_send(host, port, security, user, pw, from_addr, to_addr):
    msg = EmailMessage()
    msg["Subject"] = "送測申請系統 安裝測試信"
    msg["From"] = formataddr(("送測申請系統", from_addr))
    msg["To"] = to_addr
    msg.set_content(f"這是送測申請系統的安裝測試信。\n伺服器：{host}:{port}\n時間：{datetime.now():%Y-%m-%d %H:%M:%S}\n"
                    "收到這封信代表系統可以正常寄出通知。")
    if security == "ssl":
        s = smtplib.SMTP_SSL(host, port, timeout=20)
    else:
        s = smtplib.SMTP(host, port, timeout=20)
        s.ehlo()
        if security == "starttls" or (security == "auto" and s.has_extn("starttls")):
            s.starttls()
            s.ehlo()
    try:
        if user:
            s.login(user, pw)
        s.send_message(msg)
    finally:
        try:
            s.quit()
        except Exception:  # noqa
            pass


def tcp_open(host, port):
    try:
        socket.create_connection((host, port), timeout=6).close()
        return True
    except OSError:
        return False


def confirm_received(to_addr):
    info(f"已寄出測試信到 {to_addr}，請到 Outlook 查看（約 1 分鐘內）。")
    while True:
        s = ask("1=收件匣有收到  2=在垃圾郵件  3=沒收到（再等一下可按 Enter 重問）")
        if s in ("1", "2", "3"):
            return int(s)


def step_mail(st, cp):
    title("3/5 設定 Exchange 郵件")
    st.update(mail_enabled=False, mail_mode="未啟用", smtp_host="", smtp_port=25, smtp_security="auto",
              smtp_user="", smtp_password="", from_addr="")
    me = st.get("me") or {}
    my_mail = me.get("email") or ask("請輸入您的公司 Email（用來收測試信）", g(cp, "setup", "installed_by"))
    if "@" not in my_mail:
        warn("沒有 Email，略過郵件設定。")
        return
    st["installed_by"] = my_mail
    domain = my_mail.split("@", 1)[1]

    cands = [(h, "地端 Exchange 伺服器（內部轉送，免密碼）") for h in st.get("exchange_servers", [])]
    mx = winutil.lookup_mx(domain)
    cands += [(h, "Exchange Online 直接傳送（免密碼）") for h in mx if h not in [c[0] for c in cands]]
    info(f"郵件網域 {domain}；MX：{', '.join(mx) or '查不到'}；地端 Exchange：{', '.join(st.get('exchange_servers') or []) or '無'}")

    junk_fallback = None
    for host, desc in cands:
        info(f"測試 {desc}：{host}:25 …")
        if not tcp_open(host, 25):
            warn("連不上 25 埠（可能被防火牆擋住），換下一個方式。")
            continue
        try:
            try_send(host, 25, "auto", "", "", my_mail, my_mail)
        except Exception as e:  # noqa
            warn(f"寄送被拒：{e}")
            continue
        r = confirm_received(my_mail)
        if r == 1:
            st.update(mail_enabled=True, mail_mode=desc, smtp_host=host, smtp_port=25, from_addr=my_mail)
            ok(f"郵件設定完成：{desc}")
            return
        if r == 2 and not junk_fallback:
            junk_fallback = (host, desc)
            warn("信會進垃圾郵件，再試其他方式。")

    info("免密碼的方式都不成功，改用帳號密碼登入 Exchange 寄信（需要您授權）。")
    info("建議使用一個專用信箱（例如 testform@…），也可以用您自己的帳號。")
    while ask_yes("要輸入寄信帳號密碼嗎？", True):
        acc = ask("寄信帳號（Email）", my_mail)
        pw = getpass.getpass("  > 密碼（輸入時不會顯示；會加密存放在這台電腦）：")
        host = ask("SMTP 伺服器", "smtp.office365.com")
        port = int(ask("連接埠", "587"))
        try:
            try_send(host, port, "starttls", acc, pw, acc, my_mail)
        except Exception as e:  # noqa
            warn(f"登入或寄送失敗：{e}")
            if "5.7.139" in str(e) or "SmtpClientAuthentication" in str(e) or "disabled" in str(e).lower():
                warn("此帳號的「已驗證的 SMTP」被停用，需請 IT 在 M365 系統管理中心為該信箱開啟 SMTP AUTH。")
            continue
        if confirm_received(my_mail) in (1, 2):
            st.update(mail_enabled=True, mail_mode="Exchange 帳號登入（SMTP AUTH）", smtp_host=host, smtp_port=port,
                      smtp_security="starttls", smtp_user=acc, smtp_password=winutil.protect(pw), from_addr=acc)
            ok("郵件設定完成")
            return

    if junk_fallback and ask_yes("要先使用「會進垃圾郵件」的方式嗎？（收件者把它標為『不是垃圾郵件』即可）", True):
        host, desc = junk_fallback
        st.update(mail_enabled=True, mail_mode=desc + "（可能進垃圾郵件）", smtp_host=host, smtp_port=25,
                  from_addr=my_mail)
        return
    warn("郵件功能先關閉，系統其他功能照常使用。之後重新執行 Start.bat 選 R 可再設定。")


# ---------------------------------------------------------------- 4. 防火牆 + 開機自動啟動
def python_exe(windowless=True):
    d = os.path.dirname(sys.executable)
    w = os.path.join(d, "pythonw.exe")
    return w if windowless and os.path.exists(w) else sys.executable


def step_service(st):
    title("4/5 防火牆與開機自動啟動")
    run(["netsh", "advfirewall", "firewall", "delete", "rule", f"name={FW_RULE}"])
    r = run(["netsh", "advfirewall", "firewall", "add", "rule", f"name={FW_RULE}", "dir=in", "action=allow",
             "protocol=TCP", f"localport={st['port']}", "profile=any"])
    (ok if r.returncode == 0 else warn)(f"防火牆開放 TCP {st['port']}" + ("" if r.returncode == 0 else " 失敗，請手動開放"))

    xml = f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo><Description>送測申請單系統（{xml_escape(ROOT)}）</Description></RegistrationInfo>
  <Triggers><BootTrigger><Enabled>true</Enabled><Delay>PT30S</Delay></BootTrigger></Triggers>
  <Principals><Principal id="Author"><UserId>S-1-5-18</UserId><RunLevel>HighestAvailable</RunLevel></Principal></Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <AllowHardTerminate>true</AllowHardTerminate>
    <StartWhenAvailable>true</StartWhenAvailable>
    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>
    <IdleSettings><StopOnIdleEnd>false</StopOnIdleEnd><RestartOnIdle>false</RestartOnIdle></IdleSettings>
    <AllowStartOnDemand>true</AllowStartOnDemand>
    <Enabled>true</Enabled>
    <Hidden>false</Hidden>
    <RunOnlyIfIdle>false</RunOnlyIfIdle>
    <WakeToRun>false</WakeToRun>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
    <Priority>7</Priority>
    <RestartOnFailure><Interval>PT1M</Interval><Count>999</Count></RestartOnFailure>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{xml_escape(python_exe())}</Command>
      <Arguments>"{xml_escape(os.path.join(APP_DIR, 'app.py'))}" --prod</Arguments>
      <WorkingDirectory>{xml_escape(APP_DIR)}</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
"""
    os.makedirs(DATA_DIR, exist_ok=True)
    xml_path = os.path.join(DATA_DIR, "task.xml")
    with open(xml_path, "w", encoding="utf-16") as f:
        f.write(xml)
    r = run(["schtasks", "/Create", "/TN", TASK, "/XML", xml_path, "/F"])
    if r.returncode == 0:
        ok("已註冊開機自動啟動（工作排程器：TestRequestForm，以 SYSTEM 身分執行）")
        return True
    warn("註冊工作排程失敗：" + r.stderr.decode("mbcs" if os.name == "nt" else "utf-8", "replace").strip())
    return False


def stop_task(quiet=False):
    if os.name != "nt":
        return
    run(["schtasks", "/End", "/TN", TASK])
    if not quiet:
        ok("已停止送測申請系統")


# ---------------------------------------------------------------- 5. 啟動
def health(port, timeout=40):
    end = time.time() + timeout
    while time.time() < end:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=3) as r:
                return json.load(r)
        except Exception:  # noqa
            time.sleep(1)
    return None


def step_start(st, task_ok):
    title("5/5 啟動系統")
    if task_ok:
        run(["schtasks", "/Run", "/TN", TASK])
    else:
        subprocess.Popen([python_exe(), os.path.join(APP_DIR, "app.py"), "--prod"], cwd=APP_DIR,
                         creationflags=NO_WINDOW)
    h = health(st["port"])
    if not h:
        warn("系統沒有正常啟動，以下是錯誤紀錄：")
        try:
            with open(os.path.join(DATA_DIR, "server.log"), encoding="utf-8", errors="replace") as f:
                print("".join(f.readlines()[-20:]))
        except OSError:
            info("（沒有紀錄檔）改用前景模式啟動以顯示錯誤：")
            subprocess.call([sys.executable, os.path.join(APP_DIR, "app.py"), "--prod"], cwd=APP_DIR)
        return False
    url = h.get("base_url") or st["base_url"]
    ok(f"系統已啟動，通訊錄 {h.get('employees')} 人")
    print("\n" + "#" * 64)
    print(f"#\n#   大家連線的網址：  {url}\n#")
    print("#   （網址也存在 URL.txt；這台電腦重開機後會自動啟動）")
    print("#" * 64 + "\n")
    try:
        os.startfile(url)  # type: ignore[attr-defined]
    except Exception:  # noqa
        pass
    return True


# ---------------------------------------------------------------- 主程式
def install():
    cp = read_cfg()
    if os.path.exists(CFG_PATH) and g(cp, "setup", "done") == "1":
        title("送測申請單系統")
        info("已經安裝過。")
        if ask("按 Enter 直接重新啟動並顯示網址；輸入 R 重新設定", "").lower() != "r":
            port = int(g(cp, "server", "port", "8080"))
            stop_task(quiet=True)
            time.sleep(1)
            task_ok = run(["schtasks", "/Query", "/TN", TASK]).returncode == 0
            step_start({"port": port, "base_url": g(cp, "server", "base_url")}, task_ok)
            return

    title("送測申請單系統 安裝精靈")
    info("過程中只有兩種情況會需要您輸入：確認是否收到測試信、或需要帳號密碼時。")
    st = {
        "installed_by": g(cp, "setup", "installed_by"),
        "apply": g(cp, "departments", "apply", "產品管理部,產品研發部"),
        "qa": g(cp, "departments", "qa", "產品驗證部"),
        "qa_match": g(cp, "departments", "qa_match", "") or g(cp, "departments", "qa", "產品驗證部"),
        "qa_extra_mails": g(cp, "departments", "qa_extra_mails"),
        "qa_members": g(cp, "departments", "qa_members", "raye.lee,rollin.liang,wei.tsai,cheng.jiang,allen"),
        "sp_folder": g(cp, "sharepoint", "folder_url"),
        "sp_upload": g(cp, "sharepoint", "upload_enabled", "false"),
        "sp_tenant": g(cp, "sharepoint", "tenant_id"),
        "sp_client": g(cp, "sharepoint", "client_id"),
        "sp_secret": g(cp, "sharepoint", "client_secret"),
        "models": g(cp, "form", "models", "U2Diesel,U2Smart,U2Pro,U2ProS,U2SmartONE,U2MobileONE,U2MobileS,X1,A1,SPH,X1-Lite"),
        "qa_signers": g(cp, "approval", "qa_signers", "raye.lee,rollin.liang,wei.tsai,cheng.jiang,allen"),
        "pm_sw": g(cp, "approval", "pm_sw", "shelly.huang,lumi.chou"),
        "pm_hw": g(cp, "approval", "pm_hw", "martin.chang,miranda.wang"),
        "pm_me": g(cp, "approval", "pm_me", "martin.chang,miranda.wang"),
        "pm_other": g(cp, "approval", "pm_other", "walon.ma,zach.lin"),
        "mgr_sw": g(cp, "approval", "mgr_sw", "tony.jiang,nick.hsiao"),
        "mgr_hw": g(cp, "approval", "mgr_hw", "tony.jiang,ron.tsai"),
        "mgr_me": g(cp, "approval", "mgr_me", "tony.jiang,cs.chen"),
        "mgr_other": g(cp, "approval", "mgr_other", "tony.jiang,raye.lee,walon.ma"),
    }
    step_network(st, cp)
    step_directory(st, cp)
    step_mail(st, cp)
    write_cfg(st)
    ok(f"設定已寫入 {CFG_PATH}")
    task_ok = step_service(st)
    step_start(st, task_ok)


def main():
    try:
        if "--stop" in sys.argv:
            stop_task()
        elif "--uninstall" in sys.argv:
            stop_task()
            run(["schtasks", "/Delete", "/TN", TASK, "/F"])
            run(["netsh", "advfirewall", "firewall", "delete", "rule", f"name={FW_RULE}"])
            ok("已移除開機自動啟動與防火牆規則（資料保留在 app\\data，可直接刪除整個資料夾）")
        else:
            install()
    except KeyboardInterrupt:
        print()
        warn("已取消")
    except Exception as e:  # noqa
        import traceback
        traceback.print_exc()
        warn(f"發生錯誤：{e}")


if __name__ == "__main__":
    main()
