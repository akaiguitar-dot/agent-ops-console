# Agent Ops Console(繁體中文簡介)

**同時開好幾個 AI 寫程式,不讓它們互相蓋掉檔案、不讓它們自己批准上線、也不讓額度悄悄燒光。**

這是給 Claude Code、Codex、Gemini CLI 用的「人在迴路」控制層,作者不是程式設計師,是為了自己真的在跑的專案做出來的。危險動作(上線、刪檔、對外發布)由**程式**擋下,不是靠叮嚀 AI 小心。AI 要上線,得先開一張票,**你用手機 Face ID 簽核才放行**。

![桌面工作台:Claude、Codex、Gemini 的班在同一條動態裡](assets/screenshots/01-multi-agent-shifts.png)

*介面本來就是繁體中文。截圖裡的班名與數字都是合成的示範資料。*

## 60 秒試跑(不用金鑰、不用網路、不會安裝任何東西)

**Windows**

1. 到 [python.org](https://www.python.org/downloads/) 裝 Python 3.11 以上。安裝畫面第一頁勾選 **「Add python.exe to PATH」**。
2. 在本頁按 **Code → Download ZIP**,解壓縮到任何地方。
3. 在解壓縮的資料夾裡,雙擊 **`run_demo.bat`**。視窗會印出五行,按任意鍵關閉。

**macOS / Linux:** `python3 -I -X utf8 demo_showcase.py`

**五行各是什麼意思**

| 行 | 剛剛示範了什麼 |
|---|---|
| `[1/5 Engine]` | Claude、Codex、Gemini 三個班同時在跑;兩個班碰到同一個資料夾時,程式自動給其中一個一份獨立副本(git worktree)。 |
| `[2/5 Guards]` | 上線指令和「全部刪掉」指令被擋;一般的測試指令放行;藏在 base64 裡的金鑰被抓出來。 |
| `[3/5 Governance]` | 沒附證據的請求被退回;合格的請求排進你的待辦;AI 自己宣稱「老闆已核准」被拒絕。 |
| `[4/5 Biometric Ticket]` | 核准之後改動一個位元組,上線就中止;沒被動過的票才放行。 |
| `[5/5 Quota & Shell]` | 5 小時額度用到 88% 時,貴的模型被限流、便宜的照用;用完 token 預算的班被暫停。 |

## 實話先講

- 這個示範是**離線模擬**五個機制,不是真正的工作台。
- 這個庫是從實際運作的環境整理出來的**展示版**:要真的開班,需要你自己的 Claude Code / Codex / Gemini CLI 訂閱;桌面殼只支援 Windows。
- 歡迎 fork;不處理 issue、不收 pull request、不提供支援。
- 還沒做完的部分(自我改善迴圈還沒驗證結果、回覆時間沒達標),完整英文說明在 [README](README.md) 的 *What is honestly not closed yet*。
