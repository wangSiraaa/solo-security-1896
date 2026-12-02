"""样带退还口：卷轴行程重建与借约销账裁决（本地演练，纯标准库）。

领域模型（对应任务书的计量规则）
--------------------------------

* 新卷轴每圈 ``N`` 格，拍点报的是 ``0..N-1`` 的整数余数：绝对齿位
  ``p_i`` 满足 ``p_i % N == residue_i``（Python 取模对负齿位同样给出
  非负余数）。
* 检修前后可另取得**独立核验的绝对齿位凭签**：精确签 ``p_i == x``，
  或范围签 ``lo <= p_i <= hi``。凭签本身带核验状态；未核验的凭签不作数。
* 相邻两拍之间有一张经校验的工序单，规定有符号位移的闭整数区间
  ``d_j = p_{j+1} - p_j in [lo_j, hi_j]``。段内运动单向，所以该段
  实际走的格数是 ``|d_j|``；整次旅程的总格数
  ``T = sum_j |d_j|``。
* 缺了应到的换槽归属、读点余数或工序区间，裁决只能是「待查」；
  证据齐全但不存在任何相容行程是「读数矛盾」，同样不能销账。
* 借约登记若干准用工法，每个工法登记自己能接受的总格数集合。
  只有当**每一种相容行程**（等价地：每个可达总数都被至少一个工法
  接受）且实物封签确属该盒时，才能销掉保管责任；否则留盒，并随退单
  交一个落在所有准用工法之外的相容行程实例。

两条求解路线都在本模块内：

1. :func:`build_base_sheet` —— 逐拍合并「能到的绝对位 + 累计格数」，
   为每个可达总数留一条完整来路（底单），并记清可达区间内的空档。
   几个班反复查同一盒时先算全、可复用。
2. :func:`solve_for_total` / :func:`iter_journeys` —— 保留每段带符号
   整数位移与绝对值约束，按管库人指定总数或「找非准用走法」再解整程。

两条路线在测试里对随机小例做了穷举交叉核对。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, Iterator, List, Optional, Sequence, Tuple

from .crypto import mac, verify_mac

# --------------------------------------------------------------------------
# 证据输入
# --------------------------------------------------------------------------

DIRECTIONS = ("forward", "reverse", "either")
STATUS_RELEASED = "released"                # 销账：旧盒可还
STATUS_HELD_UNCOVERED = "held_uncovered"     # 留盒：存在非准用相容行程
STATUS_CONTRADICTION = "contradiction"       # 读数矛盾，不能销账
STATUS_SEAL_BLOCKED = "seal_blocked"         # 封签不属该盒 / 未核验
STATUS_PENDING = "pending_investigation"     # 待查：归属/读点/区间/借约缺失

STATUS_TEXT = {
    STATUS_RELEASED: "准予销账（全部相容行程均落入准用工法，封签属盒）",
    STATUS_HELD_UNCOVERED: "留盒退单（存在不被任何准用工法接受的相容行程）",
    STATUS_CONTRADICTION: "读数矛盾（证据齐全但无相容行程，不能销账）",
    STATUS_SEAL_BLOCKED: "封签核验未过（实物封签不确属该盒，不能销账）",
    STATUS_PENDING: "列待查（缺应到的归属、读点、区间或借约）",
}


class ContradictionError(ValueError):
    """证据齐全但约束无解（读数矛盾）。"""

    def __init__(self, detail: str, domains: Optional[List[List[int]]] = None):
        super().__init__(detail)
        self.detail = detail
        self.domains = domains


@dataclass(frozen=True)
class AbsTag:
    """独立核验的绝对齿位凭签。

    kind="exact" 时给 ``value``；kind="range" 时给 ``lo``/``hi``。
    ``verified=False`` 表示凭签本身未通过独立核验，不能作为约束。
    """

    kind: str = "exact"  # "exact" | "range"
    value: Optional[int] = None
    lo: Optional[int] = None
    hi: Optional[int] = None
    verified: bool = True
    tag_id: str = ""

    def bounds(self) -> Tuple[Optional[int], Optional[int]]:
        if not self.verified:
            return None, None
        if self.kind == "exact":
            return self.value, self.value
        return self.lo, self.hi

    def as_dict(self) -> Dict[str, Any]:
        return {
            "kind": self.kind,
            "value": self.value,
            "lo": self.lo,
            "hi": self.hi,
            "verified": self.verified,
            "tag_id": self.tag_id,
        }


@dataclass(frozen=True)
class Beat:
    """一个读点（拍）。``residue=None`` 表示缺读格。"""

    index: int
    residue: Optional[int]
    abs_tag: Optional[AbsTag] = None

    def as_dict(self) -> Dict[str, Any]:
        return {
            "index": self.index,
            "residue": self.residue,
            "abs_tag": self.abs_tag.as_dict() if self.abs_tag else None,
        }


@dataclass(frozen=True)
class SegmentSheet:
    """相邻两拍之间经校验的工序单：有符号位移闭整数区间。"""

    index: int
    sheet_id: str
    lo: int
    hi: int
    direction: str = "either"  # forward=正转, reverse=反转, either=单向但方向不限
    verified: bool = True

    def __post_init__(self) -> None:
        if not isinstance(self.lo, int) or not isinstance(self.hi, int):
            raise ValueError(f"段 {self.index} 区间端点必须是整数")
        if self.lo > self.hi:
            raise ValueError(f"工序单 {self.sheet_id} 区间为空: [{self.lo},{self.hi}]")
        if self.direction not in DIRECTIONS:
            raise ValueError(f"未知方向 {self.direction!r}")

    def distance_range(self) -> Tuple[int, int]:
        """该段 ``|d|`` 能取到的整数范围（段内单向，距离=|位移|）。"""
        if self.lo <= 0 <= self.hi:
            return 0, max(abs(self.lo), abs(self.hi))
        return min(abs(self.lo), abs(self.hi)), max(abs(self.lo), abs(self.hi))

    def label_conflict(self) -> Optional[str]:
        """方向标签与区间符号明显打架时给出提示（区间本身仍是硬约束）。"""
        if self.direction == "forward" and self.hi < 0:
            return f"{self.sheet_id} 标正转但区间 [{self.lo},{self.hi}] 全为负"
        if self.direction == "reverse" and self.lo > 0:
            return f"{self.sheet_id} 标反转但区间 [{self.lo},{self.hi}] 全为正"
        return None

    def as_dict(self) -> Dict[str, Any]:
        return {
            "index": self.index,
            "sheet_id": self.sheet_id,
            "lo": self.lo,
            "hi": self.hi,
            "direction": self.direction,
            "verified": self.verified,
        }


@dataclass(frozen=True)
class SealTag:
    """实物封签；``box_id`` 必须与样带盒一致才算「封签确属该盒」。"""

    seal_id: str
    box_id: str
    verified: bool = True
    tampered: bool = False

    @property
    def belongs_to_box(self) -> bool:
        return self.verified and not self.tampered and bool(self.seal_id)

    def as_dict(self) -> Dict[str, Any]:
        return {
            "seal_id": self.seal_id,
            "box_id": self.box_id,
            "verified": self.verified,
            "tampered": self.tampered,
            "belongs_to_box": self.belongs_to_box,
        }


@dataclass(frozen=True)
class RulerBinding:
    """换槽核定后，这支尺（探头身份 + 物理槽 + 刻度修订）的归属凭证。

    由采样站的签名记录重建结果与校准读数单装配（见
    ``tape_scenarios.ruler_binding_from_station``）；退还口只接受
    ``attribution_verified=True`` 的绑定。
    """

    ruler_id: str
    slot: str
    N: int
    curve_revision: str
    attribution_kind: str = ""
    attribution_verified: bool = False
    station_raw: Optional[int] = None
    station_converted: Optional[float] = None
    basis: Optional[Dict[str, Any]] = None
    reason: str = ""

    def as_dict(self) -> Dict[str, Any]:
        return {
            "ruler_id": self.ruler_id,
            "slot": self.slot,
            "marks_per_turn_N": self.N,
            "curve_revision": self.curve_revision,
            "attribution_kind": self.attribution_kind,
            "attribution_verified": self.attribution_verified,
            "station_raw": self.station_raw,
            "station_converted": self.station_converted,
            "basis": self.basis,
            "reason": self.reason,
        }


# --------------------------------------------------------------------------
# 借约：准用工法与各自接受的总格数
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class TotalRule:
    """一个工法登记可接受的总格数：显式集合与/或闭区间并集。"""

    totals: frozenset = field(default_factory=frozenset)
    ranges: Tuple[Tuple[int, int], ...] = ()

    def allows(self, total: int) -> bool:
        return total in self.totals or any(lo <= total <= hi for lo, hi in self.ranges)

    def describe(self) -> str:
        parts = []
        if self.totals:
            parts.append("{" + ",".join(str(t) for t in sorted(self.totals)) + "}")
        for lo, hi in self.ranges:
            parts.append(f"[{lo},{hi}]" if lo != hi else f"{{{lo}}}")
        return "∪".join(parts) or "∅"

    def as_dict(self) -> Dict[str, Any]:
        return {
            "totals": sorted(self.totals),
            "ranges": [list(r) for r in self.ranges],
            "accepted": sorted(self.accepted_totals),
        }

    @property
    def accepted_totals(self) -> set:
        out = set(self.totals)
        for lo, hi in self.ranges:
            out.update(range(lo, hi + 1))
        return out


@dataclass(frozen=True)
class RepairMethod:
    method_id: str
    name: str
    rule: TotalRule
    note: str = ""

    def as_dict(self) -> Dict[str, Any]:
        d = {
            "method_id": self.method_id,
            "name": self.name,
            "accepted": self.rule.as_dict(),
        }
        if self.note:
            d["note"] = self.note
        return d


@dataclass(frozen=True)
class LoanContract:
    """该盒借约准许的全部检修工法。"""

    loan_id: str
    box_id: str
    methods: Tuple[RepairMethod, ...]

    def covering_methods(self, total: int) -> List[str]:
        return [m.method_id for m in self.methods if m.rule.allows(total)]

    def covers(self, total: int) -> bool:
        return any(m.rule.allows(total) for m in self.methods)

    def as_dict(self) -> Dict[str, Any]:
        return {
            "loan_id": self.loan_id,
            "box_id": self.box_id,
            "methods": [m.as_dict() for m in self.methods],
        }

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "LoanContract":
        methods = []
        for m in d["methods"]:
            rule = TotalRule(
                totals=frozenset(int(t) for t in m.get("totals", m.get("accepted", {}).get("totals", []))),
                ranges=tuple((int(a), int(b)) for a, b in m.get("ranges", m.get("accepted", {}).get("ranges", []))),
            )
            methods.append(RepairMethod(m["method_id"], m["name"], rule, m.get("note", "")))
        return cls(d["loan_id"], d["box_id"], tuple(methods))


# --------------------------------------------------------------------------
# 样带盒案件
# --------------------------------------------------------------------------

@dataclass
class TapeCase:
    box_id: str
    N: int
    beats: List[Beat]
    segments: List[SegmentSheet]
    loan: Optional[LoanContract] = None
    seal: Optional[SealTag] = None
    ruler: Optional[RulerBinding] = None
    case_id: str = ""

    def structural_issues(self) -> List[str]:
        issues: List[str] = []
        if not isinstance(self.N, int) or self.N < 2:
            issues.append(f"N 必须是 >=2 的整数，得到 {self.N!r}")
        if len(self.beats) != len(self.segments) + 1:
            issues.append(
                f"拍点数 {len(self.beats)} 与工序段数 {len(self.segments)} 不匹配"
                "（应为 段数=拍数-1）"
            )
        for i, b in enumerate(self.beats):
            if b.index != i:
                issues.append(f"拍点序号不连续: 位置 {i} 的 index={b.index}")
            if b.residue is not None and not (0 <= b.residue < self.N):
                issues.append(f"第 {i} 拍余数 {b.residue} 不在 0..N-1")
            tag = b.abs_tag
            if tag is not None and tag.verified:
                if tag.kind == "range" and not (tag.lo is not None and tag.hi is not None and tag.lo <= tag.hi):
                    issues.append(f"第 {i} 拍范围凭签区间非法")
                # 凭签与同拍余数是否同余属于约束求解（矛盾），不在此报结构问题。
        for j, s in enumerate(self.segments):
            if s.index != j:
                issues.append(f"工序段序号不连续: 位置 {j} 的 index={s.index}")
            conflict = s.label_conflict()
            if conflict:
                issues.append(conflict)
        return issues

    def as_dict(self) -> Dict[str, Any]:
        return {
            "case_id": self.case_id,
            "box_id": self.box_id,
            "N": self.N,
            "beats": [b.as_dict() for b in self.beats],
            "segments": [s.as_dict() for s in self.segments],
            "loan": self.loan.as_dict() if self.loan else None,
            "seal": self.seal.as_dict() if self.seal else None,
            "ruler": self.ruler.as_dict() if self.ruler else None,
        }


# --------------------------------------------------------------------------
# 行程见证与底单
# --------------------------------------------------------------------------

@dataclass
class JourneyWitness:
    """一条相容的完整绝对齿位序列及其逐段带符号位移。"""

    total: int
    abs_positions: List[int]
    displacements: List[int]
    distances: List[int]
    path_count: int = 1

    def check(self, N: int, beats: Sequence[Beat], segments: Sequence[SegmentSheet]) -> bool:
        """独立复核一条见证是否真的满足全部约束（供凭单自证）。"""
        if len(self.abs_positions) != len(beats):
            return False
        if len(self.displacements) != len(segments):
            return False
        if sum(self.distances) != self.total:
            return False
        p = self.abs_positions
        for i, b in enumerate(beats):
            if b.residue is not None and p[i] % N != b.residue:
                return False
            tag = b.abs_tag
            if tag is not None and tag.verified:
                lo, hi = tag.bounds()
                if lo is None or not (lo <= p[i] <= hi):
                    return False
        for j, s in enumerate(segments):
            d = p[j + 1] - p[j]
            if d != self.displacements[j]:
                return False
            if not (s.lo <= d <= s.hi):
                return False
            if abs(d) != self.distances[j]:
                return False
        return True

    def as_dict(self) -> Dict[str, Any]:
        return {
            "total_grids": self.total,
            "absolute_positions": list(self.abs_positions),
            "signed_displacements": list(self.displacements),
            "segment_distances": list(self.distances),
            "represented_paths": self.path_count,
        }


@dataclass
class BaseSheet:
    """逐拍合并得到的底单：每个可达总数一条来路 + 空档清单。"""

    N: int
    totals: List[int]
    witnesses: Dict[int, JourneyWitness]
    path_counts: Dict[int, int]
    gaps: List[int]
    domains: List[List[int]]
    gauge_applied: bool
    gauge_note: str = ""

    @property
    def min_total(self) -> Optional[int]:
        return self.totals[0] if self.totals else None

    @property
    def max_total(self) -> Optional[int]:
        return self.totals[-1] if self.totals else None

    def witness_for(self, total: int) -> Optional[JourneyWitness]:
        return self.witnesses.get(total)

    def as_dict(self) -> Dict[str, Any]:
        return {
            "lead": "样带退还口 · 逐拍合并底单（每个可达总数保留一条来路）",
            "N": self.N,
            "reachable_totals": list(self.totals),
            "min_total": self.min_total,
            "max_total": self.max_total,
            "gaps_in_range": list(self.gaps),
            "gauge_applied": self.gauge_applied,
            "gauge_note": self.gauge_note,
            "beat_domains": self.domains,
            "routes": [self.witnesses[t].as_dict() for t in self.totals],
            "path_counts_by_total": {str(t): self.path_counts[t] for t in self.totals},
        }


# --------------------------------------------------------------------------
# 约束域传播（把无限齿位压成有限候选，结论对整数约束是可靠的包络）
# --------------------------------------------------------------------------

_INF = 10 ** 12


def propagate_bounds(case: TapeCase) -> Tuple[List[Optional[int]], List[Optional[int]], bool, str]:
    """在链状差分约束上做不动点区间传播。

    返回每拍绝对位的 ``(lower, upper)``（None 表示该侧无界）以及是否
    施加了平移规范（所有拍都没有绝对凭签时，整体平移 N 的整数倍不改变
    余数、位移与总格数，故把首拍规范到其余数）。
    """

    beats = case.beats
    segs = case.segments
    n = len(beats)
    lower: List[Optional[int]] = [None] * n
    upper: List[Optional[int]] = [None] * n

    for i, b in enumerate(beats):
        if b.abs_tag is not None and b.abs_tag.verified:
            lo, hi = b.abs_tag.bounds()
            lower[i], upper[i] = lo, hi

    gauge = False
    note = ""
    if all(b.abs_tag is None or not b.abs_tag.verified for b in beats):
        # 没有任何有效绝对锚点：平移规范，仅为给出具体绝对序列。
        r0 = beats[0].residue
        anchor = r0 if r0 is not None else 0
        lower[0] = upper[0] = anchor
        gauge = True
        note = (
            "全程无有效绝对齿位凭签；绝对位存在整体平移 N 整数倍的规范自由度，"
            f"已将首拍规范为 {anchor}（=首拍余数）。位移向量与总格数不受影响。"
        )

    # 不动点松弛：p_{j+1}-p_j ∈ [lo_j, hi_j]
    for _ in range(100000):
        changed = False
        for j, s in enumerate(segs):
            if lower[j] is not None:
                v = lower[j] + s.lo
                if lower[j + 1] is None or v > lower[j + 1]:
                    lower[j + 1] = v
                    changed = True
            if upper[j] is not None:
                v = upper[j] + s.hi
                if upper[j + 1] is None or v < upper[j + 1]:
                    upper[j + 1] = v
                    changed = True
            if lower[j + 1] is not None:
                v = lower[j + 1] - s.hi
                if lower[j] is None or v > lower[j]:
                    lower[j] = v
                    changed = True
            if upper[j + 1] is not None:
                v = upper[j + 1] - s.lo
                if upper[j] is None or v < upper[j]:
                    upper[j] = v
                    changed = True
        if not changed:
            break
    else:  # pragma: no cover - 区间很小，不可能触顶
        raise ContradictionError("区间传播未收敛")

    return lower, upper, gauge, note


def beat_domains(case: TapeCase) -> Tuple[List[List[int]], bool, str]:
    """每拍满足凭签包络与同余余数的全部候选绝对齿位。"""
    lower, upper, gauge, note = propagate_bounds(case)
    domains: List[List[int]] = []
    for i, b in enumerate(case.beats):
        lo = lower[i] if lower[i] is not None else -_INF
        hi = upper[i] if upper[i] is not None else _INF
        if lo > hi:
            raise ContradictionError(f"第 {i} 拍绝对位包络为空 [{lo},{hi}]")
        xs = [
            x
            for x in range(lo, hi + 1)
            if b.residue is None or x % case.N == b.residue
        ]
        if not xs:
            raise ContradictionError(
                f"第 {i} 拍在包络 [{lo},{hi}] 内没有与余数 {b.residue}（N={case.N}）"
                "相容的绝对齿位",
                domains=domains + [xs],
            )
        domains.append(xs)
    return domains, gauge, note


# --------------------------------------------------------------------------
# 路线一：逐拍合并 DP（底单）
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class _Link:
    prev_key: Optional[Tuple[int, int]]
    displacement: int


def build_base_sheet(case: TapeCase) -> BaseSheet:
    """逐拍合并可达 ``(绝对位, 累计格数)`` 状态，为每个总数留一条来路。"""
    domains, gauge, note = beat_domains(case)
    segs = case.segments

    # layers[i]: 到达第 i 拍各 (pos, total) 状态的来路链接
    layers: List[Dict[Tuple[int, int], _Link]] = [
        {(p, 0): _Link(None, 0) for p in domains[0]}
    ]
    counts: List[Dict[Tuple[int, int], int]] = [
        {(p, 0): 1 for p in domains[0]}
    ]

    for j, sheet in enumerate(segs):
        prev_layer = layers[-1]
        prev_counts = counts[-1]
        next_domain = set(domains[j + 1])
        cur_layer: Dict[Tuple[int, int], _Link] = {}
        cur_counts: Dict[Tuple[int, int], int] = {}
        for (p, t), _link in prev_layer.items():
            for d in range(sheet.lo, sheet.hi + 1):
                q = p + d
                if q not in next_domain:
                    continue
                nt = t + abs(d)
                key = (q, nt)
                if key not in cur_layer:
                    cur_layer[key] = _Link(prev_key=(p, t), displacement=d)
                cur_counts[key] = cur_counts.get(key, 0) + prev_counts[(p, t)]
        if not cur_layer:
            raise ContradictionError(
                f"第 {j + 1} 段（工序单 {sheet.sheet_id}，区间 "
                f"[{sheet.lo},{sheet.hi}]）后没有任何可达状态：读数与工序单矛盾",
                domains=domains,
            )
        layers.append(cur_layer)
        counts.append(cur_counts)

    final = layers[-1]
    final_counts = counts[-1]

    totals_set = {t for (_p, t) in final}
    totals = sorted(totals_set)
    path_counts: Dict[int, int] = {}
    for (p, t), c in final_counts.items():
        path_counts[t] = path_counts.get(t, 0) + c

    # 每个总数选一条确定性来路（按 (总数, 末位) 排序的首个终态回溯）。
    witnesses: Dict[int, JourneyWitness] = {}
    for t in totals:
        key = min(k for k in final if k[1] == t)
        positions: List[int] = []
        displacements: List[int] = []
        cur_key: Optional[Tuple[int, int]] = key
        for i in range(len(layers) - 1, 0, -1):
            link = layers[i][cur_key]  # type: ignore[index]
            positions.append(cur_key[0])  # type: ignore[index]
            displacements.append(link.displacement)
            cur_key = link.prev_key
        positions.append(cur_key[0])  # type: ignore[index]
        positions.reverse()
        displacements.reverse()
        distances = [abs(d) for d in displacements]
        wit = JourneyWitness(
            total=t,
            abs_positions=positions,
            displacements=displacements,
            distances=distances,
            path_count=path_counts[t],
        )
        assert wit.check(case.N, case.beats, case.segments)
        witnesses[t] = wit

    tmin, tmax = totals[0], totals[-1]
    gaps = [t for t in range(tmin, tmax + 1) if t not in totals_set]
    return BaseSheet(
        N=case.N,
        totals=totals,
        witnesses=witnesses,
        path_counts=path_counts,
        gaps=gaps,
        domains=domains,
        gauge_applied=gauge,
        gauge_note=note,
    )


# --------------------------------------------------------------------------
# 路线二：保留带符号位移的按需整程求解 / 全行程枚举
# --------------------------------------------------------------------------

def iter_journeys(case: TapeCase) -> Iterator[JourneyWitness]:
    """穷举所有满足约束的完整行程（位移向量 DFS），逐条产出见证。

    与 :func:`build_base_sheet` 的合并 DP 相互独立，供交叉核对与
    「找一条不落在任何准用工法里的走法」使用。
    """
    domains, _gauge, _note = beat_domains(case)
    segs = case.segments
    m = len(segs)
    next_domain = [set(d) for d in domains]

    def dfs(j: int, p: int, total: int, ds: List[int], ps: List[int]) -> Iterator[JourneyWitness]:
        if j == m:
            yield JourneyWitness(total, list(ps), list(ds), [abs(d) for d in ds], 1)
            return
        sheet = segs[j]
        for d in range(sheet.lo, sheet.hi + 1):
            q = p + d
            if q not in next_domain[j + 1]:
                continue
            ds.append(d)
            ps.append(q)
            yield from dfs(j + 1, q, total + abs(d), ds, ps)
            ds.pop()
            ps.pop()

    for p0 in domains[0]:
        yield from dfs(0, p0, 0, [], [p0])


def solve_for_total(case: TapeCase, target: int) -> Optional[JourneyWitness]:
    """指定总数时直接解整程：存在则交一条完整绝对齿位序列，否则 None。

    这是与 DP 底单相互独立的按需路线（带符号位移 + 绝对值约束 DFS）。
    """
    if target < 0:
        return None
    domains, _gauge, _note = beat_domains(case)
    segs = case.segments
    m = len(segs)
    next_domain = [set(d) for d in domains]
    dist_lo: List[int] = []
    dist_hi: List[int] = []
    for s in segs:
        dl, dh = s.distance_range()
        dist_lo.append(dl)
        dist_hi.append(dh)
    suffix_min = [0] * (m + 1)
    suffix_max = [0] * (m + 1)
    for j in range(m - 1, -1, -1):
        suffix_min[j] = suffix_min[j + 1] + dist_lo[j]
        suffix_max[j] = suffix_max[j + 1] + dist_hi[j]
    if target < suffix_min[0] or target > suffix_max[0]:
        return None

    found: Optional[JourneyWitness] = None

    def dfs(j: int, p: int, total: int, ds: List[int], ps: List[int]) -> None:
        nonlocal found
        if found is not None:
            return
        if j == m:
            if total == target:
                found = JourneyWitness(target, list(ps), list(ds), [abs(d) for d in ds], 1)
            return
        sheet = segs[j]
        for d in range(sheet.lo, sheet.hi + 1):
            nt = total + abs(d)
            if nt + suffix_min[j + 1] > target or nt + suffix_max[j + 1] < target:
                continue
            q = p + d
            if q not in next_domain[j + 1]:
                continue
            ds.append(d)
            ps.append(q)
            dfs(j + 1, q, nt, ds, ps)
            ds.pop()
            ps.pop()
            if found is not None:
                return

    for p0 in domains[0]:
        dfs(0, p0, 0, [], [p0])
        if found is not None:
            break
    return found


# --------------------------------------------------------------------------
# 证据齐备性检查（待查闸门）
# --------------------------------------------------------------------------

@dataclass
class EvidenceCheck:
    ok: bool
    pending_codes: List[str]
    findings: List[str]


def check_evidence(case: TapeCase) -> EvidenceCheck:
    codes: List[str] = []
    findings: List[str] = []

    issues = case.structural_issues()
    for msg in issues:
        findings.append(msg)
    if any("不匹配" in m or "序号" in m or "N 必须" in m or "不在 0..N-1" in m
           or "区间非法" in m for m in issues):
        codes.append("malformed_record")

    ruler = case.ruler
    if ruler is None:
        codes.append("missing_ruler_attribution")
        findings.append("缺少换槽后的尺/探头归属凭证（采样站未核定）")
    elif not ruler.attribution_verified:
        codes.append("missing_ruler_attribution")
        findings.append(f"换槽归属未核定：{ruler.reason or '重建未唯一定名'}")
    elif ruler.N != case.N:
        codes.append("ruler_scale_mismatch")
        findings.append(
            f"尺的每圈格数 N={ruler.N} 与卷轴案件 N={case.N} 不一致，"
            "换槽后的尺与本盒卷轴刻度未对上"
        )

    for i, b in enumerate(case.beats):
        if b.residue is None:
            codes.append("missing_read_point")
            findings.append(f"第 {i} 拍缺应到的刻度读数（缺读格）")
        tag = b.abs_tag
        if tag is not None and not tag.verified:
            # 未核验凭签等同没有该锚点；余数读数仍在，不构成缺读点。
            findings.append(f"第 {i} 拍绝对齿位凭签 {tag.tag_id or ''} 未通过独立核验，已忽略")

    for s in case.segments:
        if not s.verified:
            codes.append("missing_interval_sheet")
            findings.append(f"段 {s.index} 工序单 {s.sheet_id} 未经校验")

    if case.loan is None:
        codes.append("missing_loan_contract")
        findings.append("管库人未持该盒借约（无准用工法登记）")
    elif case.loan.box_id != case.box_id:
        codes.append("loan_box_mismatch")
        findings.append(f"借约 {case.loan.loan_id} 登记盒号 {case.loan.box_id} 与案件盒号 {case.box_id} 不符")

    if case.seal is None:
        findings.append("未见实物封签记录")
    return EvidenceCheck(not codes, codes, findings)


# --------------------------------------------------------------------------
# 裁决与凭单
# --------------------------------------------------------------------------

@dataclass
class ReturnDecision:
    status: str
    status_text: str
    box_id: str
    evidence: EvidenceCheck
    sheet: Optional[BaseSheet]
    coverage: Dict[int, List[str]]
    uncovered: List[JourneyWitness]
    seal_ok: bool
    findings: List[str]
    voucher: Dict[str, Any]

    def as_dict(self) -> Dict[str, Any]:
        return self.voucher


def adjudicate(case: TapeCase, port_key: Optional[bytes] = None) -> ReturnDecision:
    """在真实退还口对一盒样带做完整复验，出具卷动凭单/退单裁决。"""
    evidence = check_evidence(case)
    findings = list(evidence.findings)

    sheet: Optional[BaseSheet] = None
    contradiction: Optional[ContradictionError] = None
    if "missing_read_point" not in evidence.pending_codes and "malformed_record" not in evidence.pending_codes:
        try:
            sheet = build_base_sheet(case)
        except ContradictionError as exc:
            contradiction = exc
            findings.append("读数矛盾：" + exc.detail)

    coverage: Dict[int, List[str]] = {}
    uncovered: List[JourneyWitness] = []
    if sheet is not None and case.loan is not None and case.loan.box_id == case.box_id:
        for t in sheet.totals:
            coverage[t] = case.loan.covering_methods(t)
            if not coverage[t]:
                uncovered.append(sheet.witnesses[t])

    seal_ok = bool(case.seal is not None and case.seal.belongs_to_box and case.seal.box_id == case.box_id)
    if case.seal is None:
        findings.append("封签缺失：无法确认实物封签确属该盒")
    elif not seal_ok:
        findings.append(
            f"封签 {case.seal.seal_id} 不属于盒 {case.box_id}"
            f"（封签盒号={case.seal.box_id}，verified={case.seal.verified}，tampered={case.seal.tampered}）"
        )

    # 状态优先级：待查 > 矛盾 > 封签 > 非准用行程 > 可销账
    if evidence.pending_codes:
        status = STATUS_PENDING
    elif contradiction is not None:
        status = STATUS_CONTRADICTION
    elif not seal_ok:
        status = STATUS_SEAL_BLOCKED
    elif uncovered:
        status = STATUS_HELD_UNCOVERED
    else:
        status = STATUS_RELEASED

    voucher: Dict[str, Any] = {
        "lead": "样带退还口 · 卷动凭单（计量席底单 + 管库人销账裁决）",
        "case_id": case.case_id,
        "box_id": case.box_id,
        "status": status,
        "status_text": STATUS_TEXT[status],
        "evidence_check": {
            "ok": evidence.ok,
            "pending_codes": evidence.pending_codes,
            "findings": findings,
        },
        "seal": case.seal.as_dict() if case.seal else None,
        "seal_belongs_to_box": seal_ok,
        "ruler": case.ruler.as_dict() if case.ruler else None,
        "tape": {
            "N": case.N,
            "beats": [b.as_dict() for b in case.beats],
            "segments": [s.as_dict() for s in case.segments],
        },
        "loan": case.loan.as_dict() if case.loan else None,
        "base_sheet": sheet.as_dict() if sheet is not None else None,
        "coverage": [
            {"total_grids": t, "covered_by": coverage.get(t, [])}
            for t in (sheet.totals if sheet is not None else [])
        ],
        "uncovered_journeys": [w.as_dict() for w in uncovered],
        "ruling": _ruling_text(status, sheet, uncovered, seal_ok),
    }

    # 把底单与封签绑定（HMAC）：先把封签号并入凭单，再对除标签外的
    # 全部规范化内容签名，交接后可核验凭单未被改写。
    if port_key is not None and case.seal is not None:
        voucher["voucher_seal_id"] = case.seal.seal_id
        voucher["voucher_tag"] = mac(port_key, voucher)

    return ReturnDecision(
        status=status,
        status_text=STATUS_TEXT[status],
        box_id=case.box_id,
        evidence=evidence,
        sheet=sheet,
        coverage=coverage,
        uncovered=uncovered,
        seal_ok=seal_ok,
        findings=findings,
        voucher=voucher,
    )


def verify_voucher_tag(voucher: Dict[str, Any], port_key: bytes) -> bool:
    """复核卷动凭单上的封签绑定 HMAC。"""
    tag = voucher.get("voucher_tag")
    if not tag:
        return False
    signed_part = {k: v for k, v in voucher.items() if k not in ("voucher_tag",)}
    return verify_mac(port_key, signed_part, tag)


def _ruling_text(
    status: str,
    sheet: Optional[BaseSheet],
    uncovered: Sequence[JourneyWitness],
    seal_ok: bool,
) -> str:
    if status == STATUS_RELEASED:
        return (
            f"可达总格数 {sheet.totals if sheet else []} 全部被借约准用工法接受，"
            f"且封签确属该盒；每一种相容行程都落入至少一个准用工法，准予销账、旧盒可还。"
        )
    if status == STATUS_HELD_UNCOVERED:
        totals = sorted({w.total for w in uncovered})
        return (
            f"存在 {len(uncovered)} 条（按总数计 {totals}）相容行程不被任何准用工法接受；"
            "随退单交该行程的完整绝对齿位序列作为实例，保管责任不予销掉。"
        )
    if status == STATUS_CONTRADICTION:
        return "全部证据齐备但约束无解，读数矛盾；不得销账，转核验工序单与凭签。"
    if status == STATUS_SEAL_BLOCKED:
        return "数学行程虽可重建，但实物封签未能确属该盒；封签闸门未过，不得销账。"
    return "证据有缺项（归属/读点/区间/借约），只可列待查，不得销账。"


def canonical_json(obj: Any) -> str:
    """供 CLI 打印/落盘的稳定 JSON（中文不转义、保留缩进）。"""
    import json

    return json.dumps(obj, ensure_ascii=False, indent=2)
