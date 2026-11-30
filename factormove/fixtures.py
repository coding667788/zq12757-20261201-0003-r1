"""factormove 合成内存夹具。

每个案例均为普通 dict/list，不接触文件、网络或系统资源。
所有案例均满足题面上限：账户 <= 6、回执 <= 10、事件 <= 12。
"""

CATEGORIES = ("A", "B")


def _base_groups(floor_b_new=1):
    return [
        {"id": "g-old", "name": "旧要素组", "gen_floor": {"A": 1, "B": 1}},
        {"id": "g-new", "name": "新要素组", "gen_floor": {"A": 1, "B": floor_b_new}},
    ]


def _base_factors():
    return [
        {"id": "f-old", "group": "g-old"},
        {"id": "f-new", "group": "g-new"},
    ]


def _transfer(qid, seq_tick, account_id, tick, event_id=None):
    return {
        "id": event_id or f"ev-{qid}-{seq_tick}",
        "type": "transfer",
        "request_id": qid,
        "account_id": account_id,
        "old_factor": "f-old",
        "new_factor": "f-new",
        "categories": list(CATEGORIES),
        "tick": tick,
    }


# --------------------------------------------------------------------------- #
# 夹具 A：别名收敛、冷却端点、撤销后幂等重读、代际不提升（合并取低代际）
# --------------------------------------------------------------------------- #

def case_alias_cooldown_revoke():
    return {
        "id": "A-alias-cooldown-revoke",
        "categories": list(CATEGORIES),
        "old_factor": "f-old",
        "new_factor": "f-new",
        "groups": _base_groups(),
        "factors": _base_factors(),
        "accounts": [
            {"id": "acc-1", "aliases": ["a1", "a1b"], "restriction_level": 3,
             "recovery_flag": True},
            {"id": "acc-2", "aliases": ["a2"], "restriction_level": 2,
             "recovery_flag": False},
            {"id": "acc-3", "aliases": ["a3"], "restriction_level": 1,
             "recovery_flag": True},
            {"id": "acc-4", "aliases": ["a4"], "restriction_level": 1,
             "recovery_flag": False},
        ],
        "issuers": [{"id": "iss-1", "status": "active"}],
        "successions": [],
        "receipts": [
            {"id": "r-a1", "category": "A", "device_family": "fam-x",
             "alias": "a1", "generation": 2, "issuer_id": "iss-1"},
            {"id": "r-a2", "category": "A", "device_family": "fam-x",
             "alias": "a1b", "generation": 1, "issuer_id": "iss-1"},
            {"id": "r-b1", "category": "B", "device_family": "fam-y",
             "alias": "a2", "generation": 1, "issuer_id": "iss-1"},
            {"id": "r-b2", "category": "B", "device_family": "fam-z",
             "alias": "a3", "generation": 1, "issuer_id": "iss-1"},
            {"id": "r-b3", "category": "B", "device_family": "fam-w",
             "alias": "a4", "generation": 1, "issuer_id": "iss-1"},
            {"id": "r-a3", "category": "A", "device_family": "fam-q",
             "alias": "a5", "generation": 1, "issuer_id": "iss-1"},
        ],
        "approvals": [
            {"account_id": "acc-1", "factor": "f-old", "tick": 1, "evidence_version": 2},
            {"account_id": "acc-1", "factor": "f-new", "tick": 1, "evidence_version": 2},
            {"account_id": "acc-2", "factor": "f-old", "tick": 1, "evidence_version": 2},
            {"account_id": "acc-2", "factor": "f-new", "tick": 1, "evidence_version": 2},
            {"account_id": "acc-3", "factor": "f-old", "tick": 4, "evidence_version": 6},
            {"account_id": "acc-3", "factor": "f-new", "tick": 4, "evidence_version": 6},
            # acc-4 只有旧端批准，用于精确暴露首个缺项 approval_new。
            {"account_id": "acc-4", "factor": "f-old", "tick": 1, "evidence_version": 2},
        ],
        "cooldown_proofs": [
            {"account_id": "acc-1", "ends_at": 3},   # 恰好在请求刻度结束
            {"account_id": "acc-3", "ends_at": 9},   # 请求时仍未结束
        ],
        "events": [
            {"id": "e01", "type": "issue", "receipt_id": "r-a1", "tick": 1},
            {"id": "e02", "type": "issue", "receipt_id": "r-a2", "tick": 1},
            {"id": "e03", "type": "issue", "receipt_id": "r-b1", "tick": 2},
            {"id": "e04", "type": "issue", "receipt_id": "r-b2", "tick": 2},
            _transfer("q1", 3, "acc-1", 3),
            {"id": "e05", "type": "issue", "receipt_id": "r-b3", "tick": 4},
            {"id": "e07", "type": "issue", "receipt_id": "r-a3", "tick": 4},
            _transfer("q2", 5, "acc-3", 5),
            _transfer("q3", 6, "acc-2", 6),
            _transfer("q4", 7, "acc-4", 7),
            {"id": "e11", "type": "revoke", "receipt_id": "r-a3", "tick": 8},
            _transfer("q1", 9, "acc-1", 9, event_id="ev-q1-reread"),
        ],
    }


# --------------------------------------------------------------------------- #
# 夹具 B：同刻度仲裁（高限制等级优先）+ 失败释放 + 一次性回执竞争
# --------------------------------------------------------------------------- #

def case_arbitration_release():
    return {
        "id": "B-arbitration-release",
        "categories": list(CATEGORIES),
        "old_factor": "f-old",
        "new_factor": "f-new",
        "groups": _base_groups(),
        "factors": _base_factors(),
        "accounts": [
            {"id": "acc-hi", "aliases": ["hi"], "restriction_level": 5,
             "recovery_flag": False},
            {"id": "acc-lo", "aliases": ["lo"], "restriction_level": 1,
             "recovery_flag": False},
        ],
        "issuers": [{"id": "iss-1", "status": "active"}],
        "successions": [],
        "receipts": [
            {"id": "r-a1", "category": "A", "device_family": "fam-x",
             "alias": "hi", "generation": 1, "issuer_id": "iss-1"},
            {"id": "r-b1", "category": "B", "device_family": "fam-y",
             "alias": "hi", "generation": 1, "issuer_id": "iss-1"},
            {"id": "r-a2", "category": "A", "device_family": "fam-p",
             "alias": "lo", "generation": 1, "issuer_id": "iss-1"},
            {"id": "r-a3", "category": "A", "device_family": "fam-q",
             "alias": "lo2", "generation": 1, "issuer_id": "iss-1"},
            {"id": "r-b2", "category": "B", "device_family": "fam-z",
             "alias": "lo3", "generation": 1, "issuer_id": "iss-1"},
        ],
        "approvals": [
            {"account_id": "acc-hi", "factor": "f-old", "tick": 1, "evidence_version": 2},
            {"account_id": "acc-hi", "factor": "f-new", "tick": 4, "evidence_version": 5},
            {"account_id": "acc-lo", "factor": "f-old", "tick": 1, "evidence_version": 2},
            {"account_id": "acc-lo", "factor": "f-new", "tick": 1, "evidence_version": 2},
        ],
        "cooldown_proofs": [],
        "events": [
            {"id": "e01", "type": "issue", "receipt_id": "r-a1", "tick": 1},
            {"id": "e02", "type": "issue", "receipt_id": "r-b1", "tick": 1},
            {"id": "e03", "type": "issue", "receipt_id": "r-a2", "tick": 2},
            {"id": "e04", "type": "issue", "receipt_id": "r-a3", "tick": 2},
            {"id": "e05", "type": "issue", "receipt_id": "r-b2", "tick": 2},
            _transfer("q1", 3, "acc-hi", 3),
            _transfer("q2", 3, "acc-lo", 3),
            _transfer("q3", 5, "acc-hi", 5),
            _transfer("q4", 5, "acc-lo", 5),
        ],
    }


# --------------------------------------------------------------------------- #
# 夹具 B2：同限制等级时按请求号次序打破平局
# --------------------------------------------------------------------------- #

def case_tie_break_request_no():
    return {
        "id": "B2-tie-break-request-no",
        "categories": list(CATEGORIES),
        "old_factor": "f-old",
        "new_factor": "f-new",
        "groups": _base_groups(),
        "factors": _base_factors(),
        "accounts": [
            {"id": "acc-x", "aliases": ["x"], "restriction_level": 2,
             "recovery_flag": False},
            {"id": "acc-y", "aliases": ["y"], "restriction_level": 2,
             "recovery_flag": False},
        ],
        "issuers": [{"id": "iss-1", "status": "active"}],
        "successions": [],
        "receipts": [
            {"id": "r-a1", "category": "A", "device_family": "fam-x",
             "alias": "x", "generation": 1, "issuer_id": "iss-1"},
            {"id": "r-b1", "category": "B", "device_family": "fam-y",
             "alias": "y", "generation": 1, "issuer_id": "iss-1"},
        ],
        "approvals": [
            {"account_id": "acc-x", "factor": "f-old", "tick": 1, "evidence_version": 2},
            {"account_id": "acc-x", "factor": "f-new", "tick": 1, "evidence_version": 2},
            {"account_id": "acc-y", "factor": "f-old", "tick": 1, "evidence_version": 2},
            {"account_id": "acc-y", "factor": "f-new", "tick": 1, "evidence_version": 2},
        ],
        "cooldown_proofs": [],
        "events": [
            {"id": "e01", "type": "issue", "receipt_id": "r-a1", "tick": 1},
            {"id": "e02", "type": "issue", "receipt_id": "r-b1", "tick": 1},
            _transfer("q1", 2, "acc-x", 2),
            _transfer("q2", 2, "acc-y", 2),
            _transfer("q3", 3, "acc-y", 3),
            _transfer("q4", 3, "acc-x", 3),
        ],
    }


# --------------------------------------------------------------------------- #
# 夹具 C1：退役签发者无继任 -> 回执失效（首个缺项 issuer_retired）
# --------------------------------------------------------------------------- #

def case_retired_without_succession():
    return {
        "id": "C1-retired-no-succession",
        "categories": list(CATEGORIES),
        "old_factor": "f-old",
        "new_factor": "f-new",
        "groups": _base_groups(),
        "factors": _base_factors(),
        "accounts": [
            {"id": "acc-6", "aliases": ["six"], "restriction_level": 2,
             "recovery_flag": False},
        ],
        "issuers": [
            {"id": "iss-1", "status": "retired"},
            {"id": "iss-2", "status": "active"},
        ],
        "successions": [
            {"issuer_id": "iss-1", "category": "A", "successor_id": "iss-2"},
        ],
        "receipts": [
            {"id": "r-a1", "category": "A", "device_family": "fam-x",
             "alias": "six", "generation": 1, "issuer_id": "iss-1"},
            {"id": "r-b1", "category": "B", "device_family": "fam-y",
             "alias": "six", "generation": 1, "issuer_id": "iss-1"},
        ],
        "approvals": [
            {"account_id": "acc-6", "factor": "f-old", "tick": 1, "evidence_version": 2},
            {"account_id": "acc-6", "factor": "f-new", "tick": 1, "evidence_version": 2},
        ],
        "cooldown_proofs": [],
        "events": [
            {"id": "e01", "type": "issue", "receipt_id": "r-a1", "tick": 1},
            {"id": "e02", "type": "issue", "receipt_id": "r-b1", "tick": 1},
            _transfer("q1", 2, "acc-6", 2),
            _transfer("q2", 3, "acc-6", 3),
        ],
    }


# --------------------------------------------------------------------------- #
# 夹具 C2：继任接管但不提升代际 -> 低于组下限 generation_below_floor
# --------------------------------------------------------------------------- #

def case_succession_no_promotion():
    return {
        "id": "C2-succession-no-promotion",
        "categories": list(CATEGORIES),
        "old_factor": "f-old",
        "new_factor": "f-new",
        "groups": _base_groups(floor_b_new=2),
        "factors": _base_factors(),
        "accounts": [
            {"id": "acc-6", "aliases": ["six"], "restriction_level": 2,
             "recovery_flag": False},
        ],
        "issuers": [
            {"id": "iss-1", "status": "retired"},
            {"id": "iss-2", "status": "active"},
        ],
        "successions": [
            {"issuer_id": "iss-1", "category": "A", "successor_id": "iss-2"},
            {"issuer_id": "iss-1", "category": "B", "successor_id": "iss-2"},
        ],
        "receipts": [
            {"id": "r-a1", "category": "A", "device_family": "fam-x",
             "alias": "six", "generation": 1, "issuer_id": "iss-1"},
            {"id": "r-b1", "category": "B", "device_family": "fam-y",
             "alias": "six", "generation": 1, "issuer_id": "iss-1"},
        ],
        "approvals": [
            {"account_id": "acc-6", "factor": "f-old", "tick": 1, "evidence_version": 2},
            {"account_id": "acc-6", "factor": "f-new", "tick": 1, "evidence_version": 2},
        ],
        "cooldown_proofs": [],
        "events": [
            {"id": "e01", "type": "issue", "receipt_id": "r-a1", "tick": 1},
            {"id": "e02", "type": "issue", "receipt_id": "r-b1", "tick": 1},
            _transfer("q1", 2, "acc-6", 2),
        ],
    }


# --------------------------------------------------------------------------- #
# 夹具 D：首个缺项顺序（旧批准 -> 新批准 -> 冷却 -> A 类回执）
# --------------------------------------------------------------------------- #

def case_first_missing_order():
    accounts = [
        {"id": "acc-d1", "aliases": ["d1"], "restriction_level": 1,
         "recovery_flag": False},
        {"id": "acc-d2", "aliases": ["d2"], "restriction_level": 1,
         "recovery_flag": False},
        {"id": "acc-d3", "aliases": ["d3"], "restriction_level": 1,
         "recovery_flag": True},
        {"id": "acc-d4", "aliases": ["d4"], "restriction_level": 1,
         "recovery_flag": False},
        {"id": "acc-d5", "aliases": ["d5"], "restriction_level": 1,
         "recovery_flag": False},
    ]
    approvals = [
        # d1 无任何批准；d2 仅旧端批准；d3/d4 两端齐备；d5 批准在请求之后
        {"account_id": "acc-d2", "factor": "f-old", "tick": 0, "evidence_version": 0},
        {"account_id": "acc-d3", "factor": "f-old", "tick": 0, "evidence_version": 0},
        {"account_id": "acc-d3", "factor": "f-new", "tick": 0, "evidence_version": 0},
        {"account_id": "acc-d4", "factor": "f-old", "tick": 0, "evidence_version": 0},
        {"account_id": "acc-d4", "factor": "f-new", "tick": 0, "evidence_version": 0},
        {"account_id": "acc-d5", "factor": "f-old", "tick": 4, "evidence_version": 1},
        {"account_id": "acc-d5", "factor": "f-new", "tick": 4, "evidence_version": 1},
    ]

    def _dtransfer(qid, account_id, tick):
        return {
            "id": f"ev-{qid}", "type": "transfer", "request_id": qid,
            "account_id": account_id, "old_factor": "f-old",
            "new_factor": "f-new", "categories": list(CATEGORIES), "tick": tick,
        }

    return {
        "id": "D-first-missing-order",
        "categories": list(CATEGORIES),
        "old_factor": "f-old",
        "new_factor": "f-new",
        "groups": _base_groups(),
        "factors": _base_factors(),
        "accounts": accounts,
        "issuers": [{"id": "iss-1", "status": "active"}],
        "successions": [],
        # r-a1 从未签发：只存在于清单不构成可用回执。
        "receipts": [
            {"id": "r-a1", "category": "A", "device_family": "fam-x",
             "alias": "d4", "generation": 1, "issuer_id": "iss-1"},
        ],
        "approvals": approvals,
        "cooldown_proofs": [],
        "events": [
            _dtransfer("q1", "acc-d1", 1),   # 缺旧端批准
            _dtransfer("q2", "acc-d2", 1),   # 缺新端批准
            _dtransfer("q3", "acc-d3", 1),   # 缺冷却证明
            _dtransfer("q4", "acc-d4", 1),   # 缺 A 类回执（从未签发）
            {"id": "e01", "type": "issue", "receipt_id": "r-a1", "tick": 4},
            _dtransfer("q5", "acc-d5", 3),   # 批准尚未生效（tick 4 才批准）
        ],
    }


ALL_CASES = [
    case_alias_cooldown_revoke,
    case_arbitration_release,
    case_tie_break_request_no,
    case_retired_without_succession,
    case_succession_no_promotion,
    case_first_missing_order,
]
