# 送測申請單系統

產品管理部 / 產品研發部填寫送測申請 → EMAIL 通知產品驗證部 → 驗證部填結果、上傳報告 → EMAIL 通知申請人。
全公司用瀏覽器連到同一台伺服器共用。

## 部署（一鍵）

1. 下載 [`dist/TestRequestForm.zip`](dist/TestRequestForm.zip)，在伺服器上「全部解壓縮」
2. 用公司網域帳號登入，雙擊 `Start.bat`（會要求系統管理員權限）
3. 依畫面確認是否收到測試信，最後畫面顯示的網址就是大家連線用的網址（也存在 `URL.txt`）

安裝精靈自動完成：本機 IP / 連接埠偵測、AD 通訊錄讀取、Exchange 寄信方式偵測與測試、
防火牆、開機自動啟動（工作排程器 `TestRequestForm`，SYSTEM 身分）。ZIP 內含 Windows 版 Python 3.12，不需網路。

詳細說明見 `使用說明.txt`。

## 運作方式

| 項目 | 做法 |
|---|---|
| 通訊錄 | 以目前網域帳號（服務執行時為電腦帳號）讀 AD，每 6 小時同步到 `app/data/directory.json`；員工編號自動判斷用 `employeeID` / `employeeNumber` / 登入帳號。電腦未加入網域時改用 AD 帳密（DPAPI 加密）。都不行時退回 `employees.csv` |
| 寄信 | 依序嘗試：地端 Exchange（25 埠內部轉送）→ Exchange Online 直接傳送（MX 25 埠）→ 帳號密碼 SMTP AUTH（smtp.office365.com:587，密碼 DPAPI 加密） |
| 驗證部同仁 | AD「部門」含 `qa_match` 字串者 |
| 連線網址 | `auto_ip = true` 時每次啟動自動偵測 IP，更新 `config.ini` 與 `URL.txt` |
| 資料 | `app/data/`：SQLite 資料庫、上傳報告、`server.log`。備份這個資料夾即可 |

## 檔案

```
Start.bat / Stop.bat / Uninstall.bat   一鍵安裝啟動 / 停止 / 移除自動啟動
app/app.py          網站（Flask + waitress）
app/setup.py        安裝精靈
app/winutil.py      AD、DPAPI、MX、IP 等 Windows 工具
app/ad_query.ps1    讀 AD 通訊錄（唯讀）
app/static/index.html  前端頁面
build_package.py    產生 dist/TestRequestForm.zip
```

開發時：`cd app && pip install -r requirements.txt && python app.py`（使用 `employees.csv` 範例通訊錄）。
