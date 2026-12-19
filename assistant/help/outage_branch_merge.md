---
title: 建立分支與合併
path: /power/outage
permission: power.outage.view
keywords: 分支 branch 新分支 切換分支 合併 merge 衝突 conflict 合併到 main 核定
---
- 建立分支：排程作業頁按「新分支」，輸入名稱（例如 王小明-方案A），建立後自動切換過去。工作區有未 Commit 的變更時要先 Commit 或捨棄。
- 切換分支：上方「分支」下拉選單選擇。
- 合併：切到要接收變更的分支，按「合併…」選來源分支。
  - 只有來源有新版本時直接快轉。
  - 兩邊都有新版本時，合併結果先放進工作區，確認後再 Commit。
  - 同一方塊兩邊改得不同、或合併後同機組方塊重疊，會跳出衝突視窗，逐項選擇保留哪一邊。
- 合併到 main 需要 power.outage.approve（核定）權限。沒有的話請把分支名稱告訴核定者，由他合併。
