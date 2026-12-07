# 居屋2025每日PDF監察器

此專案每天抓取房委會五個新居屋屋苑頁面上的PDF連結，下載新增／變更版本，抽取PDF文字並更新靜態Dashboard。

## 目前功能及重要界線

- 自動檢查：啟陽苑、匯熙苑、影輝苑、朗風苑、裕豐苑。
- 下載官方PDF並以SHA-256判斷檔案有否變更。
- 保存每次檢查的版本及檢查紀錄。
- Dashboard 顯示官方文件、更新時間、下載存檔及錯誤。
- 抽取PDF文字；目前不會假裝所有版面均可精確轉成單位狀態。要做可靠「剩餘單位格仔圖」，必須先對實際官方銷售情況PDF格式逐屋苑驗證解析規則，再把每個屋苑完整單位清單作基準。

## 安裝（雲端免費方案：GitHub Actions + GitHub Pages）

1. 登入 GitHub，建立一個新的 **Public** repository，例如 `hos2025-monitor`。
2. 將本專案全部檔案上載至 repository 根目錄（包括 `.github/workflows/daily.yml`）。
3. 進入 **Settings → Actions → General**，確認允許 GitHub Actions。
4. 進入 **Actions**，手動執行 `HOS2025 daily PDF monitor`（Run workflow）。第一次執行會下載資料並建立 `data/index.json`。
5. 進入 **Settings → Pages**：
   - Source 選 `Deploy from a branch`
   - Branch 選 `main`
   - Folder 選 `/ (root)`
   - Save
6. Dashboard 網址會是 `https://你的GitHub帳戶.github.io/hos2025-monitor/site/`。
7. 每日排程設定為 14:30 UTC，即香港時間 22:30。GitHub Actions 的排程不是準時保證，繁忙時可能延遲；亦可能受 GitHub 對非活躍公共儲存庫的排程政策影響。

## 本機測試

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate
# macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
python monitor.py
```

## 資料來源

- 房委會官方居屋2025選樓須知及各屋苑頁面：
  https://hos.housingauthority.gov.hk/mini-site/hos2025/tc/flat-selection.html
- 各屋苑頁面網址在 `config.json`，如官方網站改版可在該檔案更新。

## 注意

- PDF是房委會發布的參考資料，頁面明確指出檔案不是即時銷售狀態；每日最終狀況會在選樓日相關程序完結後更新。
- 本工具只讀取公開資料，不登入、不繞過限制、不進行任何交易操作。
- 若 `data/index.json` 的 `latest_run.errors` 非空，請檢查官方網站是否改版或暫時不可用。
- 這不是房委會官方工具；所有買樓決定應以房委會最新公布及現場確認為準。
