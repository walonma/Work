# -*- coding: utf-8 -*-
"""由 Update.bat 解出後執行：備份舊檔 → 換新檔 → 補設定 → 重新啟動 → 顯示網址。
    python update.py <安裝資料夾> <新檔來源資料夾>
"""
import configparser
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.request
from datetime import datetime

ROOT = os.path.abspath(sys.argv[1])
SRC = os.path.abspath(sys.argv[2])
APP = os.path.join(ROOT, "app")
CFG = os.path.join(APP, "config.ini")
TASK = "TestRequestForm"
NO_WINDOW = 0x08000000 if os.name == "nt" else 0
NEW_SECTIONS = """[form]
; 機種下拉選單（逗號分隔，使用者也可以自行輸入其他機種）
models = U2Diesel,U2Smart,U2Pro,U2ProS,U2SmartONE,U2MobileONE,U2MobileS,X1,A1,SPH,X1-Lite

[approval]
; 簽核流程：申請人員 → 測試部門主管/人員 → PM → 申請部門主管/人員
; 每一關由清單中「任一人」簽核即可；填 AD 帳號或 Email 前綴，逗號分隔
; 依「影響屬性」決定 PM 與申請部門主管（勾多個屬性時取聯集）
qa_signers = raye.lee,rollin.liang,wei.tsai,cheng.jiang,allen
pm_sw = shelly.huang,lumi.chou
pm_hw = martin.chang,miranda.wang
pm_me = martin.chang,miranda.wang
pm_other = walon.ma,zach.lin
mgr_sw = tony.jiang,nick.hsiao
mgr_hw = tony.jiang,ron.tsai
mgr_me = tony.jiang,cs.chen
mgr_other = tony.jiang,raye.lee,walon.ma

"""
QA_MEMBERS_FIX = {"raye.chen": "raye.lee"}   # 更正先前設錯的帳號
QA_MEMBERS_ADD = ["raye.lee", "rollin.liang", "wei.tsai", "cheng.jiang", "allen"]


def run(cmd):
    try:
        return subprocess.run(cmd, capture_output=True, creationflags=NO_WINDOW).returncode
    except OSError:
        return -1


def ok(t):
    print("  [OK] " + t)


def warn(t):
    print("  [!!] " + t)


def main():
    print("=" * 64 + "\n  送測申請單系統 更新\n" + "=" * 64)
    print("  安裝資料夾：" + ROOT)
    if not os.path.exists(os.path.join(APP, "app.py")):
        warn("這不是送測申請單系統的安裝資料夾，停止更新。")
        return 1

    # 1. 停止
    run(["schtasks", "/End", "/TN", TASK])
    time.sleep(2)
    ok("已停止系統")

    # 2. 備份並更新檔案
    files_root = os.path.join(SRC, "files")
    backup = os.path.join(APP, "data", "backup", datetime.now().strftime("%Y%m%d_%H%M%S"))
    n = 0
    for base, _, files in os.walk(files_root):
        for f in files:
            src = os.path.join(base, f)
            rel = os.path.relpath(src, files_root)
            dst = os.path.join(ROOT, rel)
            if os.path.exists(dst):
                os.makedirs(os.path.dirname(os.path.join(backup, rel)), exist_ok=True)
                shutil.copy2(dst, os.path.join(backup, rel))
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copy2(src, dst)
            n += 1
    ok(f"已更新 {n} 個檔案（舊檔備份在 {backup}）")

    # 3. 設定：補上驗證部指定收件同仁
    if os.path.exists(CFG):
        with open(CFG, encoding="utf-8") as fh:
            txt = fh.read()
        m = re.search(r"(?m)^qa_members\s*=(.*)$", txt)
        if m:
            cur = [x.strip() for x in m.group(1).split(",") if x.strip()]
            cur = [QA_MEMBERS_FIX.get(x.lower(), x) for x in cur]
            merged = cur + [x for x in QA_MEMBERS_ADD if x.lower() not in [c.lower() for c in cur]]
            txt = txt[:m.start()] + "qa_members = " + ",".join(merged) + txt[m.end():]
        else:
            line = ("; 一定要收新申請通知的同仁（AD 帳號或 Email 前綴，逗號分隔）\n"
                    "qa_members = " + ",".join(QA_MEMBERS_ADD) + "\n")
            mm = re.search(r"(?m)^qa_match\s*=.*\n", txt) or re.search(r"(?m)^\[departments\]\s*\n", txt)
            if mm:
                txt = txt[:mm.end()] + line + txt[mm.end():]
            else:
                txt += "\n[departments]\n" + line
        # 新增的設定區段：機種清單、簽核流程
        # 影響屬性「其他」的申請部門主管：舊版只有 tony.jiang
        txt, nfix = re.subn(r"(?m)^mgr_other\s*=\s*tony\.jiang\s*$", "mgr_other = tony.jiang,raye.lee,walon.ma", txt)
        if nfix:
            ok("設定已更新：影響屬性「其他」的申請部門主管 = tony.jiang, raye.lee, walon.ma")
        if "[approval]" not in txt:
            pos = txt.find("[sharepoint]")
            txt = (txt[:pos] + NEW_SECTIONS + txt[pos:]) if pos >= 0 else (txt.rstrip() + "\n\n" + NEW_SECTIONS)
            ok("設定已加入：機種清單、簽核流程（簽核人可在 app\\config.ini 的 [approval] 修改）")
        with open(CFG, "w", encoding="utf-8") as fh:
            fh.write(txt)
        ok("設定已更新：驗證部指定收件同仁 " + ", ".join(QA_MEMBERS_ADD))
        cp = configparser.ConfigParser(interpolation=None)
        cp.read(CFG, encoding="utf-8")
        port = int(cp.get("server", "port", fallback="8080"))
    else:
        warn("找不到 config.ini（還沒安裝過？），請先執行 Start.bat")
        port = 8080

    # 4. 檢查指定同仁在 AD 通訊錄中是否找得到
    dj = os.path.join(APP, "data", "directory.json")
    if os.path.exists(dj):
        with open(dj, encoding="utf-8-sig") as fh:
            users = json.load(fh).get("users", [])
        for acc in QA_MEMBERS_ADD:
            u = next((u for u in users if acc in ((u.get("account") or "").lower(),
                                                  (u.get("email") or "").split("@")[0].lower())), None)
            if u:
                ok(f"{acc:<14} → {u['name']}  {u.get('email') or '（AD 沒有 Email）'}")
            else:
                warn(f"{acc:<14} → AD 通訊錄找不到此帳號，將直接寄到 {acc}@公司網域")

    # 5. 重新啟動
    if run(["schtasks", "/Run", "/TN", TASK]) != 0:
        py = os.path.join(ROOT, "python", "pythonw.exe")
        subprocess.Popen([py if os.path.exists(py) else sys.executable, os.path.join(APP, "app.py"), "--prod"],
                         cwd=APP, creationflags=NO_WINDOW)
    h = None
    for _ in range(40):
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=3) as r:
                h = json.load(r)
                break
        except Exception:  # noqa
            time.sleep(1)
    if not h:
        warn("系統沒有正常啟動，請把 app\\data\\server.log 最後幾行傳給 Claude。")
        return 1
    print("\n" + "#" * 64)
    print(f"#\n#   更新完成，連線網址：  {h.get('base_url')}\n#")
    print("#" * 64 + "\n")
    return 0


if __name__ == "__main__":
    try:
        code = main()
    except Exception as e:  # noqa
        import traceback
        traceback.print_exc()
        warn(f"更新失敗：{e}")
        code = 1
    finally:
        shutil.rmtree(SRC, ignore_errors=True)
    sys.exit(code)
