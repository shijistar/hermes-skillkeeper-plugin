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

## 2. 关键事实：一次复盘 ≠ 一条账 ≠ 一次提交（实测）

数据来源：本机账本 2176 条，按「同会话 + 15 分钟无写入」切分出 **304 个 review run**。

| 实测 | 数值 |
|---|---|
| 单 review 的账本条数 | 中位 5，最大 25 |
| 同一文件在一个 review 内被写 ≥2 次的 run | **272 / 304（89%）** |
| 单文件最多被同一 review 写入 | 14 次 |
| 出现「改完又改回」（A→B→A）的路径 | 176 |
| 出现「同一内容重复写入」的 run | 39 / 304 |

结论：

1. **记账粒度是「每次写一条」**：`skill_manage` 每 patch 一次就追加一条，`after` 是那一刻的内容哈希。
2. **提交粒度是「每次结算一条」**：结算时把窗口内所有条目合并成一次提交，树里只有**最终内容**。
3. 所以中间态条目**天生没有自己的提交**——这不是异常，是设计。任何"一条账本必须对应一个提交"的口径都会把 89% 的 review 判成有问题。
4. review 确实会改完再改回（176 个路径），净变更为零时**不产生提交**，条目仍然留在账本里。

## 3. 提交来源分三类（否则必误报）

仓库里同时存在插件提交和前台 agent 提交（实测最近 60 条里有 7 条插件提交，其余是 `docs(soul-audit)`、`refactor(soul-audit)` 等前台提交）。审计必须先归类：

| 来源 | 识别方式 | 判定 |
|---|---|---|
| 插件提交 | trailer `Skillkeeper-Entries:`（新提交）；旧提交按消息前缀 `chore(skills): background review —` / curator 前缀 | 逐条对账 |
| 前台 agent 提交 | 提交内容与某条 `actor=agent` 条目的 `after.sha256` 匹配 | 合法，**不报** |
| 无法归类 | 两边都匹配不上 | 提示「待人工确认」，不判错 |

## 4. 对账口径（终态 + 链式）

**终态**：对窗口内每个路径，取最后一条 `actor=curator` 条目的 `after.sha256`，与 **HEAD 中该 blob 的 sha256** 比较：

- 相等 → 已落地
- 不等，且窗口后无更新条目 → 漏提交
- 该条目 id ∈ `state.settled_ids` 却不等 → **账实不符**（最严重）

**链式**：中间态不要求提交，但要求账本自洽 —— 同一路径上，第 N 条的 `after` 应等于第 N+1 条的 `before`。

- 实测：2650 条能对上，71 条断裂（**97.4% 自洽**）。
- 断裂含义：有写入没记账（绕过 `skill_manage` 的直接文件写、归档/恢复等）。
- 断裂判**提示级**，不判错；已知误报类：archive/restore、`.archive` 下的内容搬移。

### 证据强度标注

| 标注 | 含义 |
|---|---|
| `exact` | 提交带 `Skillkeeper-Entries:` trailer，归属确定 |
| `inferred` | 内容哈希反查得到，可能一对多 |
| `unattributed` | 提交里的文件在账本中找不到来源 → 列「待人工确认」，**不判错** |

## 5. 检查项与判定

| # | 检查 | 判定 | 级别 |
|---|---|---|---|
| 1 | 漏提交 | 终态口径：最后条目 after ≠ HEAD blob | 🟠 |
| 2 | 已结算未落地 | 同上且 id ∈ `settled_ids` | 🔴 |
| 3 | 无法归属的文件 | 提交路径集合 − 窗口内条目引用的路径集合 | 🟠（提示级） |
| 4 | 越权文件 | 提交树含 `.usage.json` / `.curator_ledger.jsonl` / `.curator_state` / `.curator_backups/blobs/` | 🔴 |
| 5 | 前台改动被提交 | `actor=agent` 条目的 after.sha256 出现在插件提交里 | 🔴 |
| 6 | 重复/空提交 | 同一 after.sha256 出现在多个提交；提交树 == 父树 | 🟡 |
| 7 | 账本链断裂 | 同路径第 N 条 after ≠ 第 N+1 条 before | 🟠（提示级） |

判定成本：24h 窗口通常 <10 个提交、<40 个文件，`git cat-file blob` + sha256 毫秒级。

## 6. trailer 让对账从「推断」变成「核对」

### 6.1 格式

每个自动提交追加重复键（`git interpret-trailers --parse` 可直接读）：

```
chore(skills): background review — 7 patch (hermes-plugin-feature-development)

Auto-committed from .curator_ledger.jsonl (7 entries).

Skillkeeper-Entry: fd5d0b823148
Skillkeeper-Entry: 2dbcaef4a712
Skillkeeper-Entry: 9c1f0a7d33e1
Skillkeeper-Session: 20261208_170919_36a8bbd9
```

选重复键而不是一行逗号分隔：条目数可能到 25，重复键不会撑爆一行，也便于 `interpret-trailers` 解析。

### 6.2 trailer 提交的核对算法

对每个带 trailer 的提交 C（父提交 P）：

1. **条目存在**：每个 id 必须在账本里找得到。缺失 → 🔴（篡改/写错）。
2. **内容一致**：对 trailer 里每条目的 `after[].path`，取**该路径在 trailer 列表中的最后一条**的 `after.sha256`，与 `git cat-file blob C:path` 的 sha256 比较。不等 → 🔴（提交内容 ≠ 账本说的内容）。
3. **前像一致**：条目的 `before.sha256` 应与 `P:path` 的 blob 一致；不一致说明父提交不是它以为的基础 → 🟠（可能被 rebase/手工改动）。
4. **无夹带**：C 的变更路径集合必须等于 trailer 条目引用的路径集合。多出来的路径 → 🔴（混入无关修改）。
5. **已结算**：trailer 里所有 id 必须出现在 `state.settled_ids`。缺失 → 🟠（提交了但没记账结清）。
6. **归属确定**：这条提交的归属标注为 `exact`。

### 6.3 三类提交，审计范围不同

| 类别 | 识别 | 是否对账 |
|---|---|---|
| 插件提交（新） | 有 `Skillkeeper-Entry:` trailer | ✅ 全部 6 项核对 |
| 插件提交（历史） | 无 trailer，消息前缀 `chore(skills): background review —` | ✅ 但标注 `inferred`，只做终态对账 |
| 前台 agent 提交 | 内容匹配 `actor=agent` 条目 | ❌ 不对账（合法） |
| 无法归类 | 两边都不匹配 | ❌ 不对账，仅计数 |

**一个必须保留的例外**：如果某条提交的消息前缀像插件提交、却**没有 trailer**，说明插件在用旧版本或 trailer 写入失败 —— 这是"插件自身坏了"的信号，必须报一次（🟠，同前缀只报一条，不逐条刷屏）。否则插件坏掉后审计会集体"看不见"，正是不该发生的事。

## 7. 实现方案（混合 A+B）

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

## 8. 命令形态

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

## 9. 定时审计

用 Hermes cron（不用插件内置线程：网关重启即丢、难观测）。

| 项 | 值 |
|---|---|
| 频率 | **每天 20:00** |
| 窗口 | `--since 26h`（比周期多 2h 重叠，防跨日漏检） |
| 成功时 | **会话静默**，只写审计日志 |
| 异常时 | 发到**当前会话**，兜底 `notify.force_chat` |
| 审计自身失败 | 必须显式告警（"审计运行失败"），不得静默当作通过 |
| 日志 | `<plugin-data>/audit/YYYY-MM-DD.json`（保留原始结论，供趋势/复盘） |

## 10. 待实现清单

- [ ] `skillkeeper/audit.py`（窗口解析、三向索引、6 类检查、文本/JSON 渲染）
- [ ] `commands.py` 接线 `audit` 子命令
- [ ] `commit.py` 加 trailer
- [ ] `cronjob_manage` 创建每天 20:00 的 job（安静模式 + 异常告警）
- [ ] 测试：漏提交 / 已结算未落地 / 越权文件 / 前台被提交 / 无法归属 / trailer 精确归属
- [ ] `PLUGIN.md`、`README.md` 补命令与语义说明
- [ ] 真机验证：手工制造一次"漏提交"（不发钩子）确认能被审计抓到

## 11. 风险

- 账本保留上限 5 MB（约 8–9 个月），超出窗口的历史无法审计 → 报告需标注有效覆盖范围。
- 内容哈希反查在"同一内容被多个提交包含"时给出一对多归属 → 标 `inferred`，不判错。
- 时间窗对齐：`ts` 是 UTC，commit 时间是本地 +08:00，比较前统一到 UTC。
