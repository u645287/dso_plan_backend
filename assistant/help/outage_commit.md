---
title: Commit、捨棄變更與更新分支
path: /power/outage
permission: power.outage.view
keywords: commit 提交 存版本 捨棄 放棄變更 更新 behind 分支已有新版本 BRANCH_MOVED 不符規則
---
- Commit：排程作業頁上方按「Commit（變更數）」，填寫調整說明後送出，會在目前分支留下一個完整快照版本。
- 有紅框不符規則的方塊、或還有未處理的衝突時，不能 Commit，請先依頁面下方清單修正。
- 捨棄變更：按「捨棄變更」，工作區回到該分支最近一次 Commit，無法復原。
- 若出現「分支已有人提交新版本」，先按「更新（合併最新版本）」把別人的變更合進來，再 Commit。
- 在 main 上直接 Commit 需要核定權限（power.outage.approve）；沒有核定權限請在自己的分支作業。
