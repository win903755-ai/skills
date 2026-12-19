---
name: davinci-vlog-roughcut
description: Sony a6700 S-Log3 旅行 Vlog 無損粗剪與 FCPXML 時間軸藍圖生成。當使用者提供原始素材資料夾（跨天／多記憶卡 .MP4）與 BGM 音檔，要求依音樂 BPM 節拍、拍攝時間順序、畫面內容分類（大景／空鏡／人物美食／光線條件／🟢🟡🔴分流）與 davinci-hdr-film-qc §五 轉場節奏規則，產出 24fps .fcpxml 匯入 DaVinci Resolve 接續調光時自動觸發。
---
# DaVinci Vlog Rough Cut & FCPXML Builder

本技能以 **確定性 Python 腳本（量測、抽圖、組裝 XML）＋ AI 視覺判讀** 協作，將 Sony α6700 原始 `S-Log3` `.MP4` 素材無損整理為 **24 fps `.fcpxml` 剪輯藍圖**，匯入 DaVinci Resolve Studio 21 後無縫對接 `davinci-hdr-film-qc` 進行調色與最終 QC。

---

## 一、核心原則與無損紅線

1. **原片絕對無損**：嚴禁修改、移動、重新命名或轉檔任何原始 `.MP4` 素材，也不得輸出重編碼的成片 MP4。
2. **暫存縮圖專用還原 LUT**：抽縮圖拼圖（Contact Sheet PNG）時，僅在暫存 PNG 濾鏡鏈依機型掛載對應官方還原 LUT：
   - Sony `S-Log3` 預設路徑：`D:\temp\slog\SonyLookProfiles_SLog3_SGamut3Cine\1_SGamut3CineSLog3_To_LC-709.cube`（可用 `--lut` 參數覆蓋）。
   - GoPro `GPLOG2`（`100GOPRO`／MISSION 1）預設路徑：`D:\temp\GPLOG2_to_Rec709_65_EV+1.8_Rolloff_v2.cube`（可用 `--gopro-lut` 參數覆蓋）。
   - 此 LUT **絕不寫入 `.fcpxml` 或動到原片**，匯入 DaVinci 後仍由原生 Log 進 `Color Management`。
3. **AI 寫 JSON、Python 組 XML**：AI 僅負責看縮圖決定分類與精華區間並輸出結構化 JSON；所有 `24 fps`（或 `23.976` `1001/24000s`）幀數計算、Timecode 對齊、J-Cut 音軌錯開與 XML 語法一律由 `scripts/build_fcpxml.py` 生成，杜絕 Media Offline。
4. **分批看圖防爆 Token**：每次僅送入 **10 ~ 15 支**素材的縮圖拼圖進行判讀（大量素材分批或派 `flash` subagent 寫入 JSON），不一次灌爆主對話。
5. **Media Pool 衍生素材禁入 `scratch`（防 `Media Offline`）**：3×2 縮圖拼圖 PNG、`roughcut_manifest.json` 等純過程暫存放在工作暫存區（`scratch`）；但凡會匯入 DaVinci Media Pool 並參與成片輸出的衍生媒體（如 `_slowmo_24fps` 慢動作 MP4 與原速 WAV），**一律存於素材根目錄下的 `_slowmo_24fps\`**，嚴禁寫入對話 `scratch`，避免日後刪除對話導致 DaVinci 專案出現 `Media Offline`。同時僅允許於素材根目錄新建 `_slowmo_24fps\`，不改動原始記憶卡子資料夾內的任何原片。

---

## 二、附屬腳本（位於 `scripts/`）

| 腳本 | 用途 | 說明 |
| :--- | :--- | :--- |
| `scripts/analyze_bgm.py` | 音樂節拍骨架分析 | 讀取 BGM 計算預估 BPM、一小節秒數（4/4 拍）與第一拍起點；支援 `--bpm` 直接指定。 |
| `scripts/scan_and_preview.py` | 素材掃描、時間排序與掛 LUT 抽拼圖 | 呼叫 `ffprobe` 取 `creation_time` / `timecode` / FPS / 時長，依拍攝時間排序、標記跨天／大跳躍交界點，並用 `ffmpeg` 掛還原 LUT 抽出 3×2 PNG 拼圖與初步草稿 `roughcut_manifest.json`。 |
| `scripts/build_fcpxml.py` | 離線時間軸 `.fcpxml` 輸出（備案） | 讀取 AI 標註完成後的 `roughcut_manifest.json`，依 `davinci-hdr-film-qc §五` 安插過渡空鏡／紅色 Marker 留白、建置 J-Cut 錯開音軌、並在尾端隔開 30 秒放入 🟡 備選區，輸出 24fps `.fcpxml`（`asset` 與 `asset-clip` 統一採用原片 NTSC 時間基準）。 |
| `scripts/build_resolve_timeline.py` | DaVinci 原生 API 直建與慢動作分軌（首選） | 透過 `DaVinciResolveScript` 直接綁定 Media Pool 內的 `MediaPoolItem` 建置 24fps 時間軸、J-Cut 與彩色 Markers（徹底避開 Windows FCPXML `59.94` Drop-Frame 與中文路徑連結失敗），並自動將 `slow_mo: true`（`fps >= 50`）無損分軌為 `24fps` 慢動作 MP4 ＋ `48kHz WAV` 原速音訊。 |

---

## 三、輸入需求

1. **原始素材資料夾路徑**（支援跨天、多記憶卡子資料夾遞迴掃描 `.MP4`）。
2. **原版 BGM 音檔路徑**（或直接提供已知 BPM；可用未經 DaVinci AI 延展的原版音樂先算節拍）。
3. **目標片長（選填）**：若指定目標片長（如 `5:40`），容許 **`±5 秒`** 彈性；AI 於 Step 3 挑選區間時會據此調整單顆小節數配比，**絕不硬拉至片尾或塞廢片湊數**。若避開手晃與廢段後，乾淨精華總長仍與目標差距超過 `±5 秒`，**必須先停下回報實際可達片長**，由使用者決定新片長後再組裝。

---

## 四、五步驟執行流程

### Step 1：音樂節拍骨架分析
- 執行 `python scripts/analyze_bgm.py "<BGM路徑>"`（若使用者已告知 BPM，改加 `--bpm <數值>`）。
- **防呆確認**：因 Lo-fi 音樂易發生倍頻／半頻誤判（如 `85` 誤判成 `170`），須將偵測到的 BPM 與一小節秒數（例如 `85 BPM` → 一小節約 `2.82 秒`）印出給使用者確認，不盲猜預設值。

### Step 2：素材掃描與時間排序
- 執行 `python scripts/scan_and_preview.py "<素材資料夾>" --out "<工作暫存夾>"`。
- 腳本遞迴掃描所有 `.MP4`，依 `creation_time` 由早到晚排序，標記 `time_jump`（跨日或間隔超過 2 小時）交界點，並產出 `roughcut_manifest.json` 骨架與每支影片的 3×2 還原 LUT 縮圖拼圖（PNG）。
- **macOS 隱藏檔防呆**：若記憶卡或外接硬碟含 macOS 產生的 AppleDouble 中繼檔（`._*.MP4`），`ffprobe` 會直接報錯中斷；掃描前或自訂腳本過濾時須排除 `p.name.startswith("._")`。

### Step 3：抽圖分類、呼吸感節奏與安全分流（分批處理）
- 每次讀取 **10 ~ 15 張**拼圖 PNG（大量素材派 `flash` subagent 分批處理），於 `roughcut_manifest.json` 填入每支素材的判讀結果：
  - **`shot_type`（景別／用途）**：`Wide_大景`、`Cutaway_空鏡特寫`、`Subject_人物美食`
  - **`lighting`（光線條件）**：`Day_晴天`、`Overcast_陰天`、`Indoor_室內`、`Night_夜景`
  - **`grade_priority`（光影分級標記，節省調色與快取算力）**：
    - `輕量過關`：低反差陰天遠景、平緩水面、單純移動過場鏡頭 → 進 Color 頁面套用基準節點、確認不死黑不過曝即 Pass。
    - `重點 HDR 精修`：水面波光、斜射陽光、煙霧、強光樹葉、深色林間陰影／大光比逆光 → 逐顆進 Color 頁面精細控光。
  - **`tier`（狀態分流）**：
    - `green`（🟢 主線精華）：構圖穩、光線佳，挑出對齊音樂拍點／小節倍數的精華區間（填入 `in_sec`、`out_sec`），須檢查 3×2 拼圖第 1 格與第 6 格穩定度：**有明顯聲音預期做 J-Cut 的素材（且原片總長足夠時）進點預設 `in_sec >= 2.0 秒`**（避開起手晃並留足片頭 Handle），**片尾預設避開原片最後 `0.8～1.0 秒`**（`out_sec <= duration_sec - 0.8`，極短素材除外）以防吃到收尾按鍵晃動，並**禁止每顆切得一樣長**，依以下呼吸感節奏分配：
      - **`Wide_大景`**：優先給 **1.5 ～ 2 小節**（如 78 BPM 下約 `4.62 ~ 6.15 秒`），留足掃視風景的時間。
      - **`Subject_人物美食`**：依動作完整度給 **1 ～ 2 小節**（約 `3.08 ~ 6.15 秒`），不在動作一半硬切。
      - **`Cutaway_空鏡特寫`**：給 **0.5 ～ 1 小節**（約 `1.54 ~ 3.08 秒`），作為輕快過場或節奏點綴。
      - **相鄰不連撞**：連續兩顆鏡頭避免採用完全相同的小節長度，形成「長 → 中 → 短 → 長」的自然起伏。
    - `slow_mo`（選填布林值，`59.94fps` 專屬）：若素材為 `fps >= 50`（如 `59.94fps`）且適合放慢（風景慢搖、人物互動），標記 `"slow_mo": true`，挑 `2 ~ 3 秒` 原片區間；MCP 將透過 `ffmpeg -itsscale 2.5 -c:v copy` 無損分軌為 `24fps` 慢動作畫面（`5 ~ 7.5 秒`）＋ `48kHz WAV` 原速聲音。
    - `yellow`（🟡 備選區）：微晃、偏暗或重複角度，保留完整片段（不刪除）。
    - `red`（🔴 純廢片）：全黑、蓋鏡頭或誤觸拍地板（僅標記排除，**絕不從硬碟刪除**）。
  - *（S-Log3 拼圖已掛 `1_SGamut3CineSLog3_To_LC-709.cube` 還原，判讀更接近實景；仍須注意勿把夜間低光誤判為廢片。）*

### Step 4 & Step 5：依 `davinci-hdr-film-qc §五` 組裝並產出 `.fcpxml`
- 執行 `python scripts/build_fcpxml.py "<roughcut_manifest.json>" --out "<輸出.fcpxml>" --fps 24`。
- 腳本會自動完成：
  1. **同場景鎖定與避免大景疲乏（Scene-Locked Cutaways）**：依拍攝時間間隔（`>= 1 小時` 或 `time_jump_before`）切分場景區塊，`Cutaway_空鏡特寫` 原則上留在原拍攝時間順序播放；僅在**同一場景內**連續 `3 ~ 4 顆` `Wide_大景` 時，才從**同場景內**調度空鏡緩衝，**嚴禁跨場景／跨天借用空鏡**。
  2. **跨天／大時間跳躍（Scene / Time Jump）**：不跨場景硬塞空鏡，改於交界處標記 **`Purple` Marker（`[建議 Cross Dissolve]`）** 並自動替前後兩側各預留 `>= 0.6 秒` Handle，方便一鍵套用溶解轉場。
  3. **溫和版多格並排過渡（僅限大章節或碎片快收，嚴禁滿版 9 格快閃與密集 SFX）**：
     - 遇到**跨城市／大地區轉折**（如沖繩 → 九州）或**同主題連續 `4 顆以上` 美食／小店碎片**時，可於該區段起點標記 **`Pink` Marker（`[建議 3 格並排章節過渡 (2~3s)]` 或 `[建議 2×2 碎片快收 (1.5~2s)]`）**，供進 DaVinci `Edit` 頁面手動疊軌排版，BGM 順暢流過（15 秒 IG Reels / Shorts 預告片才可改用 3×3 網格閃切＋SFX）。
  4. **J-Cut 音軌交疊**：`build_resolve_timeline.py` 透過 `ffmpeg volumedetect` 量測音量，僅對有明顯環境音／人聲的鏡頭（`mean_volume >= -32 dBFS` 或 `max_volume >= -18 dBFS`）輪流分派至錯開通道（`A1`/`A2`）並提前 `1.0 ~ 1.5 秒` 淡入；聲音過微弱的靜態空鏡則齊切不疊軌。
  5. **時間軸結構**：`V1` 為主線精華＋過渡空鏡；`V1` 結尾**隔開 `30 秒` 空白**後放入所有 🟡 黃色備選區完整片段；所有景別／光線／狀態標籤同時寫入 **Timeline Markers（含顏色）** 與 `<keyword>`。

---

## 五、匯入 DaVinci Resolve 後的接續工作流

1. **優先透過 `davinci-resolve` MCP ＋ `build_resolve_timeline.py` 自動整理與直建**（需開啟 DaVinci Resolve Studio 並於 `Preferences → System → General` 啟用 `External scripting using: Local`）：
   - 產出 `roughcut_manifest.json` 後，先徵詢使用者確認，再依序執行：
     1. `resolve_status`：確認目前開啟的專案與連線狀態。
     2. `organize_media_pool_from_manifest`：自動於 Media Pool 建立分類子資料夾（`01_Wide_大景`、`02_Cutaway_空鏡特寫`、`03_Subject_人物美食`、`04_備選區_Yellow`、`05_廢片_Red`）、匯入／歸位原片，並寫入 **Clip Color** 與畫面備註。
     3. 執行 `python scripts/build_resolve_timeline.py "<roughcut_manifest.json>" --timeline "<時間軸名稱>"`：自動為 `slow_mo: true`（`fps >= 50`）無損分軌 `24fps` 慢動作視訊 ＋ `48kHz` 原速 WAV（預設存於素材根目錄 `<source_dir>\_slowmo_24fps\`，不存於對話 `scratch`）並匯入 `06_SlowMo_分軌` Bin，同時直接綁定 `MediaPoolItem` 建置 24fps 時間軸、J-Cut 音軌（原速聲音對齊起點）與彩色 **Timeline Markers**（`Green`/`Cyan` 鏡頭、`Yellow` 備選、`Red` 缺口、`Purple` 建議 `Ctrl+T` 視訊 Cross Dissolve、`Blue` 建議 `Ctrl+Shift+T` 音訊 Crossfade；可用 `--no-transition-markers` 關閉；`import_fcpxml_timeline` 僅作 XML 匯入備用）。
2. **備案（手動匯入 XML）**：若未開啟 DaVinci 或未連接 MCP，於 DaVinci `Edit` 頁面 `File → Import → Timeline...` 匯入產出的 `.fcpxml`，勾選 **`Automatically import source clips into media pool`**（確認時間軸設定為 `24 fps`）。
3. **人工微調與配樂**：檢查 30 秒空白前的 24fps 主線與空白後的 🟡 備選區；確定片長後放入原版 BGM（開頭對齊第一拍），用 DaVinci 聲音 AI 延展／收尾。若最後一顆為車流等高噪音鏡頭，環境音應提早淡出或再降 `-6 dB`，避免與柔和的 BGM 尾奏衝突。
4. **局部重剪工作流（不破壞既有轉場與配樂）**：若已手動加入 Cross Dissolve、Audio Crossfade 或 BGM 后需微調單段長度／替換鏡頭，**切勿重建整條時間軸**；改由 API 讀取目標片段的 `GetStart()`／`GetEnd()` 座標，將重剪版本精準貼上 **`V2` 軌道**供即時對照替換。
   - **單素材分割轉場（直三／橫三／`2×2`）與 Marker 防疊規則**：
     - **Marker 防疊**：`Purple`（`[建議 Cross Dissolve]`）與 `Pink`（分割轉場建議）Marker 不可放在 `rel_fr - 1`（縮放檢視會與 `rel_fr` 鏡頭 Marker 疊成一點），一律放在換鏡點**前 `12 格`（`0.5 秒`，`max(0, rel_fr - 12)`）**並避開既有 `used_frames`；`Blue`（`[建議 Audio Crossfade]`）僅標記真正提前進音的 J-Cut（`a_start < v_start - 2`），齊切音軌不標記。
     - **選點與疊軌（不改 `V1` 原長與 BGM 拍點）**：挑選構圖對稱／線條明確且進入新章節或地標的片段，全片點綴 `1～2 處`（需有至少 `30～36 格` 片頭 Handle）；從片頭 Handle 往前拉出引子疊在上一顆尾端的 `V2`～`V4`（三格）或 `V2`～`V5`（`2×2`），結尾對齊 `V1` 原起點。
     - **新增軌道必開**：透過 `Timeline.AddTrack("video")` 新增的 `V3+` 軌道預設停用，建置後必須呼叫 `Timeline.SetTrackEnable("video", track_idx, True)`。
     - **錯開進場節奏（24fps）**：`直三`／`橫三` 依 `-30f` → `-22f` → `-14f`；`2×2`（順時針）依 `-32f` → `-24f` → `-16f` → `-8f`（每格間隔 `8 格`）。
     - **Cropping 與 `Fill` 換算防呆**：`CropTop`/`CropBottom` 嚴禁設成等於時間軸高度（設到時間軸高度上限如 `1646` 會裁成全透明消失）。在 `Fill` 模式下，水平滿版寬以時間軸寬度為準（`2×2` 半切 `CL/CR = 1920`），垂直裁切受原片高度比例影響（如 `4000×3000` 垂直 `1/3 ≈ 1000`、`1/2 = 1500`）；做「橫三」時將**中條放在最上層（`V4`）**（`V2` 上條 `CB=1000` → `V4` 中條 `CT=1000, CB=1000` → `V3` 下條 `CT=1000`），可自動蓋齊三等分邊界。
     - **`3840×1646`（2.33:1）專案下透過 API 設定 `Crop` 的實測基準**：
       - 務必確認**專案與時間軸解析度**皆設為 `3840×1646` 且各疊軌片段統一為 `Scaling = 3 (Fill)`（避免僅部分軌道套用 `Fill` 造成座標不一致）。
       - 在此條件下，DaVinci Python API 對 `4000×3000` 素材的 `Crop` 滿幅上限實測為 **水平 `1097.3` × 垂直 `823.0`**（而非 UI 的 `3840×1646`），且單邊設到貼近上限（如 `820`～`823`）會整顆裁成透明消失：
         - **`2×2` 四格對半**：`CropLeft/Right = 549.0`、`CropTop/Bottom = 412.0`。
         - **`橫三`（`V4` 中條置頂）**：`V2` 上條 `CB = 549.0`、`V4` 中條 `CT = 549.0, CB = 549.0`、`V3` 下條 `CT = 549.0`。
     - **滑入動態**：DaVinci Python API 無法建立 Edit 頁面 Keyframe，若需滑入動態可於 UI 幫各疊軌開頭加 `Push` 轉場（`10 格`），或手動打 2 顆 `Position X/Y` Keyframe（起點移出畫面、10 格後歸 `0` ＋ `Ease Out`）。
5. **調色與最終 QC**：進 `Color` 頁面套用 7 節點／6 節點 PowerGrade，並觸發 **`davinci-hdr-film-qc`** 進行波形與成片檢核。
