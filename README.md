# mahjong-photo-miai

實體日麻遇到「打哪張？」時，拍照傳給 Claude（Claude Code），由它讀出牌桌，
產生 [Miai](https://github.com/nanomena/miai-riichi-viewer) 編輯頁連結，並附上 Miai AI 的建議。

## 怎麼用

1. Claude app → Claude Code → 新對話，選這個 repo
2. 傳照片，加一行局況，例如：`東2局 1本場 供託0，我西家，問第6巡`
3. 稍後回來看：Claude 會回辨識結果、Miai 建議，以及編輯頁連結
4. 有讀錯的牌就在編輯頁點牌修正，Miai 會重新分析

拍照建議：從自己座位拍全桌，手牌、四家的河、寶牌指示牌、分數顯示器都入鏡；
看不清楚也沒關係，在編輯頁修就好。

## 內容

- `CLAUDE.md`：給 Claude 的工作手冊
- `tools/miai_position.py`：牌桌 JSON → 編輯頁連結 + Miai 建議
- `tools/setup.sh`：安裝 Miai 的格式檢查（可選）
- `docs/table-format.md`：牌桌 JSON 格式
- `examples/`：範例
