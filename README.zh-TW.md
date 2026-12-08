[English](README.md) | [繁體中文](README.zh-TW.md)

# Claude 程序管理（Claude Process Manager）

一個專為 macOS 設計、零外部相依的本機網頁管理工具：用來檢視 Claude Desktop App（Code 分頁）留在背景的 `claude` 程序與記憶體用量，安全結束已閒置的程序，並可在需要時於 Claude Desktop 重新開啟已關閉的 session。

## 介面預覽

> 以下截圖皆使用純合成示範資料渲染，不包含任何真實本機路徑或私人專案資訊。

### 淺色模式總覽（摘要、記憶體分布、CliGovernor 警示、終端機與已關閉清單）

![Claude Process Manager Light Mode Dashboard](docs/screenshots/dashboard-light.png)

### 深色模式與批次選取（快速勾選閒置超過 6 小時）

![Claude Process Manager Dark Mode Batch Selection](docs/screenshots/dashboard-dark-batch.png)

### 溫和結束二次確認視窗（僅送出 SIGTERM）

![Claude Process Manager Confirmation Dialog](docs/screenshots/confirm-dialog-dark.png)

## 痛點與功能介紹

長期使用 Claude Desktop 的 Code 分頁時，多個歷史 session 容易在背景持續保留對應的 `claude` 程序，累積可觀的 RSS 記憶體用量，甚至觸發 Claude Desktop 內部的 `[CliGovernor]` 程序數量上限（`at cap`）或記憶體壓力（`memory pressure`），導致新開或切換 session 變慢。直接從活動監視器手動找 PID 既看不到對應的對話標題，也容易誤殺正在執行的任務或終端機中的 `claude` 程序。

本工具提供以下三大功能介面：

1. **摘要與記憶體分布**
   - 即時統計所有 `claude` 程序數量、總 RSS 記憶體與「可安全釋放記憶體」。
   - 互動式記憶體分布橫條：以比例呈現各程序用量（閒置／執行中／終端機），支援滑鼠懸停與鍵盤方向鍵瀏覽，點擊即可定位到對應列。
   - 自動偵測 `~/Library/Logs/Claude/main.log` 中的 `[CliGovernor]` 警示（`at cap` 與 `memory pressure`），在頁面頂端提示。
2. **Desktop session 程序管理**
   - 顯示對話標題、工作資料夾、模型與 effort、記憶體用量、存活時間、最後活動時間與狀態標籤。
   - 清楚區分「閒置（可結束）」與「執行中／不可結束」兩組清單。
   - 支援單筆結束，或透過快速勾選（閒置超過 1 小時／6 小時／24 小時／全部閒置）進行批次結束；每次操作皆會彈出確認視窗並列出預計釋放的記憶體，不會影響既有對話紀錄。
3. **終端機程序（唯讀）與已關閉 session 快速開啟**
   - **終端機啟動的 `claude`（唯讀）**：獨立顯示工作資料夾、淨化後的命令列旗標與父程序鏈，**絕不提供結束按鈕**，避免誤殺終端機工作。
   - **已關閉的 session（無程序）**：依最近 7／14／30／90 天篩選與關鍵字搜尋，一鍵透過 `claude://claude.ai/epitaxy/<sessionId>` 在 Claude Desktop 重新開啟，並附 Remote Control 恢復指引。

## 安全設計原則

本工具直接面對本機程序與開發環境，因此在架構層級內建多道防線：

- **純本機綁定與跨站防護**：
  - 僅監聽 `127.0.0.1`（絕不對外網卡開放）。
  - 強制驗證 `Host` 標頭必須符合 `127.0.0.1:<port>` 或 `localhost:<port>`（防範 DNS Rebinding），存在 `Origin` 標頭時亦須為同源白名單。
  - 所有 `POST` 請求必須攜帶 `Content-Type: application/json` 與自訂標頭 `X-Requested-With: claude-proc-manager`，並限制請求 body 上限為 64 KB。
  - 嚴格 HTTP 安全標頭（`Content-Security-Policy` 禁 inline script／style、`X-Frame-Options: DENY`、`X-Content-Type-Options: nosniff`、`Referrer-Policy: no-referrer`）；前端全面使用 `textContent` 與 `createElement`，零 `innerHTML`。
- **靜態檔案防穿越**：
  - 僅提供 `static/` 目錄內白名單副檔名（`.html`、`.js`、`.css`、`.svg`、`.png`、`.ico`、`.json`），拒絕 `..`、空字元、隱藏檔與符號連結逃逸。
- **零秘密外洩**：
  - 讀取程序環境變數（`ps eww`）時，只以正規表示式抽出符合格式的 `CLAUDE_CODE_HOST_SESSION_ID`，原始環境字串在函式內立即丟棄，絕不記錄、不寫檔、不回傳（不會外洩 OAuth token 或 API key）。
  - 終端機程序參數僅保留執行檔名稱與 `--flag` 旗標名稱，所有旗標值一律剝除。
  - 讀取 `[CliGovernor]` 日誌時亦套用防禦性正則遮蔽。
- **唯讀資料來源**：
  - 透過 `Path.home()` 動態定位當前使用者的 `~/Library/Application Support/Claude/claude-code-sessions/` 與 `~/Library/Logs/Claude/main.log`，全程唯讀且只輸出白名單欄位。
- **雙重驗證＋溫和結束**：
  - 結束程序前由伺服器端即時逐筆重新驗證：PID 合法且非自身、程序存在、執行檔名為 `claude`、路徑正規化後位於 `~/Library/Application Support/Claude/claude-code/` 之下、環境中的 session ID 與請求完全一致（防 PID 重用）、即時狀態確實為 `idle`。
  - **僅送出 `SIGTERM`（永不送出 `SIGKILL`）**，最多等待 5 秒確認是否退出，並將操作紀錄（不含敏感資訊）寫入 `logs/actions.log`。

## 狀態判定規則

| 狀態 | 說明 | 可否結束 |
| --- | --- | --- |
| `active`（可能執行中） | CPU ≥ 5%、最後活動時間在 3 分鐘內，或查無最後活動時間但程序剛啟動未滿 3 分鐘 | 否 |
| `busy_children`（有背景工作） | 子程序包含 `zsh`、`bash`、`sh`、`python`、`python3`、`Python`（一般非 Python 的 MCP server 等子程序不阻擋） | 否 |
| `unknown`（無法辨識） | 無法從程序環境取得唯一合法的 session ID | 否 |
| `idle`（閒置） | 排除以上條件者 | 是 |

## 系統架構與目錄結構

- **後端（`app.py`）**：完全基於 Python 3.9+ 標準函式庫（`http.server.ThreadingHTTPServer`、`subprocess`、`pathlib`、`argparse` 等），零第三方套件。透過 `/bin/ps`、`/usr/sbin/lsof` 取得程序表與工作目錄，搭配 5 秒短期快照快取與 mtime 中繼資料快取降低系統負擔；所有系統呼叫以函式注入設計，方便單元測試全 mock 驗證。
- **前端（`static/`）**：原生 HTML5、CSS3 與 Vanilla JavaScript，無須建置工具。採用淺色／深色自適應介面，支援 `prefers-reduced-motion`、`prefers-reduced-transparency`、`prefers-contrast`，並以鍵控差異更新（reconciliation）避免每 15 秒刷新時跳動捲軸或遺失焦點。

```text
claude-process-manager/
├── app.py              # HTTP 伺服器、程序偵測、安全複驗與 API 路由
├── start.command       # macOS 一鍵啟動腳本（背景啟動並開啟瀏覽器）
├── stop.command        # macOS 一鍵停止腳本（僅停止本專案監聽程序）
├── static/
│   ├── index.html      # 單頁應用結構與確認對話框
│   ├── app.js          # 狀態輪詢、DOM 差異更新、批次操作與無障礙互動
│   └── style.css       # 淺色／深色主題與動效樣式
├── tests/
│   └── test_app.py     # 全 mock 單元測試（解析、判定、安全檢查、埠號設定）
├── docs/
│   └── screenshots/    # 去敏合成資料介面截圖
├── LICENSE             # MIT License
├── .gitignore
├── README.md           # 英文說明文件
└── README.zh-TW.md     # 繁體中文說明文件
```

## 系統需求

- **作業系統**：macOS（使用 `/bin/ps`、`/usr/sbin/lsof`、`/usr/bin/open` 與 Claude Desktop macOS 路徑）
- **Python**：Python 3.9 以上（相容 macOS 系統內建 `/usr/bin/python3`，無需安裝額外套件）
- **應用程式**：Claude Desktop App

## 快速啟動／停止

### 方式一：使用 `.command` 腳本（推薦）

在 Finder 雙擊或在終端機執行：

```zsh
# 啟動背景伺服器並自動在瀏覽器開啟（預設 http://127.0.0.1:5098/）
./start.command

# 停止由本專案啟動的背景伺服器
./stop.command
```

> 安全提醒：若目標埠已被其他目錄的程序占用，`start.command` 與 `stop.command` 皆會拒絕操作並報錯，不會誤關其他服務。若首次從終端機執行缺少執行權限，可先執行 `chmod +x start.command stop.command`。

### 方式二：直接以 Python 前景執行

```zsh
python3 app.py
# 啟動後開啟瀏覽器前往 http://127.0.0.1:5098/
```

## 環境變數與參數設定

預設監聽位址固定為 `127.0.0.1`，預設埠號為 `5098`。可透過 `PORT` 環境變數或 `--port`（`-p`）命令列參數調整（優先權：`--port` > `PORT` > `5098`），伺服器的 `Host` 與 `Origin` 白名單會自動同步更新。

```zsh
# 透過環境變數指定埠號啟動與停止
PORT=5120 ./start.command
PORT=5120 ./stop.command

# 或直接以 CLI 參數啟動
python3 app.py --port 5120
```

## 已知限制

- **Remote Control 需手動恢復**：結束背景程序後，該 session 的 Remote Control 會變為 off，Claude Desktop 不會自動重啟程序。恢復方式為：① 在 App 開啟該 session ② 送出任一訊息使背景程序重啟 ③ 於工具列重新開啟 Remote Control。
- **App 同時程序上限**：若 Claude Desktop 已觸發 `[CliGovernor] at cap`，重新打開舊 session 時 App 不會預熱背景程序；此時頁面頂端會顯示警示。
- **Python MCP Server 保守保護**：凡以 `python`／`python3` 執行的子程序皆會被歸類為 `busy_children` 而拒絕結束，此為避免誤中斷背景腳本的保守設計。
- **無輸出長任務**：`lastActivityAt` 取自 Claude Desktop 的 session 中繼資料，長時間無活動更新的任務若無 shell／Python 子程序且 CPU 低於 5%，可能會被判為閒置。

## 測試方式

所有單元測試皆以 mock 取代 `ps`、`lsof`、`os.kill` 與 `open`，絕不會對真實系統程序送出任何訊號或開啟任何外部視窗：

```zsh
# Python 語法檢查
PYTHONDONTWRITEBYTECODE=1 python3 -m py_compile app.py tests/test_app.py

# 執行完整單元測試
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -v

# （選用）若本機有安裝 Node.js，可檢查前端 JS 語法
node --check static/app.js
```

## 授權條款

本專案採用 [MIT License](LICENSE) 授權。
