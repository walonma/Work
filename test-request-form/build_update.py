# -*- coding: utf-8 -*-
"""產生 dist/Update.bat：單一檔案，內含新版程式（base64），雙擊即可更新已安裝的系統。

    python build_update.py
"""
import base64
import io
import os
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
FILES = ["app/app.py", "app/setup.py", "app/winutil.py", "app/ad_query.ps1", "app/static/index.html",
         "app/config.example.ini", "app/requirements.txt", "Start.bat", "Stop.bat", "Uninstall.bat", "使用說明.txt"]

HEADER = r'''@echo off
rem Test Request Form - updater. Double-click to update the installed system.
setlocal
fltmc >nul 2>&1 || (
  echo Requesting administrator rights...
  powershell -NoProfile -ExecutionPolicy Bypass -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
  exit /b
)
title Test Request Form - Update
set "ROOT="
if exist "%~dp0python\python.exe" if exist "%~dp0app\app.py" set "ROOT=%~dp0"
if not defined ROOT for /f "usebackq delims=" %%D in (`powershell -NoProfile -Command "[Console]::OutputEncoding=[Text.Encoding]::UTF8; $t=Get-ScheduledTask -TaskName TestRequestForm -ErrorAction SilentlyContinue; if ($t) { Split-Path -Parent $t.Actions[0].WorkingDirectory }"`) do set "ROOT=%%D\"
if not defined ROOT goto notfound
if not exist "%ROOT%python\python.exe" goto notfound
echo Install folder: %ROOT%
"%ROOT%python\python.exe" -c "import sys,base64,zipfile,io;b=open(sys.argv[1],'rb').read();m=b'::PAY'+b'LOAD::';zipfile.ZipFile(io.BytesIO(base64.b64decode(b[b.rindex(m)+len(m):]))).extractall(sys.argv[2])" "%~f0" "%ROOT%app\_update"
if errorlevel 1 goto failed
"%ROOT%python\python.exe" "%ROOT%app\_update\update.py" "%ROOT%." "%ROOT%app\_update"
echo.
pause
exit /b
:notfound
echo.
echo [!!] Cannot find the installed system.
echo      Please copy Update.bat into the install folder (the folder that has Start.bat) and run it again.
echo.
pause
exit /b 1
:failed
echo [!!] Failed to unpack the update.
pause
exit /b 1
'''


def main():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        z.write(os.path.join(HERE, "update.py"), "update.py")
        for f in FILES:
            z.write(os.path.join(HERE, f), "files/" + f)
    b64 = base64.encodebytes(buf.getvalue()).decode().replace("\n", "\r\n")
    os.makedirs(os.path.join(HERE, "dist"), exist_ok=True)
    out = os.path.join(HERE, "dist", "Update.bat")
    with open(out, "w", encoding="ascii", newline="") as f:
        f.write(HEADER.replace("\r\n", "\n").replace("\n", "\r\n"))
        f.write("::PAYLOAD::\r\n")
        f.write(b64)
    print("完成：", out, f"{os.path.getsize(out) / 1024:.0f} KB")


if __name__ == "__main__":
    main()
