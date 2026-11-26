# 對話匯出：機構設計工作紀錄（手機支架、機器小鴨）

> **給接手的 Claude：** 這份文件是從另一個 Claude 帳號的對話匯出的完整工作紀錄。請先讀完，把它當作這段對話的前情提要，再接著回答使用者。使用者用繁體中文溝通，習慣「有問題先問、同意後再動手做 3D」。所有工作都在 GitHub repo `walonma/work` 的 `mech` 分支，資料夾 `mech/` 底下。

---

## 0. 工作環境與工具

- **Repo：** `walonma/work`，分支 `mech`（使用者指定：以後機構繪圖都在這個分支）。預設分支是 `claude/production-line-wind-simulator-7hm4ya`，`mech` 是從它開出來的。
- **CAD 工具：** text-to-cad 外掛（`earthtojake/text-to-cad`），底層是 cadgen 0.7.26 和 build123d（OpenCascade）。
  - 安裝：`claude plugin marketplace add earthtojake/text-to-cad#latest`，再 `claude plugin install text-to-cad@earthtojake`
  - 執行：`uvx --no-config --managed-python --python 3.13 --from cadgen==0.7.26 python <model>.py`
  - 模型是 Python 腳本，用 `@step`、`@stl`、`@threemf`、`@glb` 裝飾器宣告輸出；`kinematics=` 宣告關節，在 CAD Viewer 裡可以拖拉。
  - 運動定義的經驗：一個關節的子群組（child）如果包在另一個有關節的群組裡，它的 `parent` 必須設成那個上層群組的標籤，不能設成同層的零件，否則關節不會串接。
- **雲端環境的小問題：** cadgen 截圖需要 Chromium headless shell 1248 版，但環境內建的是 1194 版。解法是在 scratchpad 建一個 `chromium_headless_shell-1248` 資料夾，用符號連結指到 1194 版的執行檔，再設定 `PLAYWRIGHT_BROWSERS_PATH`。cdn.jsdelivr.net 在沙盒裡被擋，所以本機測試 HTML 頁面時，three.js 改從 npm registry 下載 tarball，再用本機 http server 提供。
- **互動 3D 審圖頁：** 每個專案都有一個單一檔案的 HTML（three.js 0.160.0，從 jsdelivr 載入），網格以 base64 內嵌。有逐件／分類切換顯示、關節滑桿、預設姿勢、點選零件看資料等功能。之前發佈在原帳號的 claude.ai Artifact，**另一個帳號打不開那些連結**；但 HTML 檔都在 repo 裡，可以直接用瀏覽器開。

---

## 1. 時間序：使用者需求與結果

### 1-1 安裝 text-to-cad
- 使用者：「Install text-to-cad https://github.com/earthtojake/text-to-cad」
- 結果：照 README 的 Claude Code 指令安裝完成，cadgen runtime 也確認可以執行。有提醒使用者：它預設會傳送使用統計，可以用 `uvx cadgen telemetry off` 關掉；雲端容器重開後外掛要重裝。

### 1-2 建 mech 分支
- 使用者：「在walonma/work下面建一個名叫mech的分支，未來是機構繪圖都在這個分支作業」
- 結果：已建立並推上 `mech`。

### 1-3 手機支架 v1（`mech/phone_stand/`，已被折疊版取代，保留在 repo 當紀錄）
- 使用者需求原文：「做一個手機支架，可以容納目前市面主流手機尺寸大小，可調整手機角度及高低，左邊可以讓我夾桌上型夾型電扇（直徑25cm，厚8cm)，右邊可以讓我捲筆電電源線並固定線頭位置，讓線頭不會亂跑，讓線材有地方收藏，桌面不亂。有問題可以先問我，再我同意後再開始製做3D及拆件」
- 問答確認的事項：
  - **電扇：** 支架做夾板讓電扇夾，夾口最大 3 cm。
  - **製作方式：** 金屬鈑金 SPCC 加 3D 列印件，印表機是 Bambu A1。
  - **底座：** 放桌面的加重底座。
  - **電源：** USB-C 充電頭加線，線長 90 cm；手機只考慮一般直板機。
- 設計：
  - 底座 300 × 160 mm，SPCC 2.0，下方鎖 6 mm 鋼板配重。
  - 方管伸縮立柱，升降 80 mm，旋鈕鎖緊。
  - 仰角 0–70°，旋鈕鎖緊；可轉 ±90° 橫放；彈簧夾爪適用寬 60–95 mm 的手機。
  - 左側 18 mm 厚的電扇夾板，右側列印的捲線器，含 USB-C 停靠口和充電頭槽。
  - 總重 3.5 kg。干涉檢查 48 個姿勢全部通過，也做了重心與翻倒力檢查。

### 1-4 改成折疊式產品版（`mech/phone_stand_fold/`，這是目前的版本）
- 使用者：「這個設計不夠精簡，如果是賣給客人，需要可以放在盒子裡， 直接取出就能使用，不需要他自己再組裝」
- 決定：
  - **生產量：** 小量（少於 500 台），用鈑金加 3D 列印。
  - **結構：** 折疊式，扳起來就能用。
  - **不加配重：** 使用者說「風扇夾住後，風扇可直接靠在桌上，當做支撐」。
- 使用者給了參考風扇 **DIKE DUF201 雙用夾式風扇**：175 × 78 × 133 mm、226 g、彈簧夾最大開口 46 mm、風扇頭可 360° 調整。
- 使用者選了「A 直立板，從上往下夾」，並同意把底座縮小。
- **最終規格：**
  - 底座 230 × 140 mm，SPCC 1.6，一片料折出托盤和肩部轉軸耳，下方貼矽膠防滑條。
  - 左邊折成「往下 → 沿桌面往外 20 mm 的 U 形槽 → 往上的直立板（高 40 mm，上緣反折壓邊）」。風扇夾子從上往下套：外側夾顎頂到桌面，內側夾顎落進 U 形槽。
  - 手機臂是兩段 U 形鈑金：下臂外寬 43.6、高 16；上臂外寬 32.4、高 9，收折時收進下臂槽內。
  - 3 個工廠預設扭力的摩擦轉軸（M5 對鎖螺絲加碟形彈簧），不用旋鈕。建議扭力：肩部和肘部 0.8 N·m，頭部 0.35 N·m。
  - 肩部最大 70°，避免沒接風扇時手機伸太前面往前倒（重心距前緣還有 14 mm）。
  - 手機中心高度約 75–277 mm；托架可轉 ±90°；彈簧夾爪寬 60–95 mm。
  - 收折尺寸 253 × 140 × 86 mm，盒子內尺寸約 263 × 150 × 96；重約 1.0 kg。
  - 零件：鈑金 3 件（底座、下臂、上臂）；列印 5 件（頭座、托架本體、左右夾爪、捲線器）。
  - 干涉檢查：59 個姿勢中 55 個通過，沒過的 4 個是手機臂壓到最低、碰到底座（自然擋點），不是零件互卡。
- 輸出：
  - 拆件 STEP：`STEP/sheet/`、`STEP/printed/`。
  - 組立檔：使用中、收折、爆炸圖。
  - A1 列印檔：單件 3MF／STL，加上一盤印完的 `3MF/A1_plate_all_parts.3mf`（5 個獨立物件，每件間隔 ≥ 5 mm）。
  - 互動審圖頁：`viewer/phone_stand_viewer.html`。
- 使用者說「尺寸OK」。
- 假設和待確認：
  - 充電頭以 65 W GaN 估（約 50 × 50 × 30 mm）。
  - USB-C 停靠口靠摩擦卡住，需要實際試插。
  - DUF201 夾顎長、厚是從照片估的（約 60、12 mm），使用者回覆尺寸 OK。
  - 鈑金展開圖（DXF）和工程圖還沒做。

### 1-5 機器小鴨
- 使用者看到黃仁勳在柏林 GTC（2026/10/21）和小機器鴨互動的影片：那是 **Pollen Robotics／Hugging Face 的 Microduck**（約 25 cm、800 g、15 顆伺服、RK3566、售價 399 美元）。
- 先給了零組件估算：除 PCBA 外約 250 件、60–70 個料號；伺服是成本大頭。
- 使用者：「25cm 跟 Microduck 一樣，先做 3D 概念模型，沿用RK3566」→ 做了 `mech/robot_duck/`。這是 Claude 依文字描述想像的鴨子：蛋形身體、球形頭、15 關節、7 個姿勢干涉檢查都通過。**使用者認為跟 Microduck 差太多。**
- 使用者：「重做一個跟microduck一模一樣的」→ 找到 Pollen 官方公開的模擬模型：GitHub `pollen-robotics/microduck_rl` 裡的 `src/mjlab_microduck/robot/microduck/`（`robot_allcollisions.xml`、`scene.xml`、`assets/*.stl` 共 38 個網格）。用 `raw.githubusercontent.com` 下載得到。做了 `mech/microduck_ref/`：
  - 解析 MJCF：15 個連桿、14 個模擬關節（嘴巴在模擬中固定，實機的第 15 顆伺服就是嘴巴）、70 個可見零件。
  - 零件組成：15 顆 XL330-M288 伺服，軸承 22×16×4 有 11 顆、踝用的另一種 3 顆。電子在模擬檔裡是 Pi Zero 2W 外形加擴充板，電池是 NP-F970 外形；量產版改用 RK3566，模擬檔還沒更新。
  - 互動審圖頁 `viewer/microduck_viewer.html`：原廠的初始、站立、坐下、收折四個姿勢，加上 14 個關節滑桿。
- 使用者：「輸出拆件 stp檔」
  - 結果：38 個零件以 **STEP AP242 網格（tessellated）** 格式輸出，保留原廠完整精度，另有站立和收折兩個組立檔，加上 `BOM_microduck.csv`。
  - 組立檔讀回驗證：70 件全到，位置誤差 0.0000 mm。站姿外形 123 × 142 × 272 mm。
  - 為什麼不做成實體 STEP：網格縫成實體雖然合法，但每個三角面都變成一個面，全部零件會超過 1 GB。
  - 匯入 CAD 後是網格本體，可以量測、做組裝參考，但沒有特徵可以修改。
  - STP 和壓縮檔沒進 git（太大），用 `tools/export_step.py` 可以重新產生；打包檔已直接傳給使用者。
- **授權（重要）：** Microduck 的硬體設計檔採 **CC BY-NC-SA**，只能非商業使用，必須標示來源，改作要用相同授權分享。軟體是 Apache 2.0。如果要做成產品販售，外型和結構必須自己重新設計。使用者還沒回答是研究用還是產品化。

---

## 2. 檔案地圖（`mech/` 底下）

| 路徑 | 內容 |
| --- | --- |
| `phone_stand/` | 手機支架 v1（已被取代） |
| `phone_stand_fold/README.md` | 折疊版完整規格、BOM、工廠組裝順序、檢查結果 |
| `phone_stand_fold/src/lib/dims.py` | 所有尺寸參數，以及轉軸連桿公式 `chain()` |
| `phone_stand_fold/src/lib/parts.py`、`assembly_tree.py` | 零件和組立 |
| `phone_stand_fold/src/sheet/`、`src/printed/` | 每個零件一個模型腳本 |
| `phone_stand_fold/src/print_plate/` | A1 整盤排版和 3MF 合併工具 |
| `phone_stand_fold/checks/` | `interference.py`、`specs.py`、`plate.py` |
| `phone_stand_fold/STEP`、`STL`、`3MF`、`GLB`、`viewer/` | 輸出檔和審圖頁 |
| `robot_duck/` | 自行想像的小鴨概念（已被否決），15 關節、互動頁 |
| `microduck_ref/README.md` | 原廠模型來源、授權、機構整理 |
| `microduck_ref/tools/` | `mjcf_scan.py`、`export_viewer.py`、`build_viewer.py`、`export_step.py`、`verify_step.py` |
| `microduck_ref/BOM_microduck.csv` | 38 個料號、70 件，中文名稱 |
| `microduck_ref/viewer/microduck_viewer.html` | 原廠模型互動審圖頁 |

重建指令都寫在各資料夾的 README 裡。

---

## 3. 待辦事項（使用者還沒決定）

**Microduck**
- 用途是研究自製，還是產品化？這會決定能不能直接用原廠檔。
- 可以把指定零件重建成可編輯的實體 CAD，例如改成 RK3566 主板座、改電池座。
- 如果產品化：參考原廠的關節配置，重新設計外觀和結構。

**折疊手機支架**
- 鈑金展開圖 DXF 和工程圖 PDF（外發報價用）。
- USB-C 停靠口和充電頭槽需要實際試印、試插。

**機器小鴨原本提過的後續**
- 伺服選型和扭力驗算、結構細化（軸承、螺絲、防撞）。
- 輸出 URDF/MJCF 進模擬器訓練走路，外觀件設計。

---

## 4. 使用者的偏好

- **語言：** 繁體中文；技術名詞可以中英並列。
- **流程：** 先提問釐清，等使用者確認後才開始做 3D 和拆件；選項用簡單的選擇題呈現。
- **交付：** 喜歡可以直接用的檔案，例如拆件 STP、A1 可列印的 3MF、可以勾選料件的 HTML 3D 審圖頁。
- **目標：** 重視產品化，例如出廠組好、裝盒、免組裝、精簡零件。
- **參考物：** 給參考物時，要以實物為準，不要憑想像。小鴨的教訓：概念版和實物差太多，使用者不接受。
