#!/usr/bin/env python3
"""真实样带退还口 · 卷动凭单复验台（本地演练，纯标准库）。

按任务书末句的要求，用三样东西在退还口复验一盒样带：

    1. 换过槽的另一支尺 —— 先跑认证站本场具名点名 + 签名记录重建，
       把 P-D4 从旧台丁槽核定到新槽甲，并用它自己的分段曲线换算；
    2. 正反转各异的多段单 —— TB-RET-07 的四段工序单方向 正/反/反/正，
       区间均为经校验的有符号位移闭整数区间；
    3. 自备借约 —— 先交只登记 {10,20} 的借约 JY-TB07-SELF-01，
       再交补全全部工法（含 {30}）的 JY-TB07-SELF-02-FULL。

运行：
    python3 return_port.py            # 完整人工可读复验报告（内置事实断言）
    python3 return_port.py --json    # 报告末尾追加严格借约裁决凭单 JSON
"""

from __future__ import annotations

import argparse
import sys

from probestation.tape import (
    STATUS_HELD_UNCOVERED,
    STATUS_RELEASED,
    STATUS_PENDING,
    STATUS_CONTRADICTION,
    STATUS_SEAL_BLOCKED,
    adjudicate,
    build_base_sheet,
    canonical_json,
    solve_for_total,
    verify_voucher_tag,
)
from probestation.tape_scenarios import (
    BOX_ID,
    GATE_FIXTURES,
    PORT_KEY,
    RULER_PID,
    RULER_SLOT,
    REVERIFY_INSERTION,
    REVERIFY_N,
    build_reverify_bundle,
    loan_textbook_permissive,
    loan_textbook_round_only,
    station_slot_change_run,
    textbook_exact_end_case,
    textbook_range_end_case,
    textbook_wind_then_stop_witness,
)
from probestation.scenarios import INSERTION_B
from probestation.rig import Session
from probestation.scenarios import run_preplan

CHECKS: list[tuple[str, bool]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    CHECKS.append((name, bool(ok)))
    print(f"  [{'✓' if ok else '✗'}] {name}" + (f" —— {detail}" if detail else ""))
    if not ok:
        raise AssertionError(f"退还口核验失败: {name} {detail}")


def hr(title: str) -> None:
    print()
    print("=" * 78)
    print(title)
    print("=" * 78)


def print_witness(w: object, indent: str = "    ") -> None:
    d = w.as_dict() if hasattr(w, "as_dict") else w
    print(f"{indent}总数 T={d['total_grids']:>2} 格 | 绝对齿位序列 {d['absolute_positions']}")
    print(f"{indent}带符号位移 {d['signed_displacements']} | 逐段距离 {d['segment_distances']}"
          f"（该总数相容行程数 {d.get('represented_paths', '?')}）")


# --------------------------------------------------------------------------
# 题面 N=4 三例
# --------------------------------------------------------------------------

def section_textbook() -> None:
    hr("一、题面标尺例复算（N=4，三拍余数全 0，两段位移均 ∈ [-4,4]）")

    c_exact = textbook_exact_end_case(loan_textbook_permissive())
    s_exact = build_base_sheet(c_exact)
    d_exact = adjudicate(c_exact, PORT_KEY)
    print("  例1 起终绝对位均证为 0；借约准 静检{0} + 完整往复{8}")
    print(f"  可达总格数 = {s_exact.totals}；min..max 内空档 = {s_exact.gaps}")
    for t, w in s_exact.witnesses.items():
        print_witness(w)
    check("例1 可达总数恰为 {0,8}", s_exact.totals == [0, 8])
    check("例1 裁决准予销账", d_exact.status == STATUS_RELEASED, d_exact.status_text)
    check("例1 凭单 HMAC 绑定可验", verify_voucher_tag(d_exact.voucher, PORT_KEY))

    c_range = textbook_range_end_case(loan_textbook_permissive())
    s_range = build_base_sheet(c_range)
    d_range = adjudicate(c_range, PORT_KEY)
    w4 = textbook_wind_then_stop_witness(c_range)
    print()
    print("  例2 同一末拍可信绝对位范围实际为 [0,4]（余数仍报 0）")
    print(f"  可达总格数 = {s_range.totals}；空档 = {s_range.gaps}")
    for t, w in s_range.witnesses.items():
        print_witness(w)
    print("  题面点名的『一次单向绕圈后停住』T=4 实例：")
    print_witness(w4)
    check("例2 范围签使 T=4 成立", s_range.totals == [0, 4, 8] and w4.abs_positions == [0, 4, 4])
    check("例2 同一借约下留盒（T=4 非准用）",
          d_range.status == STATUS_HELD_UNCOVERED and [w.total for w in d_range.uncovered] == [4])
    check("例2 反例序列自洽复核", w4.check(c_range.N, c_range.beats, c_range.segments))

    c_round = textbook_exact_end_case(loan_textbook_round_only())
    d_round = adjudicate(c_round, PORT_KEY)
    print()
    print("  例3 仍用原端点证（可达 {0,8}），但客户借约只准完整往复 {8}")
    print(f"  裁决 = {d_round.status}；随退单交的非准用实例：")
    print_witness(d_round.uncovered[0])
    check("例3 只准往复时 T=0 静检行程成为非准用行程",
          d_round.status == STATUS_HELD_UNCOVERED and d_round.uncovered[0].total == 0
          and d_round.uncovered[0].abs_positions == [0, 0, 0])


# --------------------------------------------------------------------------
# 终验 TB-RET-07
# --------------------------------------------------------------------------

def section_slot_change() -> dict:
    hr("二、换槽核定：用认证站把『换过槽的另一支尺』重新归槽并换算")
    old_run = run_preplan(INSERTION_B, Session.new(), "TB07-OLD-BED")
    old_ding = old_run.reconstruction.fixed.get("丁")
    print(f"  旧台排列（INSERTION_B）：丁槽 = {old_ding}（P-D4 原在丁）")

    run, report = station_slot_change_run()
    recon = run.reconstruction
    print(f"  本场全新会话 + 预编 5 拍点名：重建 complete = {recon.complete}")
    for s in ("甲", "乙", "丙", "丁", "戊", "己"):
        ev = recon.evidence[s]
        print(f"    槽 {s}: {recon.fixed[s]:5s} 证据={ev.kind:9s} 支撑拍={[b['beat'] for b in ev.supporting_beats]}")
    line = next(ln for ln in report.lines if ln.slot == RULER_SLOT)
    print(f"  换槽后尺：{RULER_SLOT} 槽 = {recon.fixed[RULER_SLOT]}（期望 {RULER_PID}）")
    print(f"  校准读数单：{RULER_SLOT} 槽 raw={line.raw} 经 {line.identity} 自己的分段曲线 "
          f"({report.curve_revision}) 换算 = {line.converted:.4f}")
    check("换槽后甲槽唯一定名为 P-D4（另一支尺）",
          recon.complete and recon.fixed[RULER_SLOT] == RULER_PID)
    check("读数单对甲槽使用 P-D4 身份的换算", line.identity == RULER_PID and line.converted is not None)
    check("终验尺 N=5 与卷轴一致", REVERIFY_N == 5)
    return {"old_ding": old_ding, "run": run, "report": report}


def section_reverify(bundle) -> None:
    hr(f"三、终验案件 {BOX_ID}：N={bundle.base_sheet.N}，五拍四工段，正反转各异")
    c = bundle.strict_case
    print("  拍点（余数读数 + 独立绝对齿位凭签）：")
    for b in c.beats:
        tag = ""
        if b.abs_tag is not None:
            t = b.abs_tag
            if t.kind == "exact":
                tag = f"；绝对凭签=精确 {t.value}（{t.tag_id}）"
            else:
                tag = f"；绝对凭签=范围 [{t.lo},{t.hi}]（{t.tag_id}）"
        print(f"    b{b.index}: 刻度余数={b.residue}{tag}")
    print("  工序单（经校验的有符号位移闭整数区间；段内单向，距离=|d|）：")
    direction_cn = {"forward": "正转", "reverse": "反转", "either": "双向/不限"}
    for s in c.segments:
        print(f"    段{s.index} {s.sheet_id}: {direction_cn[s.direction]}  d ∈ [{s.lo},{s.hi}]"
              f"  距离取值 {s.distance_range()}  verified={s.verified}")
    print(f"  实物封签：{c.seal.seal_id} 登记盒号 {c.seal.box_id}，核验={c.seal.verified}")

    sheet = bundle.base_sheet
    print()
    print("  逐拍合并底单（路线一：每个可达总数留一条来路）：")
    print(f"  每拍候选绝对位域：{sheet.domains}")
    print(f"  可达总格数集合 = {sheet.totals}")
    print(f"  可达区间 [{sheet.min_total},{sheet.max_total}] 内的空档 = {sheet.gaps}")
    print("  —— 空档是枚举出来的『确无其行』，不是端点间所有整数都冒充可达 ——")
    for t in sheet.totals:
        print_witness(sheet.witnesses[t])

    # 路线二：指定总数按需求解（与 DP 底单独立）
    print()
    print("  管库人指定总数询问（路线二：带符号位移 DFS 整程求解）：")
    for ask in (20, 30, 15):
        w = solve_for_total(c, ask)
        if w is None:
            print(f"    问 T={ask:>2}：不可能 —— {ask} 位于空档，无任何相容序列")
        else:
            print(f"    问 T={ask:>2}：可交一条相容序列 -> {w.abs_positions}，d={w.displacements}")
            check(f"指定 T={ask} 与底单来路一致",
                  w.abs_positions == sheet.witnesses[ask].abs_positions
                  and w.displacements == sheet.witnesses[ask].displacements)
    check("底单总数集合与独立枚举一致", sheet.totals == [10, 20, 30])
    check("T=15 确认为不可能（空档）", solve_for_total(c, 15) is None)

    # 第一版自备借约：只准 {10,20}
    d1 = bundle.strict_decision
    print()
    hr("四、自备借约 JY-TB07-SELF-01（仅登记 短程点检{10} / 标准往复{20}）→ 退还口裁决")
    print("  覆盖对照：")
    for row in d1.voucher["coverage"]:
        print(f"    T={row['total_grids']:>2}: 准用工法 {row['covered_by'] or '（无）'}")
    print(f"  裁决状态：{d1.status} —— {d1.status_text}")
    for f in d1.findings:
        print(f"    · {f}")
    cx = d1.uncovered[0]
    print("  随退单交的相容非准用行程实例（T=30）：")
    print_witness(cx)
    check("严格借约下裁决留盒", d1.status == STATUS_HELD_UNCOVERED)
    check("唯一未覆盖总数为 30", [w.total for w in d1.uncovered] == [30])
    check("T=30 反例通过逐约束自洽复核", cx.check(c.N, c.beats, c.segments))
    check("严格凭单 HMAC 绑定封签", verify_voucher_tag(d1.voucher, PORT_KEY))

    # 补全借约：全部工法
    d2 = bundle.full_decision
    print()
    hr("五、管库人补全该盒借约 JY-TB07-SELF-02-FULL（追加 加长绕圈工法{30}）→ 同底单复验")
    for m in d2.voucher["loan"]["methods"]:
        acc = m["accepted"]
        print(f"    工法 {m['method_id']}《{m['name']}》接受总格数 {acc['accepted']}")
    print(f"  裁决状态：{d2.status} —— {d2.status_text}")
    print(f"  封签 {d2.voucher['seal']['seal_id']} 确属盒 {BOX_ID}：{d2.seal_ok}")
    check("补全借约 + 封签属盒 → 准予销账", d2.status == STATUS_RELEASED)
    check("全借约下无未覆盖行程", d2.uncovered == [])
    check("补全凭单 HMAC 绑定封签", verify_voucher_tag(d2.voucher, PORT_KEY))


def section_gates() -> None:
    hr("六、退还口闸门自检（缺归属/旧总表/封签/矛盾/缺读/缺单）")
    expected = {
        "真歧义对调（场景B 甲/乙 A1↔B2）": STATUS_PENDING,
        "沿用旧台槽号总表": STATUS_PENDING,
        "封签属另一只盒": STATUS_SEAL_BLOCKED,
        "封签被拆动/未核验": STATUS_SEAL_BLOCKED,
        "读数矛盾（双正转窄区间+起终为0）": STATUS_CONTRADICTION,
        "缺读格": STATUS_PENDING,
        "工序单未校验": STATUS_PENDING,
    }
    for name, fn in GATE_FIXTURES:
        d = fn()
        print(f"  {name:<34} -> {d.status:<22} {d.status_text}")
        check(f"闸门「{name}」状态正确", d.status == expected[name],
              f"got {d.status}, expected {expected[name]}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="真实样带退还口：卷轴行程重建与借约销账复验")
    parser.add_argument("--json", action="store_true", help="在报告末尾追加严格借约裁决的凭单 JSON")
    args = parser.parse_args(argv)

    print("#" * 78)
    print("# 样带退还口 · 卷动凭单复验台（虚构设备 + 标准库 HMAC 本地演练）")
    print("# 计量路线：逐拍合并(DP底单) 与 带符号位移按需求解(DFS) 双路互校")
    print("#" * 78)

    section_textbook()
    section_slot_change()
    bundle = build_reverify_bundle()
    section_reverify(bundle)
    section_gates()

    hr("七、复验结论")
    passed = sum(1 for _n, ok in CHECKS if ok)
    print(f"  内置核验断言：{passed}/{len(CHECKS)} 通过")
    print("  题面 N=4 三例与 TB-RET-07 终验的全部裁决均由求解器实算产生，")
    print("  每条交付出的绝对齿位序列都通过逐约束复核（余数/凭签/区间/绝对值）。")
    if args.json:
        print()
        print("--- JSON 凭单：JY-TB07-SELF-01 严格借约裁决（含封签 HMAC）---")
        print(canonical_json(bundle.strict_decision.voucher))
    print("\n完成：退还口复验结束。")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except AssertionError as exc:
        print(f"\n复验失败：{exc}", file=sys.stderr)
        sys.exit(1)
