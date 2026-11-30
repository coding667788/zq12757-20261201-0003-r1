"""factormove 演示：在单进程内同步重放全部内存夹具并打印裁决报告。

运行：
    python -I factormove/demo.py
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from engine import APPROVED, factormove  # noqa: E402
import fixtures  # noqa: E402


def _print_report(case):
    report = factormove(case)
    print("=" * 78)
    print(f"案例 {case['id']}  |  事件 {len(case['events'])} / "
          f"回执 {len(case['receipts'])} / 账户 {len(case['accounts'])}")
    print("-" * 78)
    print("去重映射（别名收敛）:")
    for raw_id, cid in report["dedup_map"].items():
        print(f"  {raw_id:<8} -> {cid}")
    print("-" * 78)
    for d in report["decisions"]:
        head = (f"#{d['request_no']} {d['request_id']:<4} "
                f"{d['account_id']:<8} tick={d['tick']}  "
                f"证据版本={d['evidence_version']}")
        if d["decision"] == APPROVED:
            print(f"{head}  APPROVED  消耗={d['consumed']}")
        else:
            miss = d["first_missing"]
            detail = ", ".join(f"{k}={v}" for k, v in miss.items() if k != "kind")
            print(f"{head}  REJECTED  首个缺项={miss['kind']} ({detail})")
        for reread_no in d["idempotent_reads"]:
            print(f"    └─ 请求 #{reread_no} 幂等重读，裁决冻结、不重复消费")
    print("-" * 78)
    print(f"实际消耗列表 : {report['consumed']}")
    print(f"首个缺项汇总 : { {k: (v['kind'] if v else None) for k, v in report['first_missing'].items()} }")
    print(f"终结证据版本 : {report['evidence_version']}")
    print()


def main():
    for builder in fixtures.ALL_CASES:
        _print_report(builder())


if __name__ == "__main__":
    main()
