---
name: davinci-export-qc
description: DaVinci Resolve 匯出成品最終總體檢（必須同時搭配 .mp4/.mkv 成片與 .drp 專案檔）。當使用者提供已匯出的旅行 Vlog 成片與對應 .drp，要求檢查各片段真實 ST 2084 PQ Nits、Node 04/06 調色參數建議、全片轉場（含粗剪 Marker 對帳與多格並排過渡）、黑幕秒數、HDR 封裝規格與音訊響度（LUFS / dBTP）時自動觸發。
---
# DaVinci Export Final QC（匯出成品最終總體檢）

本技能專責**成片匯出後、上傳 YouTube 前**的物理級總體檢，以 **確定性 Python（`.drp` 節點與 Marker 解碼 ＋ ST 2084 PQ Nits 量測 ＋ `ffmpeg` 單次掃描）＋ AI 視覺判讀切點影格條** 協作，輸出精簡的「需調整片段目標數值表」與待修清單。

---

## 一、強制輸入規範（`--drp` 必填）

1. **必須同時提供「匯出成片（`.mp4`／`.mkv`）」與「對應專案（`.drp`）」**：
   - 未提供 `.drp` 時，**必須停下向使用者索取 `.drp`**，禁止只靠 `.mp4` 盲猜相對調參量。
2. **原片與專案唯讀不改**：所有解壓與抽圖皆寫入暫存工作夾，不修改原始 `.mp4` 或 `.drp`。

---

## 二、執行流程

### Step 1：執行成片與 `.drp` 雙重掃描
```bash
python scripts/inspect_export.py "<成片.mp4或.mkv>" --drp "<專案.drp>" --out "<工作暫存夾>" --tonemap
```
腳本會自動完成：
1. **`ffprobe` 封裝驗身**：解析度、FPS、色深（`10-bit` vs `8-bit`）、`bt2020nc` / `smpte2084`（PQ）/ `bt2020`、音訊取樣率。
2. **`ffmpeg` 單次掃描**：同時擷取 `blackdetect`（黑幕起訖與秒數）、`ebur128`（Integrated LUFS 與 True Peak dBFS）與 `scene` 切點，並為每個切點前後 `±1.5s` 抽取 8 格橫向 Strip PNG。
3. **`.drp` 深度解碼（透過本機 `libzstd.dll`）**：
   - 依時間軸 Clip 邊界逐顆從 `.mp4` 計算真實 **ST 2084 PQ Nits**（`P01 / P05 / P50 / P95 / Max Nits` 及 `< 1.0 Nit %`、`> 203 Nits %`）。
   - 解出每顆目前的 **`Node 04 (HDR)`**（`Global / Highlight / Light / Shadow / Dark / Black`）與 **`Node 06 (Dehancer)`** 參數（含 `Analogue Range Limiter` 與 `250D / 200T / 500T`），並讀取時間軸 **Markers** 與 **Clip Comments** 帶入粗剪意圖。

### Step 2：依 `davinci-hdr-film-qc` 基準判定異常與目標數值
每次讀取 **10 ~ 15 張** Strip PNG（大量切點派 `flash` subagent 分批處理），結合 `export_qc_report.json` 依以下基準檢核：

1. **封裝與音訊響度**：
   - HDR 成片須為 **`10-bit` + `bt2020nc` + `smpte2084 (PQ)` + `bt2020`**。
   - 音訊目標 **`-14.0 ~ -16.0 LUFS`**、True Peak **`<= -1.0 dBTP`**（Peak `> -1.0 dBTP` 標 **`❌`**）。
2. **PQ Nits 與 `Dehancer` 防誤報規則（對齊 `davinci-hdr-film-qc` 亮環境／手機標準）**：
   - **日景／明亮漫射白與亮部密度**：主要亮面濃密帶須推齊貼近 **`203 Nits`**（微寬容 `210 ~ 220 Nits`，停在 `140 ~ 170 Nits` 判偏暗），中間調 `60 ~ 140 Nits`；但遇**外海＋厚雲大景**（深海濃密帶 `55 ~ 95 Nits`、白雲波峰已貼 `203 Nits`）不誤判偏暗。
   - **改看 `P05`＋`< 1 Nit %`＋負 `Global`**：因 `Dehancer 2383` 原生 Toe 本就會把最暗 `1%`（`P01`）收在 `0.15~0.45 Nits`，**不死盯 `P01 >= 1.5`**；改以 `P05` 過低、`< 1.0 Nit 佔比 > 25%` 或室內誤掛負 `Global`（如 `-0.16`）作為主要過暗警報。
   - **兩大物理例外不誤報**：極小面積點狀反光（`< 2%` 面積衝 `550~1,000 Nits`）只要 `P95` 在 `203~300 Nits` 內即 Pass；純淺色／展牆畫面 `P01 > 3 Nits` 不判泛灰。
   - **純波形三分流與 `Node 04` 調參紅線（對齊 `davinci-hdr-film-qc` §四.2.5 / §四.6）**：`P95` 近 `203 Nits` 但 `P50 < 60 Nits`（狀態 B／GoPro 等）嚴禁給負 `Global`、改微正 `Light` 上托；暗部懸浮 `3 ~ 5 Nits` 以上（狀態 C／手機 HDR，非純淺色牆）嚴禁拉正 `Shadow`、改由 `0.00` 往微負下壓（必要時於 `Primaries` 降 `Midtone Detail -10 ~ -20`）；白衣／大面積亮面 `Highlight Exp` 不壓超過 `-1.00`；VND 暗角不建議額外拉 Power Window 修四角。
   - **`Global` 變動同步補償 `Highlight`**：計算 `Node 04` 目標數值時，只要同時動到 `Global`（如 `+0.16`），必須同步扣回等量 `Highlight`（`-0.16 ~ -0.20`），嚴格依 `Global > Highlight > Light > Shadow` 順序輸出。
   - **`Node 06 (Dehancer)` 防呆**：確認 `Analogue Range Limiter = Off`、`Tonal Contrast = -8`，室內／夜景應使用 `200T`／`500T`。
3. **轉場與黑幕檢核（含粗剪對帳）**：
   - 跨場景／大光影落差出現溶解疊影 → 標 **`❌ 建議改硬切`**。
   - **多格並排與單素材分割轉場防誤報**：切點出現對稱 **3 格並排（`2–3s`）**、**2×2 四格拼貼（`1.5–2s`）**，或**單素材直三／橫三／`2×2` 階梯揭幕轉場（約 `1～1.5s`）**且無閃爍特效時，判為 **`✅ 合適`**（對應粗剪 `Pink` Marker）。
   - 片中意外黑洞（`>= 0.1s`）標 **`❌`**；片尾黑幕建議 **`1.5 ～ 2.5 秒`**，超過 `3.5 秒` 標 **`⚠️ 建議裁短`**。

---

## 三、固定精簡輸出格式

1. **總體體檢表**：封裝規格、片長、LUFS／True Peak、片尾黑幕秒數、異常總數。
2. **「僅列需調整片段」的調色參數表**（已 Pass 片段直接略過，按場景分組）：
   - 欄位：`# | 素材 | 時間碼 | 實測 P05 / P50 / P95 (Nits) | 目前 Node 04 (G/H/L/S) | 建議調到目標數值`
3. **轉場／黑幕／音量待修清單**（僅列 `❌` 與 `⚠️`）。
