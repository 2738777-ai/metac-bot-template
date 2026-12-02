# 預測前檢查 A/B 驗收

A＝原版提示；B＝原版＋預測前檢查（`XIAOWANG_PRECHECK=1`）。其他全部固定。

```
python experiments/precheck_ab/ab_eval.py prompts --dir 輸出 --questions 題目.jsonl --model-cutoff 模型截止日
python experiments/precheck_ab/ab_eval.py run     --dir 輸出 [--fake]
python experiments/precheck_ab/ab_eval.py seal    --dir 輸出
python experiments/precheck_ab/ab_eval.py score   --dir 輸出 --answers 答案.jsonl
```

規矩
- 題目的揭曉日必須晚於模型訓練截止日，否則剔除（模型可能記得答案）。
- 兩組吃同一份背景資料、不給搜尋工具；模型溫度 0；同一個解析規則；同一個 1%～99% 夾值。
- 封存後才准打開答案；封存後任何檔案被改，對帳直接作廢。
- 報告：命中數、Brier、對數分數（Metaculus 用的）、有效交卷率、B 減 A 的配對 95% 信賴區間。
- 多一個對照組「A 單純變保守」：把 A 往 50% 收到跟 B 一樣保守。B 贏不過它，就代表增益只是變保守。

判定（照順序）
1. B 有效交卷率比 A 低超過 2 個百分點 → 退回舊版
2. Brier 信賴區間跨過 0 → 不採用
3. 對數分數信賴區間跨過 0 → 不採用
4. 贏不過「A 單純變保守」→ 不採用
5. 以上都過 → 候選通過，下一批時序封存題再複驗一次才升級

離線測試：`python experiments/precheck_ab/test_ab_eval.py`（替身模型，不花錢、不連網）
