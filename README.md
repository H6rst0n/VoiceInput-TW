# 語音小窗 · VoiceInput-TW

[下載 Windows 64 位元可攜版（含辨識模型）](https://github.com/H6rst0n/VoiceInput-TW/releases/latest/download/VoiceInput-TW-Windows-x64.zip)

在原本打字的位置按 **F8** 開始口述。在支援的輸入框內，文字會直接在游標位置出現，隨辨識更新。再按一次 F8，最後的辨識結果會取代暫稿。語音在本機 CPU 上處理，支援繁體中文、中英混講與自訂常用詞。

## 開始使用

1. 下載上方 ZIP，將**整個資料夾**解壓到可寫入的位置。
2. 雙擊 `VoiceInput-TW.exe`。可攜版附有執行環境與兩組模型，解壓後即可離線使用。
3. 在目標輸入框放好游標，按 F8，看到「錄音中」再開始說話。按住小提示可拖到別處，程式會記住位置。再按 F8 結束錄音。
4. 在「辨識語言」勾選可能使用的語言，預設為華語與英語。在「常用詞」每行輸入一個詞，或用 `二氧化碳還原反應 → CO₂RR` 指定顯示寫法。

小窗使用 Windows 預設麥克風。若 F8 已被占用，請先關閉其他版本，或使用小窗的錄音按鈕。本機詞典與語言選擇存在程式旁的 `常用詞.txt` 與 `辨識語言.json`。程式不將口述音訊上傳，也不建立錄音檔。

### 欄內預覽與浮動字幕

若聊天框只出現部分文字，繼續說完並按 **F8** 結束。程式能確認暫稿與游標時會補齊定稿。要手動補入，點選目標欄位後按 **F9**。若欄內還有殘留文字且游標已移動，先選取那些字，再按 F9 替換。F9 使用本次開啟程式以來最近一筆非空口述，包含停頓前後的各段。操作只輸入文字，訊息由你自行送出。

「在支援的輸入框內即時顯示」預設開啟。一般 Windows Edit 欄位可直接改寫本次口述範圍。Chrome 等編輯器會在欄內接續輸入，遇到修訂時選取暫稿並更新。網頁可能立即處理這些輸入事件。

在同一欄位按 Backspace、Delete 或打字，會暫停欄內更新。文字穩定且游標未選取文字時，後續口述從新位置接上，已手動編輯的部分保留原樣。若只移動游標，回到原位置或完成編輯後即可繼續。切換欄位或無法確認範圍時會使用浮動字幕。小窗及 F9 補到其他欄位的內容是原始辨識稿，手動修改留在目標欄位。

若欄位未提供可驗證的文字範圍，或你手動取消勾選欄內預覽，就會使用深色浮動字幕，停講後才送出全文。按住字幕卡拖到想要的位置，放開後會記住位置。瀏覽器、自訂編輯器和聊天軟體的支援度依實際欄位而異。

## 即時預覽與定稿

**Streaming Zipformer INT8** 提供中英即時字幕。**SenseVoice-Small INT8** 在停頓或結束時重新辨識整段，支援華語、英語、粵語、日語、韓語。

只勾華語與英語時，程式根據即時稿優先用華語或英語提示重聽。結果不合適時再試另一個提示；複核仍失敗時會優先保留可用的即時稿。若複核漏掉即時稿已命中的常用詞，也會保留該段即時稿。關閉「離線複核」可直接採用已有的中英即時稿。

## 從原始碼執行

使用 Windows x64 與 Python 3.11 x64（含 Tk）。在專案目錄開啟 PowerShell：

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r source/requirements.txt
.\.venv\Scripts\python.exe source/models.py
.\.venv\Scripts\python.exe source/voice.py
```

首次安裝套件及下載模型需要連網。`models.lock.json` 記錄兩個上游倉庫的固定 revision、檔名、大小和 SHA-256。下載腳本逐檔驗證後才替換檔案，中斷後可以重跑。每次啟動都會離線驗證模型；單獨檢查請執行 `python source/models.py --verify`。

## 授權與來源

本專案自有程式碼採 [MIT License](LICENSE)。模型權重與第三方套件各自適用上游條款。

| 隨附模型 | 原作者、轉檔與條款 |
| --- | --- |
| 中英雙語 Streaming Zipformer | 原模型由 **pfluo** 發布，**csukuangfj / sherpa-onnx** 提供 ONNX 版本。原版與此轉檔發布頁均標示 Apache-2.0。[原模型](https://huggingface.co/pfluo/k2fsa-zipformer-chinese-english-mixed) · [固定轉檔版本](https://huggingface.co/csukuangfj/sherpa-onnx-streaming-zipformer-bilingual-zh-en-2023-02-20/tree/98590b7ed6443e77b714204da2757d75e1a642f4) · [Apache-2.0](licenses/Apache-2.0.txt) |
| SenseVoice-Small | **FunAudioLLM / FunASR，Alibaba Group**；**csukuangfj / sherpa-onnx** 提供 INT8 ONNX 版本。轉檔附帶的 LICENSE 指回 FunASR 模型條款。再散布時請保留來源、作者與模型名稱。[原模型](https://huggingface.co/FunAudioLLM/SenseVoiceSmall) · [固定轉檔版本](https://huggingface.co/csukuangfj/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17/tree/2365baeacb507f821a0c8120fcee3d484dba7a07) · [FunASR 模型條款 v1.1](licenses/FunASR-model-v1.1.txt) |

可攜版使用 [sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx) 推論、[python-sounddevice](https://github.com/spatialaudio/python-sounddevice) 錄音及 [OpenCC Python](https://github.com/yichen0831/opencc-python) 轉為臺灣繁體。Release 的 `licenses` 資料夾隨附模型與執行環境的授權文件。
