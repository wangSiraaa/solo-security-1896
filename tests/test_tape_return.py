"""Tests for the sample-tape return port (probestation.tape + tape_scenarios).

Covers:

* the three textbook N=4 rulings from the task statement (exact endpoints
  with {0,8} cover -> release; end range [0,4] adds T=4 -> hold with the
  "wind once then stop" witness [0,4,4]; round-trip-only loan -> hold with
  the all-zero static counterexample);
* DP base sheet vs an independent displacement-product brute force on random
  small cases, including path counts, gap lists and the on-demand solver;
* every adjudication gate (attribution / reads / intervals / seal /
  contradiction / loan coverage / voucher HMAC);
* the station-integrated TB-RET-07 re-verification (swapped ruler P-D4 in
  slot 甲, mixed-direction sheets, self-made loans).
"""

from __future__ import annotations

import random
from itertools import product

from probestation.tape import (
    AbsTag,
    Beat,
    ContradictionError,
    LoanContract,
    RulerBinding,
    RepairMethod,
    SegmentSheet,
    SealTag,
    TapeCase,
    TotalRule,
    STATUS_CONTRADICTION,
    STATUS_HELD_UNCOVERED,
    STATUS_PENDING,
    STATUS_RELEASED,
    STATUS_SEAL_BLOCKED,
    adjudicate,
    build_base_sheet,
    iter_journeys,
    solve_for_total,
    verify_voucher_tag,
)
from probestation.tape_scenarios import (
    BOX_ID,
    GATE_FIXTURES,
    PORT_KEY,
    build_reverify_bundle,
    gate_ambiguous_swap_decision,
    gate_contradiction_decision,
    gate_missing_interval_decision,
    gate_missing_read_decision,
    gate_seal_mismatch_decision,
    gate_stale_slot_table_decision,
    gate_tampered_seal_decision,
    loan_self_complete,
    loan_self_strict,
    loan_textbook_permissive,
    loan_textbook_round_only,
    reverify_tape_case,
    textbook_case,
    textbook_exact_end_case,
    textbook_range_end_case,
    textbook_wind_then_stop_witness,
)


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------

def _verified_ruler(n: int = 4) -> RulerBinding:
    return RulerBinding(
        ruler_id="R-TEST", slot="槽", N=n, curve_revision="cal-test",
        attribution_kind="direct", attribution_verified=True,
    )


def _loan(totals) -> LoanContract:
    return LoanContract(
        "JY-TEST", "BOX-T",
        (RepairMethod("M1", "工法", TotalRule(totals=frozenset(totals))),),
    )


def _brute_force_totals(case: TapeCase):
    """Independent enumeration straight from the displacement intervals.

    Uses the exact start tag as the gauge (random cases always anchor beat 0
    exactly) and checks residues/tags on every beat.
    """
    segs = case.segments
    start_tag = case.beats[0].abs_tag
    assert start_tag is not None and start_tag.kind == "exact"
    p0 = start_tag.value
    totals = {}
    for ds in product(*[range(s.lo, s.hi + 1) for s in segs]):
        ps = [p0]
        for d in ds:
            ps.append(ps[-1] + d)
        ok = True
        for i, b in enumerate(case.beats):
            if b.residue is not None and ps[i] % case.N != b.residue:
                ok = False
                break
            tag = b.abs_tag
            if tag is not None and tag.verified:
                lo, hi = tag.bounds()
                if lo is None or not (lo <= ps[i] <= hi):
                    ok = False
                    break
        if ok:
            t = sum(abs(d) for d in ds)
            totals[t] = totals.get(t, 0) + 1
    return totals


# --------------------------------------------------------------------------
# textbook rulings (the numbers given in the task)
# --------------------------------------------------------------------------

def test_textbook_exact_endpoints_totals_are_0_and_8():
    case = textbook_exact_end_case(loan_textbook_permissive())
    sheet = build_base_sheet(case)
    assert sheet.totals == [0, 8]
    assert sheet.gaps == [t for t in range(1, 8)]
    assert sheet.path_counts == {0: 1, 8: 2}
    assert sheet.witnesses[0].abs_positions == [0, 0, 0]
    w8 = sheet.witnesses[8]
    assert w8.abs_positions == [0, -4, 0] and w8.displacements == [-4, 4]
    for w in sheet.witnesses.values():
        assert w.check(case.N, case.beats, case.segments)


def test_textbook_permissive_loan_releases():
    d = adjudicate(textbook_exact_end_case(loan_textbook_permissive()), PORT_KEY)
    assert d.status == STATUS_RELEASED
    assert d.seal_ok
    assert d.uncovered == []
    assert verify_voucher_tag(d.voucher, PORT_KEY)
    assert not verify_voucher_tag(d.voucher, b"wrong-key")


def test_textbook_range_end_adds_total_4_and_holds():
    case = textbook_range_end_case(loan_textbook_permissive())
    sheet = build_base_sheet(case)
    assert sheet.totals == [0, 4, 8]
    assert 4 in sheet.witnesses
    # the prompt's named instance: one unidirectional full winding (+4),
    # then the next segment stands still (d=0) at absolute position 4,
    # which lies inside the certified end range [0,4].
    w4 = textbook_wind_then_stop_witness(case)
    assert w4.abs_positions == [0, 4, 4]
    assert w4.displacements == [4, 0]
    assert w4.check(case.N, case.beats, case.segments)
    d = adjudicate(case, PORT_KEY)
    assert d.status == STATUS_HELD_UNCOVERED
    assert [w.total for w in d.uncovered] == [4]
    assert d.uncovered[0].check(case.N, case.beats, case.segments)


def test_textbook_round_only_loan_keeps_box_with_zero_instance():
    d = adjudicate(textbook_exact_end_case(loan_textbook_round_only()), PORT_KEY)
    assert d.status == STATUS_HELD_UNCOVERED
    assert [w.total for w in d.uncovered] == [0]
    cx = d.uncovered[0]
    assert cx.abs_positions == [0, 0, 0]
    assert cx.displacements == [0, 0] and cx.total == 0


def test_end_range_tightened_to_0_3_removes_total_4():
    # Same residue 0 at the end but a certified range [0,3] cannot contain
    # absolute position 4 (which the T=4 routes need).
    case = textbook_case(
        loan_textbook_permissive(),
        AbsTag("range", lo=0, hi=3, tag_id="TIGHT"),
    )
    assert build_base_sheet(case).totals == [0, 8]
    d = adjudicate(case, PORT_KEY)
    assert d.status == STATUS_RELEASED


# --------------------------------------------------------------------------
# solver cross-validation on random small cases
# --------------------------------------------------------------------------

def test_dp_matches_brute_force_on_random_cases():
    rng = random.Random(20261202)
    for trial in range(60):
        n = rng.choice([3, 4, 5])
        m = rng.randint(1, 4)
        segs = []
        for j in range(m):
            width = rng.randint(1, 5)
            kind = rng.choice(["wide", "fwd", "rev"])
            if kind == "wide":
                lo, hi = -width, width
                direction = "either"
            elif kind == "fwd":
                lo = rng.randint(0, 1)
                hi = rng.randint(max(lo, 1), width + 2)
                direction = "forward"
            else:
                hi = rng.randint(-1, 0)
                lo = hi - rng.randint(1, width + 2)
                direction = "reverse"
            segs.append(SegmentSheet(j, f"J{j}", lo, hi, direction))
        residues = [0] + [rng.randrange(n) for _ in range(m - 1)] + [0]
        beats = [Beat(0, residues[0], AbsTag("exact", value=0))]
        for i in range(1, m):
            tag = None
            if rng.random() < 0.35:
                lo = rng.randint(-6, 0)
                tag = AbsTag("range", lo=lo, hi=lo + rng.randint(3, 10))
            beats.append(Beat(i, residues[i], tag))
        beats.append(Beat(m, 0, AbsTag("exact", value=0)))
        case = TapeCase(
            box_id="BOX-RND", N=n, beats=beats, segments=segs,
            loan=_loan(list(range(0, 200))), seal=SealTag("S", "BOX-RND"),
            ruler=_verified_ruler(n),
        )
        brute = _brute_force_totals(case)
        try:
            sheet = build_base_sheet(case)
        except ContradictionError:
            # Random evidence can be genuinely inconsistent: both solvers must
            # agree there is no journey (the DP raises, brute force finds none).
            assert brute == {}, (trial, n, segs, residues)
            continue
        assert sheet.totals == sorted(brute), (trial, n, segs, residues, sheet.totals, brute)
        assert sheet.path_counts == brute
        # independent DFS enumeration yields exactly the same journeys/totals
        enum_totals = {}
        for w in iter_journeys(case):
            assert w.check(n, beats, segs)
            enum_totals[w.total] = enum_totals.get(w.total, 0) + 1
        assert enum_totals == brute
        # on-demand solver answers every reachable total and every gap
        for t in sheet.totals:
            w = solve_for_total(case, t)
            assert w is not None and w.total == t and w.check(n, beats, segs)
        for t in range(sheet.min_total, sheet.max_total + 1):
            if t not in sheet.totals:
                assert solve_for_total(case, t) is None
        assert solve_for_total(case, -1) is None


def test_gauge_case_without_absolute_tags_keeps_totals():
    # No absolute tags anywhere: only residues + intervals.  The solver
    # canonicalises the translation gauge at beat 0 (= residue 0); totals and
    # displacement vectors must match a brute-force run under that gauge.
    n = 4
    beats = [Beat(i, r) for i, r in enumerate([0, 1, 0, 3, 0])]
    segs = [
        SegmentSheet(0, "A", -4, 4, "either"),
        SegmentSheet(1, "B", -6, 6, "either"),
        SegmentSheet(2, "C", 1, 5, "forward"),
        SegmentSheet(3, "D", -5, 0, "reverse"),
    ]
    case = TapeCase(box_id="BOX-G", N=n, beats=beats, segments=segs,
                    loan=_loan(list(range(0, 60))), seal=SealTag("S", "BOX-G"),
                    ruler=_verified_ruler(n))
    sheet = build_base_sheet(case)
    assert sheet.gauge_applied
    brute = _brute_force_totals_gauge(case)
    assert sheet.totals == sorted(brute)
    for w in sheet.witnesses.values():
        assert w.check(n, beats, segs)
        assert w.abs_positions[0] == 0  # canonical gauge


def _brute_force_totals_gauge(case: TapeCase):
    totals = {}
    for ds in product(*[range(s.lo, s.hi + 1) for s in case.segments]):
        ps = [case.beats[0].residue]
        for d in ds:
            ps.append(ps[-1] + d)
        if all(b.residue is None or ps[i] % case.N == b.residue
               for i, b in enumerate(case.beats)):
            t = sum(abs(d) for d in ds)
            totals[t] = totals.get(t, 0) + 1
    return totals


# --------------------------------------------------------------------------
# contradiction and evidence gates
# --------------------------------------------------------------------------

def test_contradictory_sheets_cannot_write_off():
    d = gate_contradiction_decision()
    assert d.status == STATUS_CONTRADICTION
    assert d.sheet is None or not d.sheet.totals
    assert any("矛盾" in f for f in d.findings)


def test_missing_read_point_is_pending():
    d = gate_missing_read_decision()
    assert d.status == STATUS_PENDING
    assert "missing_read_point" in d.evidence.pending_codes


def test_unverified_interval_sheet_is_pending():
    d = gate_missing_interval_decision()
    assert d.status == STATUS_PENDING
    assert "missing_interval_sheet" in d.evidence.pending_codes


def test_missing_ruler_attribution_is_pending():
    case = textbook_exact_end_case()
    case.ruler = None
    d = adjudicate(case, PORT_KEY)
    assert d.status == STATUS_PENDING
    assert "missing_ruler_attribution" in d.evidence.pending_codes


def test_ambiguous_swap_ruler_is_pending():
    d = gate_ambiguous_swap_decision()
    assert d.status == STATUS_PENDING
    assert "missing_ruler_attribution" in d.evidence.pending_codes
    assert "歧义" in d.findings[-1] or any("歧义" in f for f in d.findings)


def test_stale_slot_table_ruler_is_pending():
    d = gate_stale_slot_table_decision()
    assert d.status == STATUS_PENDING
    assert "missing_ruler_attribution" in d.evidence.pending_codes


def test_ruler_n_mismatch_is_pending():
    case = reverify_tape_case(loan_self_complete())
    case.ruler = _verified_ruler(n=4)  # case N=5
    d = adjudicate(case, PORT_KEY)
    assert d.status == STATUS_PENDING
    assert "ruler_scale_mismatch" in d.evidence.pending_codes


def test_seal_mismatch_and_tamper_block_writeoff():
    d1 = gate_seal_mismatch_decision()
    assert d1.status == STATUS_SEAL_BLOCKED
    assert d1.seal_ok is False
    d2 = gate_tampered_seal_decision()
    assert d2.status == STATUS_SEAL_BLOCKED
    assert d2.seal_ok is False


def test_missing_loan_contract_is_pending():
    # Build directly so loan stays None (the textbook helper substitutes the
    # permissive contract when its argument is None).
    case = textbook_case(
        None,
        AbsTag("exact", value=0, tag_id="N4-TAG-END-EXACT"),
    )
    d = adjudicate(case, PORT_KEY)
    assert d.status == STATUS_PENDING
    assert "missing_loan_contract" in d.evidence.pending_codes


def test_loan_box_mismatch_is_pending():
    loan = LoanContract("JY-X", "BOX-OTHER", (RepairMethod("M", "m", TotalRule(totals=frozenset({0, 8}))),))
    case = textbook_exact_end_case(loan)
    d = adjudicate(case, PORT_KEY)
    assert d.status == STATUS_PENDING
    assert "loan_box_mismatch" in d.evidence.pending_codes


def test_voucher_tampering_breaks_hmac():
    d = adjudicate(textbook_exact_end_case(), PORT_KEY)
    assert verify_voucher_tag(d.voucher, PORT_KEY)
    tampered = dict(d.voucher)
    tampered["status"] = STATUS_RELEASED if d.status != STATUS_RELEASED else STATUS_HELD_UNCOVERED
    assert not verify_voucher_tag(tampered, PORT_KEY)


def test_loan_contract_dict_roundtrip_and_ranges():
    loan = LoanContract(
        "JY-D", "BOX-D",
        (RepairMethod("M1", "a", TotalRule(totals=frozenset({0}), ranges=((4, 4), (8, 10)))),),
    )
    assert loan.covering_methods(0) == ["M1"]
    assert loan.covering_methods(4) == ["M1"]
    assert loan.covering_methods(9) == ["M1"]
    assert loan.covering_methods(7) == []
    again = LoanContract.from_dict(loan.as_dict())
    assert again.loan_id == loan.loan_id and again.box_id == loan.box_id
    assert again.methods[0].rule.allows(10) and not again.methods[0].rule.allows(11)


# --------------------------------------------------------------------------
# station-integrated TB-RET-07 re-verification
# --------------------------------------------------------------------------

def test_reverify_station_recovers_swapped_ruler():
    bundle = build_reverify_bundle()
    recon = bundle.station_run.reconstruction
    assert recon.complete
    # P-D4 moved from the old bed's 丁 slot to 甲 after the slot change.
    assert recon.fixed["甲"] == "P-D4"
    assert bundle.ruler_binding.attribution_verified is True
    assert bundle.ruler_binding.ruler_id == "P-D4"
    assert bundle.ruler_binding.slot == "甲"
    assert bundle.ruler_binding.N == 5
    assert bundle.ruler_binding.attribution_kind == "direct"
    # the station converted the day's raw read with P-D4's own curve
    line = next(l for l in bundle.calibration_report.lines if l.slot == "甲")
    assert line.identity == "P-D4" and line.converted is not None
    assert abs(line.converted - (2 + 2 * (170 - 128) / 52)) < 1e-9


def test_reverify_base_sheet_totals_and_gaps():
    bundle = build_reverify_bundle()
    sheet = bundle.base_sheet
    assert sheet.N == 5
    assert sheet.totals == [10, 20, 30]
    assert sheet.path_counts == {10: 1, 20: 4, 30: 2}
    assert sheet.gaps == list(range(11, 20)) + list(range(21, 30))
    # every route is a real, re-checkable complete absolute sequence
    for t, w in sheet.witnesses.items():
        assert w.check(bundle.strict_case.N, bundle.strict_case.beats, bundle.strict_case.segments)


def test_reverify_strict_loan_holds_with_t30_counterexample():
    b = build_reverify_bundle()
    d = b.strict_decision
    assert b.strict_case.loan.loan_id == "JY-TB07-SELF-01"
    assert d.status == STATUS_HELD_UNCOVERED
    assert [w.total for w in d.uncovered] == [30]
    cx = d.uncovered[0]
    assert cx.abs_positions == [0, 6, -3, -9, 0]
    assert cx.displacements == [6, -9, -6, 9]
    assert cx.distances == [6, 9, 6, 9]
    assert cx.check(b.strict_case.N, b.strict_case.beats, b.strict_case.segments)
    coverage = {row["total_grids"]: row["covered_by"] for row in d.voucher["coverage"]}
    assert coverage == {10: ["TB07-GF-DJ01"], 20: ["TB07-GF-WF02"], 30: []}
    assert verify_voucher_tag(d.voucher, PORT_KEY)


def test_reverify_complete_loan_releases_same_base_sheet():
    b = build_reverify_bundle()
    d = b.full_decision
    assert b.full_case.loan.loan_id == "JY-TB07-SELF-02-FULL"
    assert d.status == STATUS_RELEASED
    assert d.uncovered == [] and d.seal_ok
    assert d.voucher["seal"]["seal_id"] == "SEAL-TB07-7C41-9F3A"
    assert verify_voucher_tag(d.voucher, PORT_KEY)
    # the two loan versions share one computed base sheet
    assert d.sheet.totals == b.strict_decision.sheet.totals == [10, 20, 30]


def test_reverify_targeted_solver_matches_dp_and_rejects_gap():
    b = build_reverify_bundle()
    case = b.strict_case
    for t in (10, 20, 30):
        w = solve_for_total(case, t)
        assert w is not None and w.abs_positions == b.base_sheet.witnesses[t].abs_positions
    assert solve_for_total(case, 15) is None
    assert solve_for_total(case, 0) is None  # no stationary route under these sheets


def test_all_gate_fixtures_have_expected_statuses():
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
        assert fn().status == expected[name], name


def test_self_prepared_loans_are_valid_documents():
    for loan in (loan_self_strict(), loan_self_complete()):
        doc = loan.as_dict()
        assert doc["box_id"] == BOX_ID
        again = LoanContract.from_dict(doc)
        assert [m.method_id for m in again.methods] == [m.method_id for m in loan.methods]
        for t in (10, 20, 30):
            assert again.covers(t) == loan.covers(t)
