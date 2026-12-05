# 預測前檢查 A/B 驗收

用同一批是非題驗收。平常比較 A 原版提示與 B 加短提示。組提示時加 `--premise-guard`，兩組都開短提示，僅 B 加「有事前證據顯示前提改變就捨棄舊情境調整」的規則。兩種比較各用新的輸出目錄。

```sh
python experiments/precheck_ab/ab_eval.py prompts --dir batch --questions questions.jsonl --model-cutoff YYYY-MM-DD
python experiments/precheck_ab/ab_eval.py run --dir batch --model PROVIDER/MODEL_VERSION
python experiments/precheck_ab/ab_eval.py seal --dir batch
python experiments/precheck_ab/ab_eval.py score --dir batch --answers answers.jsonl
```

## 題目與答案

- 題目 JSONL 每行含唯一字串 `id`、`question_text`、預測資訊截止日 `as_of`、預計揭曉日 `resolve_date`，可附 `resolution_criteria`、`fine_print`、`background_info` 和 `context`。提示的「今天」採 `as_of`。背景內容與來源都應在該日可取得。
- 驗收前提穩定性時，事先用 `premise_change_source` 標出有可核對來源的題目，並把事前證據摘要放進兩組共用的 `context`。標記用於統計該子集。
- 另存答案 JSONL，每行含 `id`、整數 `outcome`（0 或 1）、`outcome_known_date`（結果首次可公開確認的日期，以來源記錄為準）。日期一律用 `YYYY-MM-DD`。如果結果在預測日或模型截止日當日以前就可知，整批不判定。只知道平台結算日的歷史題需要另查首發時間。
- 正式驗收優先用預測時尚未揭曉、可在揭曉前保存封存指紋的同型題。歷史回放還需核對當時的題面和背景。相關事件或同一題的多個期限只採一筆，逐題重抽的區間才有較合理的解讀。

## 執行與判定

- 兩組沿用正式機器人的提示組裝，固定模型版本、溫度 0、共用同一份資料，使用相同的末行解析和機率範圍。預設 1%–99%，`--lens` 隨現行模板改用 2%–98%。真模型每題每組呼叫一次，最多同時兩個請求。離線可改用 `run --fake`。
- 封存前另外保管答案。把封存時印出的指紋留於獨立、有時間記錄的位置。程式拒絕覆寫封存、拒絕缺答案或兩組題號不一致的對帳。封存檔可存在可寫磁碟，獨立存下的指紋才能供第三人核對封存時間和內容。
- 報命中數、Brier、對數分數、交卷率和配對 95% 信賴區間。無效交卷按 50% 計分。用平均離 50% 的距離配平一組「A 只收縮機率」的對照。對數分數作為離線比較，FutureEval 的完整計分另見[官方方法](https://www.metaculus.com/futureeval/methodology/)。
- B 有效交卷率比 A 低超過 2 個百分點即退回。B 必須同時改善 Brier 與對數分數，並在 Brier 上贏過保守對照，三個配對區間都須支持改善。前提穩定性模式還要求已標記子集的 Brier 有明確改善。候選通過後用下一批獨立封存題複驗。

離線測試用 `python experiments/precheck_ab/test_ab_eval.py`。
