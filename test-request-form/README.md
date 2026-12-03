# 送測申請單系統

讓 **產品管理部 / 產品研發部** 填寫送測申請，自動 EMAIL 通知 **產品驗證部**；
驗證部完成測試後填寫結果、上傳報告，系統再 EMAIL 通知申請人。全公司用瀏覽器連到同一台伺服器共用。

## 功能

| 功能 | 說明 |
|---|---|
| 新增申請 | 申請部門、送測人員（通訊錄下拉或輸入員工編號自動帶出姓名）、送測項目、版本、機種、說明。按「確定送出」→ 寄信給產品驗證部全體 |
| 申請單號 | `西元年月日 + 2 碼流水號`，例 `2026120301`；換日自動從 01 開始（同一天上限 99 張） |
| 修改 | 測試完成前可修改申請內容，可勾選「重新通知驗證部」；每次異動都有紀錄 |
| 查詢 | 依申請日期區間、單號、關鍵字、狀態、部門查詢 |
| 列印 | 單筆列印（A4 申請單格式），或日期區間列印清單 / 每單一頁 |
| 存成 Excel | 單筆或日期區間匯出 .xlsx（含單號連結） |
| 測試結果 | 驗證部填寫測試人員、測試結束日期、PASS/FAIL（FAIL 必填原因）、上傳報告 → 按「確認送出」寄信通知申請人（含結果與單號連結） |
| 單號連結 | `http://伺服器/#/view/單號`，EMAIL 內的連結點開即可看到該單內容 |

## 安裝（Windows 伺服器）

1. 安裝 [Python 3.10 以上](https://www.python.org/downloads/)（安裝時勾選 *Add Python to PATH*）
2. 把整個 `test-request-form` 資料夾複製到伺服器，例如 `D:\test-request-form`
3. 雙擊 `start.bat`
   - 第一次會自動建立 `config.ini`、虛擬環境並安裝套件
4. 修改 `config.ini`（見下方），關掉視窗後再雙擊 `start.bat` 重新啟動
5. 同事用瀏覽器開 `http://伺服器IP:8080`
6. Windows 防火牆需開放 TCP 8080 輸入連線

> Linux：執行 `./start.sh`。
> 若要開機自動啟動，可用「工作排程器」設定開機時執行 `start.bat`，或用 NSSM 註冊成 Windows 服務。
> 若伺服器已有 IIS / Apache / Nginx，可用反向代理把網址（例如 `http://server/testform`）轉到 `http://127.0.0.1:8080`。

## 設定 `config.ini`

| 區段 | 要改的地方 |
|---|---|
| `[server] base_url` | **改成同事連線用的網址**（寫進 EMAIL 的單號連結），例如 `http://192.168.1.100:8080` |
| `[departments]` | 可申請的部門、驗證部門名稱、額外通知信箱 |
| `[directory]` | 公司通訊錄 CSV 檔名 |
| `[smtp]` | `enabled = true` 才會真的寄信。M365 用 `smtp.office365.com:587 starttls`，寄件帳號需由 IT 開啟「已驗證的 SMTP (SMTP AUTH)」 |
| `[sharepoint]` | 報告資料夾連結（頁面會顯示）。`upload_enabled = true` 時自動把報告上傳到該資料夾，需 IT 在 Azure AD 建立應用程式並授予 Microsoft Graph `Files.ReadWrite.All`（應用程式權限），填入 tenant_id / client_id / client_secret |

## 公司通訊錄 `employees.csv`

```
員工編號,姓名,部門,Email
A0001,王小明,產品管理部,xxx@anser-coding.com
```

- 可用 Excel 編輯後「另存為 CSV」（UTF-8 或 Big5 都可以），存檔後系統自動讀取新內容，不用重啟
- **「部門」= 產品驗證部** 的所有人會收到新申請通知
- 通訊錄找不到的員工編號，可在畫面上自行填寫姓名與 Email

## 資料存放

- `data/test_requests.db`：所有申請單（SQLite，備份這個檔案即可）
- `data/uploads/`：上傳的測試報告
- 建議定期備份整個 `data` 資料夾

## 目前版本的限制（之後可再加）

- 沒有登入，任何能連上網址的人都可以新增 / 修改 / 填結果（以員工編號識別人員）
- 報告預設存在伺服器；要直接放進 SharePoint 需先完成上面的 Azure AD 設定
- 通訊錄用 CSV，之後可改成直接讀 M365 / AD 通訊錄
