---
name: davinci-export-qc
description: DaVinci Resolve 匯出成品最終總體檢（.mp4/.mkv 或 YouTube 連結）。當使用者提供已匯出的旅行 Vlog 成片或連結，要求檢查全片轉場（硬切 vs 溶解疊影）、片頭／片中異常黑洞與片尾黑幕秒數、HDR 封裝規格（10-bit / BT.2020 / ST 2084 PQ）、音訊響度（LUFS / dBTP）與前後鏡頭亮度連貫性時自動觸發。
---
# DaVinci Export Final QC（匯出成品最終總體檢）

本技能專責**成片匯出後、上傳 YouTube 前（或已上傳連結）**的最終總體檢，以 **確定性 `ffprobe`/`ffmpeg` 單次掃描腳本 ＋ AI 視覺判讀切點影格條** 協作，產出結構化轉場與成片檢核清單。（若需進入 DaVinci Color 頁面單顆調參，請交由 `davinci-hdr-film-qc`。）

---

## 一、核心原則

1. **原片唯讀不改**：僅對匯出檔執行 `ffprobe` / `ffmpeg` 讀取與抽圖至暫存工作夾，不修改或覆蓋原始成品。
2. **單次解碼省時間**：使用 `scripts/inspect_export.py` 單次解碼同時完成 `blackdetect`、`ebur128` 響度與 `scene` 切點偵測，再針對切點前後 `±1.5s` 抽取 **8 格橫向 Strip PNG**。
3. **分批看圖防爆 Token**：每次讀取 **10 ~ 15 張**切點 Strip PNG（大量切點派 `flash` subagent 分批處理），判定每個切點為「硬切（Cut）」或「溶解疊化（Cross Dissolve）」。

---

## 二、執行流程

### Step 1：執行封裝驗身與單次掃描
```bash
python scripts/inspect_export.py "<成片.mp4或.mkv>" --out "<工作暫存夾>"
```
腳本會產出 `export_qc_report.json` 與 `strips/cut_*.png`，包含：
- **封裝與 HDR 規格**：解析度、FPS、色深（`10-bit` vs `8-bit`）、`color_space`、`color_transfer`（`smpte2084` PQ vs `bt709`）、`color_primaries`、音訊取樣率。
- **黑幕偵測（`blackdetect`）**：所有純黑片段的起訖時間與秒數。
- **音訊響度（`ebur128`）**：全片 Integrated LUFS 與 True Peak（`dBTP`）。
- **切點與影格條（`strips/`）**：每個切換點前後 `±1.5s` 的 8 格橫向 Strip PNG（另支援 `--timestamps 00:04,01:32,03:39` 指定抽檢特定時間碼，及 `--tonemap` 將 PQ 轉為 SDR 預覽）。

### Step 2：分批視覺判讀切點與調色連貫性
每次讀取 **10 ~ 15 張** Strip PNG（`strips/cut_*.png`），對照 `export_qc_report.json` 依五大標準判讀：

1. **封裝規格**：
   - HDR 成片須為 **`10-bit` + `bt2020nc` + `smpte2084 (PQ)` + `bt2020`**；若誤出為 8-bit 或 Rec.709 標籤標記 **`❌`**。
2. **轉場類型與合理性**：
   - **跨場景／大光影落差跳躍**出現溶解疊影（重影）→ 標 **`❌ 建議改硬切`**。
   - **同場景、同光線微推進**出現溶解 → 視節奏標 **`✅`** 或 **`⚠️ 偏鬆散可改硬切`**。
   - **乾淨硬切** → 標 **`✅ 合適`**。
3. **黑幕與漏剪**：
   - **片中**意外出現純黑幀（`>= 0.1s`）→ 標 **`❌ 疑似漏剪黑洞`**。
   - **片尾黑幕**：建議控制在 **`1.5 ～ 2.5 秒`** 隨音樂尾韻收掉；超過 **`3.5 秒`** 標 **`⚠️ 建議裁短`**。
4. **音訊響度（YouTube 基準）**：
   - Integrated LUFS 目標 **`-14.0 ~ -16.0 LUFS`**、True Peak **`<= -1.0 dBTP`**。
   - Peak `> -1.0 dBTP` 標 **`❌ 破音／削波風險`**；整體音量明顯過大或過小標 **`⚠️`**。
5. **調色與前後 Cut 連貫性**：
   - 檢視切點前後畫面是否出現明顯一明一暗閃跳、白平衡突變、大面積死黑或過曝炸白；若有異常標出時間碼，建議回 DaVinci 依 `davinci-hdr-film-qc` 對應節點（`Node 02 white` / `Node 04 HDR` / `Node 07 HDR2`）微調。

### Step 3：（選用）`gemini-api` 視聽節奏複查
- 僅當使用者要求進一步檢查「J-Cut 聲音先行自然度、配樂情緒對位」或提供 **YouTube 連結**（無本地檔）時，呼叫：
  ```bash
  gemini-api analyze -m gemini-3.6-flash -i "<YouTube網址或本地檔>" "<檢核提示詞>"
  ```

---

## 三、固定輸出報告格式

每次檢核完成後，輸出以下三段式 Markdown 報告：

1. **總體體檢表**：封裝規格（解析度 / FPS / 色深 / 色彩空間）、總片長、Integrated LUFS 與 True Peak、片尾黑幕秒數、異常總數（`❌` / `⚠️`）。
2. **必須修正清單（僅列 `❌` 與 `⚠️`）**：依時間碼列出問題與建議改法，方便直接回 DaVinci 修正。
3. **各轉場逐一檢核清單**：依時間順序逐條列出 `時間碼｜前鏡 → 後鏡`、`轉場類型` 與 `評價（✅ / ⚠️ / ❌）`。
