# 审计（audit）方案初稿 — 待实现

> 状态：**设计稿，未实现**。等 skillkeeper 主线任务收尾后，新开工作区按本文拆实现计划。
> 记录日期：2026-12-09

## 1. 要回答的问题

插件的自动提交功能是否正常工作：

1. 后台 review / curator 的改动有没有**漏提交**
2. 插件声称**已结算**的条目是否真的落进了仓库
3. 提交里有没有**混入无关文件**（并发会话之外的、手工的、越权的）
4. 有没有**越权提交**（`.usage.json`、`.curator_ledger.jsonl`、`.curator_state`、`blobs/`）
5. **前台改动**（`actor=agent`）是否被误提交
6. 重复提交 / 空提交

## 2. 关键事实：一次复盘 ≠ 一次提交

提交模型不是 1:1，这是方案设计的前提：

| 情形 | 结果 |
|---|---|
| 正常：一轮 review 改了几个文件 | 1 review → 1 commit（钩子路径，空闲 20s 判定） |
| 积压：多轮 review 未被及时结算（如钩子失效、网关重启） | N reviews → 1 commit（扫描兜底一次结清） |
| 多会话并发：A、B 两个会话同期都改了技能 | 一次提交里可能同时含两个会话的条目 |
| 零净变更：review 改了又改回去，或内容与 HEAD 相同 | 不产生提交 |
| 同一文件被连续改多次 | 只有**最后一次**的内容会被提交 |

提交信息里本来就写着 `ledger may include concurrent entries`。

## 3. 对账口径（已选：终态口径）

**用「终态」而不是「逐条」**：

- 逐条口径：每条 ledger 条目都必须找到一个对应提交 → 与第 2 节的真实现象冲突（改两次只提交一次、零净变更不提交、手工提交无条目）→ 大量假警报。**不采用。**
- 终态口径：对窗口内每个文件路径，取**最后一条** `actor=curator` 条目的 `after.sha256`，与 **HEAD 中该 blob 的 sha256** 比较：
  - 相等 → 已落地
  - 不等，且窗口之后没有更新条目 → 漏提交
  - 该条目 id 在 `state.settled_ids` 里却不等 → **账实不符**（最严重，插件以为做完了）
- 归属（"哪条提交干的"）单独用内容哈希反查：`after.sha256` 出现在哪个提交的树里。找不到不算错误，标 `inferred` / `unattributed`。

### 证据强度标注

| 标注 | 含义 |
|---|---|
| `exact` | 提交带 `Skillkeeper-Entries:` trailer，归属确定 |
| `inferred` | 靠内容哈希反查得到，可能一对多 |
| `unattributed` | 提交里的文件在账本中找不到来源 → 列"待人工确认"，**不判错** |

## 4. 检查项与判定

| # | 检查 | 判定 | 级别 |
|---|---|---|---|
| 1 | 漏提交 | 终态口径：最后条目 after ≠ HEAD blob | 🟠 |
| 2 | 已结算未落地 | 同上且 id ∈ `settled_ids` | 🔴 |
| 3 | 无法归属的文件 | 提交路径集合 − 窗口内条目引用的路径集合 | 🟠（提示级） |
| 4 | 越权文件 | 提交树含 `.usage.json` / `.curator_ledger.jsonl` / `.curator_state` / `.curator_backups/blobs/` | 🔴 |
| 5 | 前台改动被提交 | `actor=agent` 条目的 after.sha256 出现在插件提交里 | 🔴 |
| 6 | 重复/空提交 | 同一 after.sha256 出现在多个提交；提交树 == 父树 | 🟡 |

判定成本：24h 窗口通常 <10 个提交、<40 个文件，`git cat-file blob` + sha256 毫秒级。

## 5. 实现方案（混合 A+B）

### B：提交加 trailer（对未来精确）

```
chore(skills): background review — 7 patch (hermes-plugin-feature-development)

Auto-committed from .curator_ledger.jsonl (7 entries; ledger may include concurrent entries)

Skillkeeper-Entries: fd5d0b823148,2dbcaef4a712,…
Skillkeeper-Session: 20261208_170919_36a8bbd9
```

改动点：`skillkeeper/commit.py`（拼接 message）约 5 行；审计解析 20 行。历史提交没有 trailer，走 `inferred`。

### A：内容对账（对历史有效）

`audit.py`：读窗口条目 → `git log --since` → 每个提交 `diff-tree --name-status` → `cat-file blob` 取 sha256 → 建立 path/commit/entry 三向索引。约 300 行。

### 只读保证

审计**不得**写 state、不得提交、不得加锁；git 只允许 `log / ls-tree / cat-file / diff-tree / rev-parse`。

不做"自动补提交"：审计要能独立验证提交，自己修自己就失去意义。发现问题由用户确认后再触发提交。

## 6. 命令形态

```
/skillkeeper audit                       # 默认最近 24h
/skillkeeper audit --since 7d
/skillkeeper audit --from 2026-12-08 --to 2026-12-09 --json
```

正常输出一行：

```
✅ 账实相符 · 窗口 8h · 条目 12（curator 9 / agent 3）· 提交 4 · 全部落地
```

有异常时逐条列出：

```
🟠 漏提交 2 条 · hermes-plugin-feature-development/references/x.md（最后写入 23:48，仍在 worktree）
🔴 已结算未落地 1 条 · …（state 认为已结清，HEAD 无此内容）
🟠 无法归属 1 个文件 · …（同期无对应账本条目，可能是手工提交）
```

`--json` 供 cron 与人共读。

## 7. 定时审计

用 Hermes cron（不用插件内置线程：网关重启即丢、难观测）。

| 项 | 值 |
|---|---|
| 频率 | **每天 20:00** |
| 窗口 | `--since 26h`（比周期多 2h 重叠，防跨日漏检） |
| 成功时 | **会话静默**，只写审计日志 |
| 异常时 | 发到**当前会话**，兜底 `notify.force_chat` |
| 审计自身失败 | 必须显式告警（"审计运行失败"），不得静默当作通过 |
| 日志 | `<plugin-data>/audit/YYYY-MM-DD.json`（保留原始结论，供趋势/复盘） |

## 8. 待实现清单

- [ ] `skillkeeper/audit.py`（窗口解析、三向索引、6 类检查、文本/JSON 渲染）
- [ ] `commands.py` 接线 `audit` 子命令
- [ ] `commit.py` 加 trailer
- [ ] `cronjob_manage` 创建每天 20:00 的 job（安静模式 + 异常告警）
- [ ] 测试：漏提交 / 已结算未落地 / 越权文件 / 前台被提交 / 无法归属 / trailer 精确归属
- [ ] `PLUGIN.md`、`README.md` 补命令与语义说明
- [ ] 真机验证：手工制造一次"漏提交"（不发钩子）确认能被审计抓到

## 9. 风险

- 账本保留上限 5 MB（约 8–9 个月），超出窗口的历史无法审计 → 报告需标注有效覆盖范围。
- 内容哈希反查在"同一内容被多个提交包含"时给出一对多归属 → 标 `inferred`，不判错。
- 时间窗对齐：`ts` 是 UTC，commit 时间是本地 +08:00，比较前统一到 UTC。
