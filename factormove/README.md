# factormove —— 第二认证要素迁移批准核验

纯 Python 3.12 标准库实现。单前台进程、同步处理自建合成内存数据；无网络、
无并行、无子进程、无后台任务、无临时文件、无系统权限变更。测试直接调用函数。

## 1. 文件

| 文件 | 作用 |
|---|---|
| `engine.py` | 核验引擎：`factormove(case)` 与 `canonicalize(receipts)` |
| `fixtures.py` | 6 组合成内存夹具（均满足 6 账户 / 10 回执 / 12 事件上限） |
| `test_engine.py` | 30 个 unittest，含一个独立参考预言机逐件交叉核对 |
| `demo.py` | 同步重放全部夹具并打印裁决报告 |

运行：

```powershell
python -I factormove/test_engine.py     # 直接运行（推荐，适配 -I 内嵌运行时）
python -m unittest -v factormove.test_engine   # 常规 -m 形式
python -I factormove/demo.py            # 演示
```

## 2. 输入字段（case）

| 字段 | 含义 |
|---|---|
| `categories` | 恰好两种回执类别，夹具中为 `("A","B")` |
| `old_factor` / `new_factor` | 旧、新认证要素代号（必须分属两个不同组） |
| `groups[]` | 组管理规则；`gen_floor: {类别: 代际下限}`（缺省下限为 1） |
| `factors[]` | 要素代号 `id` 与所属组 `group` |
| `accounts[]` | `id`、`aliases`（别名）、`restriction_level`（越大限制等级越高）、`recovery_flag`（近期恢复标记） |
| `issuers[]` | 签发者 `id` 与 `status`：`active` / `retired`（缺席按在岗） |
| `successions[]` | 继任关系 `(issuer_id, category, successor_id)`：仅对该类回执接管有效性 |
| `receipts[]` | 离线回执：`id, category, device_family, alias, generation, issuer_id` |
| `approvals[]` | 组批准：`(account_id, factor, tick, evidence_version)` |
| `cooldown_proofs[]` | 冷却结束证明：`(account_id, ends_at)`，仅恢复标记账号需要 |
| `events[]` | 整数刻度事件：`issue` / `revoke`（引用回执）或 `transfer`（转移请求） |

转移事件字段：`request_id, account_id, old_factor, new_factor, categories, tick`。
同一 `request_id` 再次出现即幂等重读；事件 `id` 仅作审计标签，必须唯一。

## 3. 裁决规则

### 3.1 回执去重（别名收敛）

* 规范回执 id = `"<类别>|<设备族>"`。相同设备族签给不同别名只算一份。
* 同族合并后证据代际取**最小值**——任何收敛、继任都不允许提升代际。
* 输出 `dedup_map`：每个原始回执 id 指向其规范回执 id。

### 3.2 签发者退役与继任

* 在岗签发者的在签回执有效。
* 退役签发者的回执，仅当 `successions` 中存在该 `(签发者, 类别)` 的继任
  接管时保持有效；接管不改变代际。
* 无继任的类别，其回执按 `issuer_retired` 判缺。

### 3.3 迁移生效条件（按顺序检查，首个缺项即停）

1. `approval_old`：旧要素所属组在本刻度或之前批准；
2. `approval_new`：新要素所属组在本刻度或之前批准
   （批准刻度晚于请求刻度记 `approval_not_yet_effective`）；
3. `cooldown`：仅 `recovery_flag=True` 的账号需要；无证明记
   `no_cooldown_proof`，`ends_at > tick` 记 `cooldown_not_ended`
   （`ends_at == tick` 视为冷却恰在本刻度结束，放行）；
4. `receipt_a`、`receipt_b`：两种**不同类别**各一份有效规范回执，且
   代际不低于两端组下限的较高者。回执不可用原因包括 `no_receipt`（未签发）、
   `revoked`（已撤销）、`consumed`（一次性回执已被占用）、`issuer_retired`、
   `generation_below_floor`。

### 3.4 证据版本与历史审核

* 每次 `issue` / `revoke` 使证据版本 +1；同刻度先结算证据事件再裁决转移。
* 每条审批记录必须携带其刻度读取到的 `evidence_version`，引擎在重放前校验
  其与截至该刻度的累计版本一致，不一致直接报错。
* 裁决冻结其读取时刻的证据版本；之后的撤销、重放都不改写历史裁决。

### 3.5 幂等与一次性消费

* 转移失败**不消费**任何回执。
* 成功后规范回执进入 `consumed`，全流程不可再被任何请求使用。
* 同一 `request_id` 的后续出现只返回原裁决（记录在 `idempotent_reads`），
  不重新竞争、不重复消费；换新 `request_id` 则视为新请求重新竞争。

### 3.6 同刻度仲裁

同一刻度上的**新请求**按 `(restriction_level 降序, 请求号升序)` 逐条裁决，
先成功者占用共享的一次性回执；请求号按事件流次序分配（重读占号但不参赛）。

### 3.7 回执选择

同类别多份可用规范回执时：代际高者优先，同代际按规范 id 升序，保证结果确定。

## 4. 输出报告（factormove 返回 dict）

| 字段 | 内容 |
|---|---|
| `decisions` | 每请求一份裁决：`request_id/request_no/account_id/tick/decision/consumed/first_missing/evidence_version/approval_evidence/idempotent_reads` |
| `consumed` | 实际消耗的规范回执 id 列表（按成功时间排序，每份至多一次） |
| `dedup_map` | 原始回执 id → 规范回执 id |
| `first_missing` | request_id → 首个缺项描述；通过者为 `None` |
| `idempotent_reads` | request_id → 各次重读发生时的请求号列表 |
| `evidence_version` | 重放结束时的证据版本 |
| `restriction_levels` / `categories` | 回显仲裁所需的等级与类别视图 |

## 5. 夹具覆盖矩阵

| 夹具 | 覆盖点 |
|---|---|
| A `alias-cooldown-revoke` | 别名收敛取低代际、冷却端点（`ends_at==tick` 放行 / 未结束拒绝）、撤销后同一请求幂等重读裁决冻结 |
| B `arbitration-release` | 高限制等级优先、失败不消费即释放、共享一次性回执竞争（`consumed` 缺项） |
| B2 `tie-break-request-no` | 同等级按请求号次序破平局 |
| C1 `retired-no-succession` | 退役且无继任 → `issuer_retired`，重试仍不消费 |
| C2 `succession-no-promotion` | 继任接管有效但代际不提升 → `generation_below_floor` |
| D `first-missing-order` | 缺项顺序、未生效批准、未签发回执 |

## 6. 上限与防护

账户 > 6、回执 > 10、事件 > 12、未知引用、重复签发、撤销未签发回执、
审批证据版本不符、两端同组、类别数不为 2 等均抛 `ValueError`。夹具与测试
不构造放大压测数据。
