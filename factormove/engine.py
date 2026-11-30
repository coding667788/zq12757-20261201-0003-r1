"""factormove —— 第二认证要素迁移批准核验引擎。

纯标准库、纯内存、同步处理。由测试直接调用 :func:`factormove` 与
:func:`canonicalize`。所有输入均为普通 dict/list 构成的合成数据。

裁决模型概览（详见 README.md）：

* 两类离线回执按 (类别, 设备族) 收敛为一份规范回执；不同别名不产生新份额，
  规范回执的证据代际取同族各原始回执的最低代际。
* 继任者只能“接管”已退役签发者某一类回执的有效性，接管后代际不提升。
* 迁移生效需同时满足：两端组批准、两类不同类别各一份有效且满足代际下限的
  回执；带近期恢复标记的账号还需一份冷却已结束证明。
* 失败不消费任何回执；成功只可被同一 request_id 幂等重读。
* 同刻度竞争按账号限制等级降序、请求号升序裁决。
"""

from collections import defaultdict

MAX_ACCOUNTS = 6
MAX_RECEIPTS = 10
MAX_EVENTS = 12

APPROVED = "approved"
REJECTED = "rejected"


def canonicalize(receipts):
    """把原始离线回执按 (类别, 设备族) 收敛为规范回执。

    相同设备族即使签给不同别名也只算一份；证据代际取同族最小值（代际不提升）。

    返回:
        (canonicals, dedup_map)
        canonicals: {canonical_id: {category, device_family, generation, members}}
        dedup_map:  原始回执 id -> 规范回执 id
    """
    canonicals = {}
    dedup_map = {}
    for raw in receipts:
        cid = f"{raw['category']}|{raw['device_family']}"
        dedup_map[raw["id"]] = cid
        if cid not in canonicals:
            canonicals[cid] = {
                "id": cid,
                "category": raw["category"],
                "device_family": raw["device_family"],
                "generation": raw["generation"],
                "members": [raw["id"]],
            }
        else:
            item = canonicals[cid]
            item["generation"] = min(item["generation"], raw["generation"])
            item["members"].append(raw["id"])
    for item in canonicals.values():
        item["members"].sort()
    return canonicals, dedup_map


def factormove(case):
    """对一个迁移核验案例做完整重放，返回裁决报告。

    返回 dict：
        decisions        每个请求一份裁决（按请求号排列）
        consumed         实际消耗的规范回执列表（成功时间顺序）
        dedup_map        原始回执 id -> 规范回执 id（别名收敛映射）
        first_missing    request_id -> 首个缺项描述（通过者为 None）
        idempotent_reads request_id -> 幂等重读发生时的请求号列表
        evidence_version 重放结束时的证据版本
    """
    _validate_limits(case)
    groups = {g["id"]: g for g in case["groups"]}
    factors = {f["id"]: f for f in case["factors"]}
    accounts = {a["id"]: a for a in case["accounts"]}
    successions = case.get("successions", [])
    approvals = case.get("approvals", [])
    cooldown_proofs = case.get("cooldown_proofs", [])
    events = case["events"]

    canonicals, dedup_map = canonicalize(case["receipts"])

    # 继任关系索引：退役签发者 -> {类别: 继任者}
    succession_idx = defaultdict(dict)
    for suc in successions:
        succession_idx[suc["issuer_id"]][suc["category"]] = suc["successor_id"]

    # 签发者状态（active 或缺席视为在岗；retired 为退役）。
    issuer_status = {i["id"]: i.get("status", "active") for i in case.get("issuers", [])}

    # 组代际下限：每个组对每个类别各设下限，迁移两端取较高者。
    floors = {}
    for category in case["categories"]:
        old_floor = _group_floor(groups, factors, case, "old_factor", category)
        new_floor = _group_floor(groups, factors, case, "new_factor", category)
        floors[category] = max(old_floor, new_floor)

    # 原始回执生命周期状态。
    issued = set()          # 已签发且未被撤销的原始回执
    revoked = set()         # 已撤销的原始回执
    consumed = set()        # 已被成功迁移消费的规范回执
    evidence_version = 0

    # 预计算每个刻度结束时的累计证据版本，供审批记录快照核对。
    all_ticks = sorted({ev["tick"] for ev in events})
    tick_versions = {}
    ver = 0
    for tick in all_ticks:
        ver += sum(1 for ev in events if ev["tick"] == tick and ev["type"] in ("issue", "revoke"))
        tick_versions[tick] = ver

    def version_at(tick):
        """截至给定刻度（含）的证据版本；早于首个刻度则为 0。"""
        current = 0
        for t in all_ticks:
            if t <= tick:
                current = tick_versions[t]
            else:
                break
        return current

    # 审批记录必须携带其刻度读取到的证据版本（审核历史按该版本判定）。
    known_factors = {f["id"] for f in case["factors"]}
    known_accounts = {a["id"] for a in case["accounts"]}
    for ap in approvals:
        if ap["account_id"] not in known_accounts or ap["factor"] not in known_factors:
            raise ValueError(f"审批记录引用未知账号/要素: {ap!r}")
        expected = version_at(ap["tick"])
        if ap["evidence_version"] != expected:
            raise ValueError(
                f"审批 {ap['account_id']}/{ap['factor']} 记录的证据版本 "
                f"{ap['evidence_version']} 与刻度 {ap['tick']} 实际版本 "
                f"{expected} 不一致"
            )

    approval_idx = {(ap["account_id"], ap["factor"]): ap for ap in approvals}
    cooldown_idx = {p["account_id"]: p for p in cooldown_proofs}

    # 请求号按事件流次序分配（含幂等重读，重读不参与竞争但占号）。
    # 仅在内部映射记录序号，不向输入事件 dict 写入任何键。
    request_no = {}
    seq_of_event = {}
    no = 0
    for ev in events:
        if ev["type"] == "transfer":
            no += 1
            request_no.setdefault(ev["request_id"], no)
            seq_of_event[id(ev)] = no

    verdicts = {}          # request_id -> 裁决（冻结）
    read_log = defaultdict(list)
    consumed_log = []      # (请求号, canonical_id)

    for tick in sorted({ev["tick"] for ev in events}):
        tick_events = [ev for ev in events if ev["tick"] == tick]

        # 同刻度先结算证据事件（签发/撤销），再裁决转移。
        for ev in tick_events:
            if ev["type"] == "issue":
                _check_receipt_ref(ev["receipt_id"], case["receipts"], ev)
                if ev["receipt_id"] in issued or ev["receipt_id"] in revoked:
                    raise ValueError(f"事件 {ev.get('id')!r}: 回执重复签发")
                issued.add(ev["receipt_id"])
                evidence_version += 1
            elif ev["type"] == "revoke":
                _check_receipt_ref(ev["receipt_id"], case["receipts"], ev)
                if ev["receipt_id"] not in issued:
                    raise ValueError(f"事件 {ev.get('id')!r}: 撤销未签发的回执")
                issued.discard(ev["receipt_id"])
                revoked.add(ev["receipt_id"])
                evidence_version += 1

        fresh, rereads = [], []
        for ev in tick_events:
            if ev["type"] != "transfer":
                continue
            _validate_transfer(ev, accounts, factors, case)
            if ev["request_id"] in verdicts:
                rereads.append(ev)
            else:
                fresh.append(ev)

        # 幂等重读：同一 request_id 只能取回原裁决，不重新竞争、不重复消费。
        for ev in rereads:
            read_log[ev["request_id"]].append(seq_of_event[id(ev)])

        # 同刻度新请求：高限制等级优先，同级按请求号次序。
        fresh.sort(key=lambda e: (-accounts[e["account_id"]]["restriction_level"],
                                  seq_of_event[id(e)]))
        for ev in fresh:
            ev_seq = seq_of_event[id(ev)]
            verdict = _adjudicate(
                ev, ev_seq, accounts, factors, groups, approval_idx, cooldown_idx,
                canonicals, case["receipts"], issued, revoked, consumed,
                succession_idx, issuer_status, floors, evidence_version,
            )
            verdicts[ev["request_id"]] = verdict
            if verdict["decision"] == APPROVED:
                for cid in verdict["consumed"]:
                    consumed.add(cid)
                    consumed_log.append((ev_seq, cid))

    decisions = [verdicts[k] for k in sorted(verdicts, key=lambda k: verdicts[k]["request_no"])]
    for verdict in decisions:
        verdict["idempotent_reads"] = read_log.get(verdict["request_id"], [])

    return {
        "decisions": decisions,
        "consumed": [cid for _, cid in sorted(consumed_log)],
        "dedup_map": dict(sorted(dedup_map.items())),
        "first_missing": {v["request_id"]: v["first_missing"] for v in decisions},
        "idempotent_reads": {k: read_log[k] for k in sorted(read_log)},
        "evidence_version": evidence_version,
        "categories": list(case["categories"]),
        "restriction_levels": {a["id"]: a["restriction_level"] for a in case["accounts"]},
    }


# --------------------------------------------------------------------------- #
# 单条转移请求裁决
# --------------------------------------------------------------------------- #

def _adjudicate(ev, ev_seq, accounts, factors, groups, approval_idx, cooldown_idx,
                canonicals, raw_receipts, issued, revoked, consumed,
                succession_idx, issuer_status, floors, evidence_version):
    account = accounts[ev["account_id"]]
    tick = ev["tick"]
    cat_a, cat_b = sorted(ev["categories"])
    missing = None
    approval_evidence = {}

    # 1) 两端组批准均须存在（旧要素端先于新要素端）。
    for side, factor_key in (("old", "old_factor"), ("new", "new_factor")):
        factor_id = ev[factor_key]
        ap = approval_idx.get((ev["account_id"], factor_id))
        kind = f"approval_{side}"
        if ap is None:
            missing = _miss(kind, tick, factor=factor_id,
                            group=factors[factor_id]["group"])
            break
        if ap["tick"] > tick:
            missing = _miss(kind, tick, factor=factor_id,
                            group=factors[factor_id]["group"],
                            detail="approval_not_yet_effective",
                            approval_tick=ap["tick"])
            break
        approval_evidence[factor_id] = ap["evidence_version"]
    if missing is None:
        # 2) 近期恢复标记账号：须有冷却结束证明，且在本刻度已经结束。
        if account.get("recovery_flag"):
            proof = cooldown_idx.get(ev["account_id"])
            if proof is None:
                missing = _miss("cooldown", tick, detail="no_cooldown_proof")
            elif proof["ends_at"] > tick:
                missing = _miss("cooldown", tick, detail="cooldown_not_ended",
                                ends_at=proof["ends_at"])

    picked = []
    if missing is None:
        # 3) 两种不同类别各一份回执；类别 A 先检查，首个缺项即停。
        for idx, category in enumerate((cat_a, cat_b)):
            kind = "receipt_a" if idx == 0 else "receipt_b"
            cid, reason = _pick_receipt(
                category, canonicals, raw_receipts, issued, revoked, consumed,
                succession_idx, issuer_status, floors[category],
            )
            if cid is None:
                missing = _miss(kind, tick, category=category,
                                required_floor=floors[category], **reason)
                break
            picked.append(cid)

    approved = missing is None
    return {
        "request_id": ev["request_id"],
        "request_no": ev_seq,
        "account_id": ev["account_id"],
        "old_factor": ev["old_factor"],
        "new_factor": ev["new_factor"],
        "tick": tick,
        "decision": APPROVED if approved else REJECTED,
        "consumed": sorted(picked) if approved else [],
        "first_missing": missing,
        "evidence_version": evidence_version,          # 裁决时刻读取的证据版本
        "approval_evidence": approval_evidence,        # 审批读取的证据版本快照
    }


def _pick_receipt(category, canonicals, raw_receipts, issued, revoked, consumed,
                  succession_idx, issuer_status, floor):
    """在某类别中选择一份可用规范回执。

    选择规则：代际高者优先，同代际按规范 id 升序。
    返回 (canonical_id, None) 或 (None, 首个缺项原因 dict)。
    """
    raw_idx = {r["id"]: r for r in raw_receipts}
    eligible = []
    first_reason = None
    for cid in sorted(k for k in canonicals if canonicals[k]["category"] == category):
        canonical = canonicals[cid]
        reason = _canonical_unavailable_reason(
            canonical, raw_idx, issued, revoked, consumed,
            succession_idx, issuer_status, floor,
        )
        if reason is None:
            eligible.append(canonical)
        elif first_reason is None:
            first_reason = reason
    if not eligible:
        return None, first_reason or {"reason": "no_receipt"}
    # 代际高者优先；同代际按规范 id 升序，保证选择确定。
    eligible.sort(key=lambda c: (-c["generation"], c["id"]))
    return eligible[0]["id"], None


def _canonical_unavailable_reason(canonical, raw_idx, issued, revoked, consumed,
                                  succession_idx, issuer_status, floor):
    """按固定优先级返回规范回执不可用原因；可用时返回 None。"""
    cid = canonical["id"]
    live_members = [m for m in canonical["members"] if m in issued]
    if not live_members:
        if any(m in revoked for m in canonical["members"]):
            return {"reason": "revoked", "canonical_id": cid}
        return {"reason": "no_receipt", "canonical_id": cid}
    if cid in consumed:
        return {"reason": "consumed", "canonical_id": cid}
    for member in live_members:
        issuer_id = raw_idx[member]["issuer_id"]
        if not _issuer_valid(issuer_id, canonical["category"], issuer_status, succession_idx):
            return {"reason": "issuer_retired", "canonical_id": cid,
                    "issuer_id": issuer_id}
    if canonical["generation"] < floor:
        return {"reason": "generation_below_floor", "canonical_id": cid,
                "generation": canonical["generation"], "floor": floor}
    return None


def _issuer_valid(issuer_id, category, issuer_status, succession_idx):
    """在岗签发者有效；退役者仅在该类别存在继任接管时保持有效（代际不提升）。"""
    if issuer_status.get(issuer_id, "active") == "active":
        return True
    return category in succession_idx.get(issuer_id, {})


# --------------------------------------------------------------------------- #
# 辅助与校验
# --------------------------------------------------------------------------- #

def _group_floor(groups, factors, case, factor_key, category):
    factor_id = case[factor_key]
    if factor_id not in factors:
        raise ValueError(f"未知要素代号 {factor_id!r}")
    group = groups[factors[factor_id]["group"]]
    return group.get("gen_floor", {}).get(category, 1)


def _miss(kind, tick, **detail):
    out = {"kind": kind, "tick": tick}
    out.update(detail)
    return out


def _check_receipt_ref(receipt_id, receipts, ev):
    if not any(r["id"] == receipt_id for r in receipts):
        raise ValueError(f"事件 {ev.get('id')!r}: 引用未知回执 {receipt_id!r}")


def _validate_transfer(ev, accounts, factors, case):
    if ev["account_id"] not in accounts:
        raise ValueError(f"事件 {ev.get('id')!r}: 未知账号 {ev['account_id']!r}")
    for key in ("old_factor", "new_factor"):
        if ev[key] not in factors:
            raise ValueError(f"事件 {ev.get('id')!r}: 未知要素 {ev[key]!r}")
    if ev["old_factor"] == ev["new_factor"]:
        raise ValueError(f"事件 {ev.get('id')!r}: 新旧要素不得相同")
    if factors[ev["old_factor"]]["group"] == factors[ev["new_factor"]]["group"]:
        raise ValueError(f"事件 {ev.get('id')!r}: 两端组必须不同")
    cats = ev.get("categories", case["categories"])
    if len(set(cats)) != 2 or set(cats) != set(case["categories"]):
        raise ValueError(f"事件 {ev.get('id')!r}: 必须恰好声明两种不同类别")


def _validate_limits(case):
    if len(case["accounts"]) > MAX_ACCOUNTS:
        raise ValueError(f"账户数 {len(case['accounts'])} 超过上限 {MAX_ACCOUNTS}")
    if len(case["receipts"]) > MAX_RECEIPTS:
        raise ValueError(f"回执数 {len(case['receipts'])} 超过上限 {MAX_RECEIPTS}")
    if len(case["events"]) > MAX_EVENTS:
        raise ValueError(f"事件数 {len(case['events'])} 超过上限 {MAX_EVENTS}")
    required = ("groups", "factors", "accounts", "receipts", "events", "categories",
                "old_factor", "new_factor")
    for key in required:
        if key not in case:
            raise ValueError(f"案例缺少必填字段 {key!r}")
    if len(set(case["categories"])) != 2:
        raise ValueError("categories 必须恰好包含两种不同类别")
    seen_event_ids = set()
    for ev in case["events"]:
        if ev["type"] not in ("issue", "revoke", "transfer"):
            raise ValueError(f"未知事件类型 {ev['type']!r}")
        # 幂等重读刻意复用 request_id，事件 id 仅在显式提供时要求唯一。
        if "id" in ev:
            if ev["id"] in seen_event_ids:
                raise ValueError(f"事件 id 重复: {ev['id']!r}")
            seen_event_ids.add(ev["id"])
