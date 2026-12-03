# -*- coding: utf-8 -*-
"""
打包成一個 ZIP：解壓後雙擊 Start.bat 即可安裝（內含 Windows 版 Python，不需要網路）。

    python build_package.py            → dist/TestRequestForm.zip

會從 NuGet 下載 Python 3.12（Python 官方發布的 Windows 版），從 PyPI 下載套件。
"""
import os, shutil, subprocess, sys, urllib.request, zipfile

PY_VER = "3.12.10"
HERE = os.path.dirname(os.path.abspath(__file__))
BUILD = os.path.join(HERE, "build")
PKG = os.path.join(BUILD, "TestRequestForm")
CACHE = os.path.join(BUILD, "cache")
DIST = os.path.join(HERE, "dist")


def main():
    shutil.rmtree(PKG, ignore_errors=True)
    os.makedirs(CACHE, exist_ok=True)
    os.makedirs(DIST, exist_ok=True)
    nupkg = os.path.join(CACHE, f"python.{PY_VER}.nupkg")
    if not os.path.exists(nupkg):
        print("下載 Python", PY_VER)
        urllib.request.urlretrieve(f"https://api.nuget.org/v3-flatcontainer/python/{PY_VER}/python.{PY_VER}.nupkg", nupkg)
    with zipfile.ZipFile(nupkg) as z:
        for n in z.namelist():
            if n.startswith("tools/") and not n.endswith("/"):
                dst = os.path.join(PKG, "python", n[len("tools/"):])
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                with z.open(n) as src, open(dst, "wb") as out:
                    shutil.copyfileobj(src, out)
    site = os.path.join(PKG, "python", "Lib", "site-packages")
    print("安裝套件到", site)
    subprocess.check_call([sys.executable, "-m", "pip", "install", "-q", "--no-compile", "--only-binary=:all:",
                           "--platform", "win_amd64", "--python-version", PY_VER[:4], "--implementation", "cp",
                           "--target", site, "-r", os.path.join(HERE, "app", "requirements.txt")])
    ign = shutil.ignore_patterns("data", "config.ini", "__pycache__", "*.pyc", ".gitignore")
    shutil.copytree(os.path.join(HERE, "app"), os.path.join(PKG, "app"), ignore=ign)
    for f in ("Start.bat", "Stop.bat", "Uninstall.bat", "使用說明.txt"):
        shutil.copy2(os.path.join(HERE, f), PKG)
    out = os.path.join(DIST, "TestRequestForm.zip")
    if os.path.exists(out):
        os.remove(out)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for root, _, files in os.walk(PKG):
            for f in files:
                full = os.path.join(root, f)
                z.write(full, os.path.relpath(full, BUILD))
    print("完成：", out, f"{os.path.getsize(out) / 1e6:.1f} MB")


if __name__ == "__main__":
    main()
