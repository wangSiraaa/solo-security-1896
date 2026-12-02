"""样带退还口的装配与复验场景（把认证站与卷轴计量接起来）。

这里有两组夹具：

1. **题面三个标尺例**（:func:`textbook_*`）：N=4、三拍余数全 0、
   起终绝对位证 0、两段位移 ∈[-4,4]。用于复算题面给出的三条裁决
   （{0,8} 可还；末拍范围放宽到 [0,4] 则 T=4 成立不能销；
   只准完整往复 {8} 则 T=0 反例留盒）。

2. **终验案件 TB-RET-07**（:func:`build_reverify_bundle`）：按任务末句
   要求，用三样新东西在真实退还口复验——
   * **换过槽的另一支尺**：先用认证站的具名点名 + 签名记录重建
     （全新会话、全新插入排列），把原在丁槽的 ``P-D4`` 核定到甲槽，
     并用 ``P-D4`` 自己的分段曲线出校准读数单；退还口只接受这条
     本场换槽核定的归属凭证。
   * **正反转各异的多段单**：N=5、五拍四段，工序单方向依次为
     正/反/反/正，区间都宽到容许绕圈分支；另有一拍独立范围齿位签。
   * **自备借约**：先交一份只登记 {10,20} 的借约（严格版），
     端口裁出 T=30 的相容非准用行程并随退单交实例；管库人补全
     该盒全部工法（增加接受 {30} 的加长绕圈工法）后，同一份底单
     即达到销账条件。

另含四个闸门自检（旧槽总表、真歧义对调、封签错盒、读数矛盾）。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

from .calibrate import SlotReading, default_curves, issue_report
from .rig import SLOT_LABELS, Session
from .scenarios import RAWS, scenario_b_genuine_swap, run_preplan
from .tape import (
    AbsTag,
    Beat,
    JourneyWitness,
    LoanContract,
    RulerBinding,
    RepairMethod,
    ReturnDecision,
    SegmentSheet,
    SealTag,
    TapeCase,
    TotalRule,
    adjudicate,
    build_base_sheet,
    iter_journeys,
    solve_for_total,
)

# 本地演练用的凭单绑定密钥（虚构，等价于退还口柜上的封签核验钥）。
PORT_KEY = b"tape-return-port::local-simulation::1797"

BOX_ID = "TB-RET-2026-1202-07"
SEAL_ID = "SEAL-TB07-7C41-9F3A"
RULER_SLOT = "甲"
RULER_PID = "P-D4"
REVERIFY_N = 5

# 换槽后的真实物理插入：P-D4 从旧台 INSERTION_B 的丁槽移到甲槽；
# 其余五支也一并重排。该排列下并行 5 拍码仍能把六槽全部唯一定名。
REVERIFY_INSERTION: Dict[str, str] = {
    "甲": "P-D4",  # 换过槽的另一支尺（旧台在丁）
    "乙": "P-A1",
    "丙": "P-F6",
    "丁": "P-B2",
    "戊": "P-E5",
    "己": "P-C3",
}

REVERIFY_RAWS: Dict[str, int] = {
    "甲": 170,   # 换槽后尺 P-D4 当天的实读整数（走 P-D4 自己的曲线）
    "乙": 150,
    "丙": 160,
    "丁": 140,
    "戊": 220,
    "己": 160,
}


# --------------------------------------------------------------------------
# 认证站 → 退还口：换槽核定与尺凭证
# --------------------------------------------------------------------------

def station_slot_change_run() -> Tuple[Any, Any]:
    """跑真实认证站：全新会话 + 换槽插入 + 预编 5 拍 + 重建 + 校准单。

    返回 ``(WorkedRun, CalibrationReport)``；两者都只使用签名校验过的
    记录，不读接线矩阵（与既有测试同一隔离保证）。
    """
    run = run_preplan(REVERIFY_INSERTION, Session.new(), "TAPE-RET-07-SLOTCHANGE")
    readings = [SlotReading(s, REVERIFY_RAWS[s]) for s in SLOT_LABELS]
    report = issue_report(readings, run.reconstruction, default_curves())
    return run, report


def ruler_binding_from_report(
    report: Any,
    reconstruction: Any,
    slot: str,
    n_marks: int,
    expected_pid: Optional[str] = None,
) -> RulerBinding:
    """把校准读数单上某槽的定名结果装配成退还口接受的尺归属凭证。

    只有重建已把该槽唯一定名、且读数单身份一致（必要时等于期望尺）
    时才 ``attribution_verified=True``；歧义槽/无名槽一律不核定。
    """
    line = next((ln for ln in report.lines if ln.slot == slot), None)
    pid = reconstruction.fixed.get(slot)
    identity = line.identity if line is not None else None
    verified = (
        reconstruction.complete
        and pid is not None
        and identity == pid
        and (expected_pid is None or pid == expected_pid)
    )
    ev = reconstruction.evidence.get(slot)
    reason = ""
    if not verified:
        if slot in reconstruction.ambiguous:
            reason = (
                f"槽 {slot} 存在不可消解歧义，候选="
                f"{list(reconstruction.ambiguous[slot])}；读数单不写名不换算，"
                "换槽归属不能核定"
            )
        elif pid is None:
            reason = f"槽 {slot} 未被本场签名记录唯一定名"
        else:
            reason = f"读数单身份 {identity} 与重建归属 {pid} 不一致"
    return RulerBinding(
        ruler_id=pid or identity or "未定名尺",
        slot=slot,
        N=n_marks,
        curve_revision=report.curve_revision,
        attribution_kind=ev.kind if ev is not None else "unresolved-raw-only",
        attribution_verified=bool(verified),
        station_raw=line.raw if line is not None else None,
        station_converted=line.converted if line is not None else None,
        basis=ev.as_dict() if ev is not None else None,
        reason=reason,
    )


# --------------------------------------------------------------------------
# 题面 N=4 标尺例
# --------------------------------------------------------------------------

def _textbook_ruler() -> RulerBinding:
    return RulerBinding(
        ruler_id="R-OLD-N4",
        slot="旧采样台·原槽",
        N=4,
        curve_revision="cal-n4-original",
        attribution_kind="named-rollcall-and-actual-read",
        attribution_verified=True,
        reason="原台凭具名点名与实读归槽并换算刻度（任务书给定的既有能力）",
    )


def loan_textbook_permissive() -> LoanContract:
    """客户借约：准许静检 0 与完整往复 8。"""
    return LoanContract(
        loan_id="JY-TEXT-N4-PERM",
        box_id="BOX-N4",
        methods=(
            RepairMethod("M-STATIC", "静检（全程不动）", TotalRule(totals=frozenset({0}))),
            RepairMethod("M-ROUND-1", "完整往复（去回各绕一圈）", TotalRule(totals=frozenset({8}))),
        ),
    )


def loan_textbook_round_only() -> LoanContract:
    """客户借约只准完整往复 8（原端点证下 T=0 即非准用行程）。"""
    return LoanContract(
        loan_id="JY-TEXT-N4-ROUNDONLY",
        box_id="BOX-N4",
        methods=(
            RepairMethod("M-ROUND-1", "完整往复（去回各绕一圈）", TotalRule(totals=frozenset({8}))),
        ),
    )


def textbook_case(
    loan: LoanContract,
    end_tag: AbsTag,
    *,
    box_id: str = "BOX-N4",
    seal_id: str = "SEAL-N4",
    ruler: Optional[RulerBinding] = None,
) -> TapeCase:
    beats = [
        Beat(0, 0, AbsTag("exact", value=0, tag_id="N4-TAG-START")),
        Beat(1, 0),
        Beat(2, 0, end_tag),
    ]
    segments = [
        SegmentSheet(0, "N4-JX-FRONT", -4, 4, "either"),
        SegmentSheet(1, "N4-JX-BACK", -4, 4, "either"),
    ]
    return TapeCase(
        case_id="TEXTBOOK-N4",
        box_id=box_id,
        N=4,
        beats=beats,
        segments=segments,
        loan=loan,
        seal=SealTag(seal_id, box_id, verified=True),
        ruler=ruler if ruler is not None else _textbook_ruler(),
    )


def textbook_exact_end_case(loan: Optional[LoanContract] = None) -> TapeCase:
    return textbook_case(
        loan or loan_textbook_permissive(),
        AbsTag("exact", value=0, tag_id="N4-TAG-END-EXACT"),
    )


def textbook_range_end_case(loan: Optional[LoanContract] = None) -> TapeCase:
    """末拍可信绝对位范围实际为 0..4（而非钉死 0）。"""
    return textbook_case(
        loan or loan_textbook_permissive(),
        AbsTag("range", lo=0, hi=4, tag_id="N4-TAG-END-RANGE04"),
    )


def textbook_wind_then_stop_witness(case: TapeCase) -> Optional[JourneyWitness]:
    """从全量枚举里挑题面点名的「一次单向绕圈后停住」T=4 实例：d=(+4,0)。"""
    for w in iter_journeys(case):
        if w.total == 4 and w.displacements == [4, 0]:
            return w
    return solve_for_total(case, 4)


# --------------------------------------------------------------------------
# 终验案件 TB-RET-07：N=5，正反转各异的四段多段单
# --------------------------------------------------------------------------

def reverify_beats() -> List[Beat]:
    return [
        Beat(0, 0, AbsTag("exact", value=0, tag_id="TB07-QC-PRE")),
        # 第 2 拍（b1）除余数 1 外，另有独立范围齿位签 [-1,11]：
        # 既容 p1=1（未绕圈）也容 p1=6（正转多走一整圈 N=5 余 1）。
        Beat(1, 1, AbsTag("range", lo=-1, hi=11, tag_id="TB07-QC-RNG-B1")),
        Beat(2, 2),
        Beat(3, 1),
        Beat(4, 0, AbsTag("exact", value=0, tag_id="TB07-QC-POST")),
    ]


def reverify_segments() -> List[SegmentSheet]:
    return [
        SegmentSheet(0, "TB07-GX-Z-01", 1, 7, "forward"),    # 正转单：+1..+7
        SegmentSheet(1, "TB07-GX-F-02", -11, -1, "reverse"),  # 反转单：-11..-1（宽区间，容绕圈）
        SegmentSheet(2, "TB07-GX-F-03", -12, 0, "reverse"),  # 反转单：-12..0
        SegmentSheet(3, "TB07-GX-Z-04", 0, 10, "forward"),   # 正转单：0..+10
    ]


def loan_self_strict() -> LoanContract:
    """自备借约·第一版：我（计量席/当班）先据已知工法登记的准用集合。

    只登记 T=10 的短程点检与 T=20 的标准往复；T=30 的加长绕圈行程
    不在其中——复验应据此留盒并交 T=30 实例。
    """
    return LoanContract(
        loan_id="JY-TB07-SELF-01",
        box_id=BOX_ID,
        methods=(
            RepairMethod(
                "TB07-GF-DJ01",
                "短程点检工法",
                TotalRule(totals=frozenset({10})),
                note="该工法登记只接受总格数 10（各段取短位移的相容行程）",
            ),
            RepairMethod(
                "TB07-GF-WF02",
                "标准往复工法",
                TotalRule(totals=frozenset({20})),
                note="该工法登记接受总格数 20（含一次宽区间绕圈分支）",
            ),
        ),
    )


def loan_self_complete() -> LoanContract:
    """自备借约·补全版：管库人持该盒借约的全部检修工法。

    追加「加长绕圈工法」接受 T=30；此时每个可达总数都被覆盖。
    """
    return LoanContract(
        loan_id="JY-TB07-SELF-02-FULL",
        box_id=BOX_ID,
        methods=(
            RepairMethod("TB07-GF-DJ01", "短程点检工法", TotalRule(totals=frozenset({10}))),
            RepairMethod("TB07-GF-WF02", "标准往复工法", TotalRule(totals=frozenset({20}))),
            RepairMethod(
                "TB07-GF-JQ03",
                "加长绕圈工法",
                TotalRule(totals=frozenset({30})),
                note="宽区间内多绕整圈的加长检修工法，登记接受总格数 30",
            ),
        ),
    )


def reverify_tape_case(loan: LoanContract, ruler: Optional[RulerBinding] = None) -> TapeCase:
    return TapeCase(
        case_id="REVERIFY-TB07",
        box_id=BOX_ID,
        N=REVERIFY_N,
        beats=reverify_beats(),
        segments=reverify_segments(),
        loan=loan,
        seal=SealTag(SEAL_ID, BOX_ID, verified=True),
        ruler=ruler,
    )


@dataclass
class ReverifyBundle:
    station_run: Any
    calibration_report: Any
    ruler_binding: RulerBinding
    strict_case: TapeCase
    strict_decision: ReturnDecision
    full_case: TapeCase
    full_decision: ReturnDecision
    base_sheet: Any


def build_reverify_bundle(port_key: bytes = PORT_KEY) -> ReverifyBundle:
    """装配并裁决终验案件的两个借约版本（同一底单、同一封签、同一尺）。"""
    run, report = station_slot_change_run()
    recon = run.reconstruction
    assert recon.complete, f"换槽重建未全定名: ambiguous={recon.ambiguous}"
    assert recon.fixed[RULER_SLOT] == RULER_PID

    binding = ruler_binding_from_report(
        report, recon, RULER_SLOT, REVERIFY_N, expected_pid=RULER_PID
    )
    assert binding.attribution_verified, binding.reason

    strict_case = reverify_tape_case(loan_self_strict(), binding)
    full_case = reverify_tape_case(loan_self_complete(), binding)

    # 底单只算一次、两版借约复用（几个班反复查同一盒的做法）。
    sheet = build_base_sheet(strict_case)
    assert sheet.totals == [10, 20, 30]

    strict_decision = adjudicate(strict_case, port_key)
    full_decision = adjudicate(full_case, port_key)
    return ReverifyBundle(
        station_run=run,
        calibration_report=report,
        ruler_binding=binding,
        strict_case=strict_case,
        strict_decision=strict_decision,
        full_case=full_case,
        full_decision=full_decision,
        base_sheet=sheet,
    )


# --------------------------------------------------------------------------
# 闸门自检夹具
# --------------------------------------------------------------------------

def gate_ambiguous_swap_decision() -> ReturnDecision:
    """场景B：甲/乙真歧义（A1/B2 对调）→ 尺归属不能核定 → 待查。"""
    run_b = scenario_b_genuine_swap()
    rep_b = issue_report(run_b.readings(RAWS), run_b.reconstruction, default_curves())
    binding = ruler_binding_from_report(rep_b, run_b.reconstruction, "甲", 4, expected_pid="P-A1")
    assert not binding.attribution_verified
    case = textbook_exact_end_case(loan_textbook_permissive())
    # 换成歧义槽的尺凭证（N=4 与题面案件一致）。
    case.ruler = binding
    return adjudicate(case, PORT_KEY)


def gate_stale_slot_table_decision() -> ReturnDecision:
    """沿用旧台槽号总表的尺归属，未在本场换槽核定中复验 → 待查。"""
    stale_binding = RulerBinding(
        ruler_id="P-A1",
        slot="甲",
        N=REVERIFY_N,
        curve_revision="cal-2026-11-28",
        attribution_kind="old-bed-slot-table",
        attribution_verified=False,
        reason="旧台总表记甲槽=P-A1；本场换槽核定甲槽实为 P-D4，旧归属不得作为本盒依据",
    )
    case = reverify_tape_case(loan_self_complete(), stale_binding)
    return adjudicate(case, PORT_KEY)


def _verified_reverify_ruler() -> RulerBinding:
    run, report = station_slot_change_run()
    return ruler_binding_from_report(report, run.reconstruction, RULER_SLOT, REVERIFY_N, RULER_PID)


def gate_seal_mismatch_decision() -> ReturnDecision:
    """数学相容、借约全覆盖，但封签属于另一只盒 → 封签闸门拦截。"""
    case = reverify_tape_case(loan_self_complete(), _verified_reverify_ruler())
    case.seal = SealTag("SEAL-OTHER-BOX", "TB-OTHER-9999", verified=True)
    return adjudicate(case, PORT_KEY)


def gate_tampered_seal_decision() -> ReturnDecision:
    case = reverify_tape_case(loan_self_complete(), _verified_reverify_ruler())
    case.seal = SealTag(SEAL_ID, BOX_ID, verified=False, tampered=True)
    return adjudicate(case, PORT_KEY)


def gate_contradiction_decision() -> ReturnDecision:
    """两段都只准正转且区间过窄，起终绝对位却都证 0 → 读数矛盾。"""
    case = TapeCase(
        case_id="GATE-CONTRADICTION",
        box_id="TB-GATE-BAD",
        N=4,
        beats=[
            Beat(0, 0, AbsTag("exact", value=0, tag_id="G-PRE")),
            Beat(1, 0),
            Beat(2, 0, AbsTag("exact", value=0, tag_id="G-POST")),
        ],
        segments=[
            SegmentSheet(0, "G-JX-A", 1, 2, "forward"),
            SegmentSheet(1, "G-JX-B", 1, 2, "forward"),
        ],
        loan=LoanContract(
            "JY-GATE",
            "TB-GATE-BAD",
            (RepairMethod("M-ANY", "任意", TotalRule(ranges=((0, 99),))),),
        ),
        seal=SealTag("SEAL-GATE-BAD", "TB-GATE-BAD"),
        ruler=_textbook_ruler(),
    )
    return adjudicate(case, PORT_KEY)


def gate_missing_read_decision() -> ReturnDecision:
    """某拍缺读数格 → 待查（不硬猜）。"""
    case = textbook_exact_end_case()
    case.beats[1] = Beat(1, None)
    return adjudicate(case, PORT_KEY)


def gate_missing_interval_decision() -> ReturnDecision:
    """工序单未经校验 → 待查。"""
    case = textbook_exact_end_case()
    case.segments[0] = SegmentSheet(0, "N4-JX-FRONT", -4, 4, "either", verified=False)
    return adjudicate(case, PORT_KEY)


GATE_FIXTURES = [
    ("真歧义对调（场景B 甲/乙 A1↔B2）", gate_ambiguous_swap_decision),
    ("沿用旧台槽号总表", gate_stale_slot_table_decision),
    ("封签属另一只盒", gate_seal_mismatch_decision),
    ("封签被拆动/未核验", gate_tampered_seal_decision),
    ("读数矛盾（双正转窄区间+起终为0）", gate_contradiction_decision),
    ("缺读格", gate_missing_read_decision),
    ("工序单未校验", gate_missing_interval_decision),
]
