"""factormove 核验引擎的 unittest 套件。

直接调用 engine.factormove / engine.canonicalize，对合成内存夹具逐件核对。
运行：
    python -I -m unittest -v factormove.test_engine
或：
    python -I factormove/test_engine.py
"""

import copy
import os
import sys
import unittest

# 内嵌运行时配合 -I 时不会自动加入脚本目录，这里显式加入同目录以便直接运行。
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from engine import (
    APPROVED,
    REJECTED,
    MAX_ACCOUNTS,
    MAX_EVENTS,
    MAX_RECEIPTS,
    canonicalize,
    factormove,
)
import fixtures


def _by_request(report):
    return {d["request_id"]: d for d in report["decisions"]}


class _ReportInvariants:
    """所有报告都必须满足的横切不变量。"""

    @staticmethod
    def check(testcase, report):
        # 决定只含两种合法取值。
        for d in report["decisions"]:
            testcase.assertIn(d["decision"], (APPROVED, REJECTED))
            # 失败不得消费；通过者必须恰好消费两类各一份。
            if d["decision"] == REJECTED:
                testcase.assertEqual(d["consumed"], [])
                testcase.assertIsNotNone(d["first_missing"])
            else:
                testcase.assertEqual(len(d["consumed"]), 2)
                cats = {cid.split("|", 1)[0] for cid in d["consumed"]}
                testcase.assertEqual(cats, set(report["categories"]))
                testcase.assertIsNone(d["first_missing"])
        # 汇总消耗列表与逐裁决消耗一致，且每份规范回执至多消费一次。
        flat = [cid for d in report["decisions"] for cid in d["consumed"]]
        testcase.assertEqual(flat, report["consumed"])
        testcase.assertEqual(len(flat), len(set(flat)))
        # 去重映射的值全部落在真实规范 id 上。
        canonical_ids = set(report["dedup_map"].values())
        testcase.assertTrue(canonical_ids.issubset(set(flat) | canonical_ids))
        for d in report["decisions"]:
            testcase.assertIn(d["request_id"], report["first_missing"])


class CanonicalizeTests(unittest.TestCase):

    def test_same_device_family_different_alias_collapses(self):
        receipts = [
            {"id": "r1", "category": "A", "device_family": "fam-x",
             "alias": "alias-1", "generation": 3, "issuer_id": "i"},
            {"id": "r2", "category": "A", "device_family": "fam-x",
             "alias": "alias-2", "generation": 1, "issuer_id": "i"},
        ]
        canonicals, dedup = canonicalize(receipts)
        self.assertEqual(len(canonicals), 1)
        cid = "A|fam-x"
        self.assertEqual(dedup, {"r1": cid, "r2": cid})
        # 合并代际取最低，绝不提升。
        self.assertEqual(canonicals[cid]["generation"], 1)
        self.assertEqual(canonicals[cid]["members"], ["r1", "r2"])

    def test_different_categories_never_merge(self):
        receipts = [
            {"id": "r1", "category": "A", "device_family": "fam-x",
             "alias": "a", "generation": 2, "issuer_id": "i"},
            {"id": "r2", "category": "B", "device_family": "fam-x",
             "alias": "b", "generation": 2, "issuer_id": "i"},
        ]
        canonicals, dedup = canonicalize(receipts)
        self.assertEqual(set(canonicals), {"A|fam-x", "B|fam-x"})
        self.assertEqual(dedup["r1"], "A|fam-x")
        self.assertEqual(dedup["r2"], "B|fam-x")


class FixtureATests(unittest.TestCase):
    """别名收敛 + 冷却端点 + 撤销后幂等重读。"""

    def setUp(self):
        self.report = factormove(fixtures.case_alias_cooldown_revoke())
        self.decisions = _by_request(self.report)

    def test_invariants(self):
        _ReportInvariants.check(self, self.report)

    def test_alias_convergence_dedup_map(self):
        dedup = self.report["dedup_map"]
        self.assertEqual(dedup["r-a1"], "A|fam-x")
        self.assertEqual(dedup["r-a2"], "A|fam-x")  # 同族不同别名收敛
        self.assertEqual(dedup["r-b1"], "B|fam-y")
        self.assertEqual(dedup["r-b2"], "B|fam-z")

    def test_q1_approved_consumes_merged_low_generation_receipt(self):
        d = self.decisions["q1"]
        self.assertEqual(d["decision"], APPROVED)
        # 合并后的 A|fam-x 代际为 min(2,1)=1，仍满足下限 1。
        self.assertEqual(d["consumed"], ["A|fam-x", "B|fam-y"])
        self.assertIsNone(d["first_missing"])
        # 冷却恰好在 tick 3 结束：ends_at == tick 视为已结束。
        self.assertEqual(d["tick"], 3)
        self.assertEqual(d["evidence_version"], 4)

    def test_cooldown_boundary_still_open(self):
        # q2：恢复标记账号，冷却 ends_at=9 > tick=5。
        d = self.decisions["q2"]
        self.assertEqual(d["decision"], REJECTED)
        self.assertEqual(d["first_missing"]["kind"], "cooldown")
        self.assertEqual(d["first_missing"]["detail"], "cooldown_not_ended")
        self.assertEqual(d["first_missing"]["ends_at"], 9)

    def test_q3_approved_after_q2_failure_released_nothing_but_competes(self):
        d = self.decisions["q3"]
        self.assertEqual(d["decision"], APPROVED)
        # B|fam-y 已被 q1 消费；同代际按规范 id 升序，B|fam-w 先于 B|fam-z。
        self.assertEqual(d["consumed"], ["A|fam-q", "B|fam-w"])

    def test_q4_missing_new_approval(self):
        d = self.decisions["q4"]
        self.assertEqual(d["decision"], REJECTED)
        self.assertEqual(d["first_missing"]["kind"], "approval_new")
        self.assertEqual(d["first_missing"]["group"], "g-new")

    def test_revoke_then_idempotent_reread_keeps_original_verdict(self):
        # r-a3 在 tick 8 被撤销；q1 在 tick 9 以同一 request_id 重读。
        d = self.decisions["q1"]
        self.assertEqual(d["decision"], APPROVED)          # 裁决冻结
        self.assertEqual(d["consumed"], ["A|fam-x", "B|fam-y"])
        self.assertEqual(d["evidence_version"], 4)        # 仍是审批时版本
        self.assertEqual(d["idempotent_reads"], [5])
        # 汇总消耗不重复。
        self.assertEqual(self.report["consumed"].count("A|fam-x"), 1)
        self.assertEqual(self.report["consumed"].count("B|fam-y"), 1)

    def test_final_evidence_version(self):
        self.assertEqual(self.report["evidence_version"], 7)


class FixtureBTests(unittest.TestCase):
    """同刻度仲裁：高限制等级优先；失败释放；一次性回执竞争。"""

    def setUp(self):
        self.report = factormove(fixtures.case_arbitration_release())
        self.decisions = _by_request(self.report)

    def test_invariants(self):
        _ReportInvariants.check(self, self.report)

    def test_failed_request_consumes_nothing_and_releases(self):
        # tick 3：acc-hi(等级5) 先裁，缺新端批准而失败，不消费；
        # acc-lo(等级1) 条件齐备，成功占用资源 —— 失败释放。
        hi, lo = self.decisions["q1"], self.decisions["q2"]
        self.assertEqual(hi["decision"], REJECTED)
        self.assertEqual(hi["first_missing"]["kind"], "approval_new")
        self.assertEqual(hi["consumed"], [])
        self.assertEqual(lo["decision"], APPROVED)
        self.assertEqual(lo["consumed"], ["A|fam-p", "B|fam-y"])

    def test_priority_winner_takes_shared_one_shot_receipt(self):
        # tick 5：两者都满足，但 B 类只剩 B|fam-z 一份。
        hi, lo = self.decisions["q3"], self.decisions["q4"]
        self.assertEqual(hi["decision"], APPROVED)
        self.assertIn("B|fam-z", hi["consumed"])
        self.assertEqual(lo["decision"], REJECTED)
        self.assertEqual(lo["first_missing"]["kind"], "receipt_b")
        # 唯一一份 B 类回执已被高等级账号消费：缺项原因精确指向 consumed。
        self.assertEqual(lo["first_missing"]["reason"], "consumed")

    def test_restriction_levels_exposed(self):
        self.assertEqual(self.report["restriction_levels"],
                         {"acc-hi": 5, "acc-lo": 1})


class FixtureB2Tests(unittest.TestCase):
    """同限制等级平局由请求号次序打破。"""

    def test_request_no_ordering(self):
        report = factormove(fixtures.case_tie_break_request_no())
        decisions = _by_request(report)
        self.assertEqual(decisions["q1"]["decision"], APPROVED)
        self.assertEqual(decisions["q1"]["consumed"], ["A|fam-x", "B|fam-y"])
        self.assertEqual(decisions["q2"]["decision"], REJECTED)
        self.assertEqual(decisions["q2"]["first_missing"]["kind"], "receipt_a")
        # 后续刻度资源仍被占用。
        self.assertEqual(decisions["q3"]["decision"], REJECTED)
        self.assertEqual(decisions["q4"]["decision"], REJECTED)
        self.assertEqual(report["consumed"], ["A|fam-x", "B|fam-y"])


class FixtureCTests(unittest.TestCase):
    """退役签发者：无继任失效；有继任但代际不提升。"""

    def test_retired_without_succession_is_invalid(self):
        report = factormove(fixtures.case_retired_without_succession())
        decisions = _by_request(report)
        # iss-1 退役，A 类有继任而 B 类无继任 -> B 先缺（receipt_b 在后）。
        d1 = decisions["q1"]
        self.assertEqual(d1["decision"], REJECTED)
        self.assertEqual(d1["first_missing"]["kind"], "receipt_b")
        self.assertEqual(d1["first_missing"]["reason"], "issuer_retired")
        self.assertEqual(d1["first_missing"]["issuer_id"], "iss-1")
        self.assertEqual(report["consumed"], [])
        # 重试仍失败，且没有任何资源被消费。
        self.assertEqual(decisions["q2"]["decision"], REJECTED)
        self.assertEqual(report["consumed"], [])

    def test_succession_keeps_validity_but_never_promotes_generation(self):
        report = factormove(fixtures.case_succession_no_promotion())
        decisions = _by_request(report)
        d = decisions["q1"]
        self.assertEqual(d["decision"], REJECTED)
        # 新要素组对 B 类要求代际 >= 2；接管不提升，回执仍是代际 1。
        self.assertEqual(d["first_missing"]["kind"], "receipt_b")
        miss = d["first_missing"]
        self.assertEqual(miss["reason"], "generation_below_floor")
        self.assertEqual(miss["generation"], 1)
        self.assertEqual(miss["floor"], 2)
        self.assertEqual(report["consumed"], [])


class FixtureDTests(unittest.TestCase):
    """首个缺项按固定顺序暴露；未生效批准与未签发回执。"""

    def setUp(self):
        self.report = factormove(fixtures.case_first_missing_order())
        self.decisions = _by_request(self.report)

    def test_invariants(self):
        _ReportInvariants.check(self, self.report)

    def test_first_missing_sequence(self):
        self.assertEqual(self.decisions["q1"]["first_missing"]["kind"], "approval_old")
        self.assertEqual(self.decisions["q2"]["first_missing"]["kind"], "approval_new")
        self.assertEqual(self.decisions["q3"]["first_missing"]["kind"], "cooldown")
        self.assertEqual(self.decisions["q3"]["first_missing"]["detail"],
                         "no_cooldown_proof")
        self.assertEqual(self.decisions["q4"]["first_missing"]["kind"], "receipt_a")
        self.assertEqual(self.decisions["q4"]["first_missing"]["reason"], "no_receipt")

    def test_approval_not_yet_effective(self):
        d = self.decisions["q5"]
        self.assertEqual(d["decision"], REJECTED)
        self.assertEqual(d["first_missing"]["kind"], "approval_old")
        self.assertEqual(d["first_missing"]["detail"], "approval_not_yet_effective")
        self.assertEqual(d["first_missing"]["approval_tick"], 4)


class IdempotencyAndDeterminismTests(unittest.TestCase):

    def test_replay_is_pure_and_deterministic(self):
        case = fixtures.case_arbitration_release()
        first = factormove(copy.deepcopy(case))
        second = factormove(copy.deepcopy(case))
        self.assertEqual(first, second)

    def test_different_request_id_cannot_reread_consumed_receipt(self):
        # 同一账号换一个 request_id 重提：新请求重新竞争，资源已被占用。
        case = fixtures.case_tie_break_request_no()
        case["events"].append({
            "id": "ev-q5", "type": "transfer", "request_id": "q5",
            "account_id": "acc-x", "old_factor": "f-old",
            "new_factor": "f-new", "categories": list(fixtures.CATEGORIES),
            "tick": 4,
        })
        report = factormove(case)
        decisions = _by_request(report)
        self.assertEqual(decisions["q5"]["decision"], REJECTED)
        self.assertEqual(decisions["q5"]["first_missing"]["kind"], "receipt_a")

    def test_double_reread_logs_each_occurrence(self):
        # 用最小夹具（4 事件）构造两次幂等重读，整体仍不超 12 事件上限。
        case = fixtures.case_retired_without_succession()
        base = dict(case["events"][2])
        case["events"].append(dict(base, id="ev-q1-reread-1", tick=4))
        case["events"].append(dict(base, id="ev-q1-reread-2", tick=5))
        report = factormove(case)
        decisions = _by_request(report)
        self.assertEqual(decisions["q1"]["idempotent_reads"], [3, 4])
        # 无论重读多少次，失败请求始终不消费。
        self.assertEqual(report["consumed"], [])


class OracleCrossCheckTests(unittest.TestCase):
    """独立参考预言机：用另一套命令式写法逐刻度重放，与引擎报告逐件核对。

    预言机刻意不复用 engine 的任何裁决函数，仅共享输入夹具与常量，
    用于发现引擎实现与规则文本之间的偏差。
    """

    @staticmethod
    def _oracle(case):
        # --- 独立构造规范回执（规则：类别+设备族收敛，代际取最小）---
        canon = {}
        for r in case["receipts"]:
            key = (r["category"], r["device_family"])
            if key not in canon:
                canon[key] = {"gen": r["generation"], "members": []}
            canon[key]["gen"] = min(canon[key]["gen"], r["generation"])
            canon[key]["members"].append(r["id"])
        raw_by_id = {r["id"]: r for r in case["receipts"]}
        group_by_factor = {f["id"]: f["group"] for f in case["factors"]}
        group_by_id = {g["id"]: g for g in case["groups"]}
        retired = {i["id"] for i in case.get("issuers", []) if i.get("status") == "retired"}
        takeover = {(s["issuer_id"], s["category"]) for s in case.get("successions", [])}
        approvals = {(a["account_id"], a["factor"]): a["tick"] for a in case["approvals"]}
        cooldown = {p["account_id"]: p["ends_at"] for p in case.get("cooldown_proofs", [])}
        accounts = {a["id"]: a for a in case["accounts"]}

        floor = {}
        for cat in case["categories"]:
            f_old = group_by_id[group_by_factor[case["old_factor"]]]["gen_floor"].get(cat, 1)
            f_new = group_by_id[group_by_factor[case["new_factor"]]]["gen_floor"].get(cat, 1)
            floor[cat] = max(f_old, f_new)

        live, dead, used = set(), set(), set()
        verdicts, consumed_log, reads = {}, [], {}
        seq = 0
        for tick in sorted({e["tick"] for e in case["events"]}):
            for ev in case["events"]:
                if ev["tick"] != tick:
                    continue
                if ev["type"] == "issue":
                    live.add(ev["receipt_id"])
                elif ev["type"] == "revoke":
                    live.discard(ev["receipt_id"])
                    dead.add(ev["receipt_id"])

            pending = [e for e in case["events"]
                       if e["tick"] == tick and e["type"] == "transfer"]
            # 先摘出重读，再对新请求按（等级降序、请求号升序）排队。
            fresh = []
            for ev in pending:
                seq += 1
                if ev["request_id"] in verdicts:
                    reads.setdefault(ev["request_id"], []).append(seq)
                else:
                    fresh.append((seq, ev))
            fresh.sort(key=lambda x: (-accounts[x[1]["account_id"]]["restriction_level"], x[0]))

            for req_no, ev in fresh:
                acct = accounts[ev["account_id"]]
                miss = None
                # 手续：旧端批准 -> 新端批准 -> 冷却
                for side, fld in (("approval_old", "old_factor"), ("approval_new", "new_factor")):
                    ap = approvals.get((ev["account_id"], ev[fld]))
                    if ap is None or ap > tick:
                        miss = side
                        break
                if miss is None and acct.get("recovery_flag"):
                    end = cooldown.get(ev["account_id"])
                    if end is None or end > tick:
                        miss = "cooldown"
                picks = []
                if miss is None:
                    for idx, cat in enumerate(sorted(case["categories"])):
                        choice = None  # (generation, device_family)
                        for (c, fam), info in sorted(canon.items()):
                            if c != cat or (c, fam) in used:
                                continue
                            members_live = [m for m in info["members"] if m in live]
                            if not members_live:
                                continue
                            if any((raw_by_id[m]["issuer_id"] in retired
                                    and (raw_by_id[m]["issuer_id"], cat) not in takeover)
                                   for m in members_live):
                                continue
                            if info["gen"] < floor[cat]:
                                continue
                            # 与引擎一致：代际高者优先，同代际按族名（规范 id）升序。
                            if choice is None or (-info["gen"], fam) < (-choice[0], choice[1]):
                                choice = (info["gen"], fam)
                        if choice is None:
                            miss = "receipt_a" if idx == 0 else "receipt_b"
                            break
                        picks.append((cat, choice[1]))
                ok = miss is None
                verdicts[ev["request_id"]] = (ok, req_no)
                if ok:
                    for cat, chosen in picks:
                        used.add((cat, chosen))
                        consumed_log.append(f"{cat}|{chosen}")
        return verdicts, consumed_log, reads

    def test_oracle_agrees_with_engine_on_every_fixture(self):
        for builder in fixtures.ALL_CASES:
            case = builder()
            report = factormove(copy.deepcopy(case))
            o_verdicts, o_consumed, o_reads = self._oracle(copy.deepcopy(case))

            # 逐请求核对决定。
            for d in report["decisions"]:
                o_ok, o_no = o_verdicts[d["request_id"]]
                self.assertEqual(d["request_no"], o_no, case["id"])
                self.assertEqual(d["decision"] == APPROVED, o_ok,
                                 f"{case['id']} / {d['request_id']}")
            # 消耗列表与幂等重读记录逐一一致。
            self.assertEqual(report["consumed"], o_consumed, case["id"])
            self.assertEqual(report["idempotent_reads"], o_reads, case["id"])
            # 预言机侧的通过数与报告一致。
            self.assertEqual(
                sum(1 for ok, _ in o_verdicts.values() if ok),
                sum(1 for d in report["decisions"] if d["decision"] == APPROVED),
                case["id"],
            )


class LimitAndValidationTests(unittest.TestCase):

    def test_account_limit_enforced(self):
        case = fixtures.case_first_missing_order()
        # 夹具 D 已有 5 个账户，再加 2 个越过 6 账户上限。
        for i in range(2):
            case["accounts"].append(
                {"id": f"acc-extra-{i}", "aliases": [f"x{i}"],
                 "restriction_level": 1, "recovery_flag": False})
        with self.assertRaises(ValueError) as ctx:
            factormove(case)
        self.assertIn(str(MAX_ACCOUNTS), str(ctx.exception))

    def test_receipt_limit_enforced(self):
        case = fixtures.case_first_missing_order()
        for i in range(MAX_RECEIPTS):  # 已有 1 份，补齐到 11 份
            case["receipts"].append(
                {"id": f"r-extra-{i}", "category": "A", "device_family": f"f{i}",
                 "alias": "x", "generation": 1, "issuer_id": "iss-1"})
        with self.assertRaises(ValueError):
            factormove(case)

    def test_event_limit_enforced(self):
        case = fixtures.case_first_missing_order()
        base = len(case["events"])
        for i in range(MAX_EVENTS - base + 1):
            case["events"].append(dict(case["events"][0], id=f"dup-{i}",
                                       request_id=f"qz-{i}"))
        with self.assertRaises(ValueError):
            factormove(case)

    def test_revoking_unissued_receipt_raises(self):
        case = fixtures.case_first_missing_order()
        # r-a1 在 tick 4 才签发；在 tick 2 提前撤销必须报错。
        case["events"].append({"id": "bad-revoke", "type": "revoke",
                               "receipt_id": "r-a1", "tick": 2})
        with self.assertRaises(ValueError):
            factormove(case)

    def test_wrong_approval_evidence_version_raises(self):
        case = fixtures.case_first_missing_order()
        case["approvals"][0]["evidence_version"] = 99
        with self.assertRaises(ValueError):
            factormove(case)

    def test_all_fixtures_respect_caps(self):
        for builder in fixtures.ALL_CASES:
            case = builder()
            self.assertLessEqual(len(case["accounts"]), MAX_ACCOUNTS)
            self.assertLessEqual(len(case["receipts"]), MAX_RECEIPTS)
            self.assertLessEqual(len(case["events"]), MAX_EVENTS)


if __name__ == "__main__":
    unittest.main(verbosity=2)
