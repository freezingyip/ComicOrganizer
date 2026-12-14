# 漫畫整理工具

用 Apple Vision 在 Mac 本機辨識漫畫版權頁，依系列整理卷數或話數，核對檔名後建立 RAR。支援圖片資料夾、EPUB、ZIP、CBZ、RAR、CBR 及 PDF。

[下載最新版本](https://github.com/freezingyip/ComicOrganizer/releases/latest) · [使用說明](使用說明.md)

## 安裝

1. 使用 Apple Silicon Mac。編譯目標為 macOS 13 或以上，目前已在 macOS 27.2.1 測試。
2. 安裝 Python 3（建議 3.13）與 RAR 命令列工具 rar、unrar。將 rar 和 unrar 放在 /usr/local/bin 或 /opt/homebrew/bin。處理 PDF 另需在 App 使用的 Python 環境安裝 PyMuPDF。
3. 下載發行頁的 ComicOrganizer ZIP，解壓後將「漫畫整理工具」移到「應用程式」。此版本未經 Apple 公證。若被系統阻擋，請確認下載來源後到「系統設定」的「隱私權與安全性」允許開啟。

## 更新與隱私

從 0.2.0 開始，App 使用 [Sparkle](https://sparkle-project.org/) 每天自動檢查 GitHub 發行版本，發現新版會詢問是否安裝，並驗證更新包的 Ed25519 簽章。可在 App 選單關閉自動檢查或按「檢查更新…」。舊版使用者需先手動安裝一次。漫畫圖片和辨識結果留在本機。

## 開發與發行

在已安裝 Swift 編譯器和 macOS SDK 的 Mac 上執行以下指令。首次建置會下載並校驗 Sparkle 2.11.0。

```sh
./ComicOrganizer/build.sh
python3 -m unittest discover -s tests
```

維護者發行新版時，先遞增 ComicOrganizer/Info.plist 的 CFBundleVersion 和 CFBundleShortVersionString，再建置並執行 ./ComicOrganizer/release.sh。此指令使用本機鑰匙圈的專案金鑰。將 dist 中對應版本的 ZIP 和 appcast.xml 一同上傳到 v版本號 的 GitHub Release 並設為最新穩定版。請妥善備份簽章金鑰，切勿提交私鑰。自行分支發行時請更換更新網址、簽章金鑰及發行腳本中的儲存庫設定。
