#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-3-Clause-Clea
"""
Generate a 10-slide 16:9 widescreen PowerPoint presentation deck
(PRB_Blanking_dApp_Presentation.pptx) for the Commercial Class-B
OCUDU PRB Blanking dApp.
"""

from pathlib import Path
from pptx import Presentation
from pptx.dml.color import RGBColo
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import PP_ALIGN, MSO_ANCHOR
from pptx.util import Inches, Pt


DOCS_DIR = Path(__file__).resolve().parent
IMG_DIR = DOCS_DIR / "images"
OUT_PPTX = DOCS_DIR / "PRB_Blanking_dApp_Presentation.pptx"

NAVY = RGBColor(0x0B, 0x1F, 0x3A)
BLUE = RGBColor(0x0F, 0x4C, 0x81)
CYAN = RGBColor(0x02, 0x84, 0xC7)
TEAL = RGBColor(0x0D, 0x94, 0x88)
GREEN = RGBColor(0x05, 0x96, 0x69)
AMBER = RGBColor(0xD9, 0x77, 0x06)
RED = RGBColor(0xDC, 0x26, 0x26)
SLATE = RGBColor(0x33, 0x41, 0x55)
MUTED = RGBColor(0x64, 0x74, 0x8B)
LIGHT_BG = RGBColor(0xF8, 0xFA, 0xFC)
BORDER = RGBColor(0xCB, 0xD5, 0xE1)
WHITE = RGBColor(0xFF, 0xFF, 0xFF)


def new_prs() -> Presentation:
    prs = Presentation()
    prs.slide_width = Inches(13.333)
    prs.slide_height = Inches(7.5)
    return prs


def set_bg(slide, color: RGBColor) -> None:
    fill = slide.background.fill
    fill.solid()
    fill.fore_color.rgb = colo


def add_header(slide, title: str, subtitle: str, page_num: int) -> None:
    set_bg(slide, WHITE)
    bar = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(0), Inches(0), Inches(13.333), Inches(0.10))
    bar.fill.solid()
    bar.fill.fore_color.rgb = TEAL
    bar.line.fill.background()

    tb = slide.shapes.add_textbox(Inches(0.55), Inches(0.22), Inches(11.6), Inches(0.55))
    tf = tb.text_frame
    tf.word_wrap = True
    p = tf.paragraphs[0]
    p.text = title
    p.font.name = "Calibri"
    p.font.size = Pt(24)
    p.font.bold = True
    p.font.color.rgb = NAVY

    sb = slide.shapes.add_textbox(Inches(0.55), Inches(0.72), Inches(11.6), Inches(0.32))
    sp = sb.text_frame.paragraphs[0]
    sp.text = subtitle
    sp.font.name = "Calibri"
    sp.font.size = Pt(12.5)
    sp.font.color.rgb = MUTED

    line = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(0.55), Inches(1.08), Inches(12.23), Inches(0.02))
    line.fill.solid()
    line.fill.fore_color.rgb = BORDER
    line.line.fill.background()

    ft = slide.shapes.add_textbox(Inches(0.55), Inches(7.12), Inches(10.0), Inches(0.28))
    fp = ft.text_frame.paragraphs[0]
    fp.text = "OCUDU AI-RAN WG2 dApp Platform (Class-B Scheduler 0x00010006)  |  Commercial Real-Time PRB Blanking"
    fp.font.size = Pt(9.5)
    fp.font.color.rgb = MUTED

    pg = slide.shapes.add_textbox(Inches(12.1), Inches(7.12), Inches(0.7), Inches(0.28))
    pp = pg.text_frame.paragraphs[0]
    pp.alignment = PP_ALIGN.RIGHT
    pp.text = f"{page_num} / 10"
    pp.font.size = Pt(9.5)
    pp.font.bold = True
    pp.font.color.rgb = TEAL


def add_card(slide, left, top, width, height, title: str, bullets: list, accent: RGBColor = BLUE):
    card = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, Inches(left), Inches(top), Inches(width), Inches(height))
    card.fill.solid()
    card.fill.fore_color.rgb = LIGHT_BG
    card.line.color.rgb = BORDER
    card.adjustments[0] = 0.04

    stripe = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(left), Inches(top), Inches(0.09), Inches(height))
    stripe.fill.solid()
    stripe.fill.fore_color.rgb = accent
    stripe.line.fill.background()

    tb = slide.shapes.add_textbox(Inches(left + 0.22), Inches(top + 0.14), Inches(width - 0.34), Inches(height - 0.22))
    tf = tb.text_frame
    tf.word_wrap = True
    p0 = tf.paragraphs[0]
    p0.text = title
    p0.font.size = Pt(14.5)
    p0.font.bold = True
    p0.font.color.rgb = accent
    p0.space_after = Pt(6)
    for b in bullets:
        p = tf.add_paragraph()
        p.text = f"•  {b}"
        p.font.size = Pt(11.5)
        p.font.color.rgb = SLATE
        p.space_after = Pt(4)


def add_table(slide, left, top, width, height, headers: list, rows: list, col_widths: list = None):
    tbl = slide.shapes.add_table(len(rows) + 1, len(headers), Inches(left), Inches(top), Inches(width), Inches(height)).table
    if col_widths:
        for i, cw in enumerate(col_widths):
            tbl.columns[i].width = Inches(cw)
    for ci, h in enumerate(headers):
        cell = tbl.cell(0, ci)
        cell.fill.solid()
        cell.fill.fore_color.rgb = NAVY
        cell.vertical_anchor = MSO_ANCHOR.MIDDLE
        p = cell.text_frame.paragraphs[0]
        p.text = h
        p.font.size = Pt(11)
        p.font.bold = True
        p.font.color.rgb = WHITE
    for ri, row in enumerate(rows):
        bg = WHITE if ri % 2 == 0 else LIGHT_BG
        for ci, val in enumerate(row):
            cell = tbl.cell(ri + 1, ci)
            cell.fill.solid()
            cell.fill.fore_color.rgb = bg
            cell.vertical_anchor = MSO_ANCHOR.MIDDLE
            p = cell.text_frame.paragraphs[0]
            p.text = str(val)
            p.font.size = Pt(10.5)
            p.font.bold = (ci == 0)
            p.font.color.rgb = SLATE


def build_deck() -> None:
    prs = new_prs()
    blank = prs.slide_layouts[6]

    # Slide 1: Title
    s = prs.slides.add_slide(blank)
    set_bg(s, NAVY)
    acc = s.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(0), Inches(0), Inches(0.28), Inches(7.5))
    acc.fill.solid()
    acc.fill.fore_color.rgb = TEAL
    acc.line.fill.background()

    tag = s.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, Inches(0.85), Inches(0.95), Inches(5.6), Inches(0.42))
    tag.fill.solid()
    tag.fill.fore_color.rgb = BLUE
    tag.line.color.rgb = TEAL
    tp = tag.text_frame.paragraphs[0]
    tp.text = "DEEPSIG OCUDU AI-RAN WG2  •  CLASS-B SCHEDULER dAPP (0x00010006)"
    tp.font.size = Pt(11)
    tp.font.bold = True
    tp.font.color.rgb = WHITE
    tp.alignment = PP_ALIGN.CENTER

    tb = s.shapes.add_textbox(Inches(0.85), Inches(1.65), Inches(11.6), Inches(1.7))
    p = tb.text_frame.paragraphs[0]
    p.text = "Real-Time 5G NR PRB Blanking &\nClean-Island Scheduler dApp for OCUDU"
    p.font.size = Pt(38)
    p.font.bold = True
    p.font.color.rgb = WHITE

    sub = s.shapes.add_textbox(Inches(0.85), Inches(3.55), Inches(11.3), Inches(0.95))
    sp = sub.text_frame.paragraphs[0]
    sp.text = (
        "Static CBRS/Radar Notches • SFN-Locked Periodic Quiet Windows • Dynamic Class-C Hysteresis Blanking\n"
        "Completing the Full 3-Class AI-RAN Stack (Class A Beam Nulling + Class B PRB Blanking + Class C Spectrum Guardian)"
    )
    sp.font.size = Pt(15.5)
    sp.font.color.rgb = RGBColor(0xCB, 0xD5, 0xE1)

    kpis = [
        ("0.34 µs", "P50 Latency (20 MHz 4UE)", "110× under 100 µs deadline", TEAL),
        ("10.0 µs", "P99.9 (100 MHz 16UE)", "Zero heap alloc hot path", CYAN),
        ("100.0%", "Clean PRB Utilization", "Up to 50% band blanked", GREEN),
        ("0.00%", "Jammer PRB Collisions", "UL & DL clean hard packing", AMBER),
    ]
    for i, (m, l, su, col) in enumerate(kpis):
        x = 0.85 + i * 2.98
        card = s.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, Inches(x), Inches(4.95), Inches(2.78), Inches(1.45))
        card.fill.solid()
        card.fill.fore_color.rgb = RGBColor(0x13, 0x2B, 0x4E)
        card.line.color.rgb = col
        card.line.width = Pt(1.5)
        tf = card.text_frame
        for idx, (txt, sz, bold, c) in enumerate([(m, 24, True, col), (l, 11.5, True, WHITE), (su, 9.5, False, RGBColor(0x94, 0xA3, 0xB8))]):
            pp = tf.paragraphs[0] if idx == 0 else tf.add_paragraph()
            pp.alignment = PP_ALIGN.CENTER
            pp.text = txt
            pp.font.size = Pt(sz)
            pp.font.bold = bold
            pp.font.color.rgb = c

    # Slide 2: Full 3-Class AI-RAN Composition
    s = prs.slides.add_slide(blank)
    add_header(s, "Completing the Full 3-Class DeepSig OCUDU AI-RAN Stack",
               "Branch feat/dapp-prb-blanking adds Class-B MAC PRB Blanking alongside Class-A Beam Nulling & Class-C Spectrum Sensing", 2)
    add_table(s, 0.55, 1.32, 12.23, 2.55,
              ["Class", "Package & UUID", "Interface", "Role in Anti-Jam & Coexistence"],
              [
                  ["Class A (Inline PHY)", "beam_nulling_irc_cpu (…b001)", "EQUALIZER_V1 (0x00010004)", "Cancels directional jammers inside occupied PRBs (+38.7 dB SINR)"],
                  ["Class B (RT Scheduler)", "prb_blanking_scheduler_cpu (…d001)", "SCHEDULER_V1 (0x00010006)", "Enforces UL/DL PRB blanking, guard bands & clean-island packing (<10 µs)"],
                  ["Class C (Observer)", "fcme_spectrum_guardian_cpu (…c001)", "SPECTRUM_V1 (0x00010001)", "Publishes per-PRB FCME + spatial interference maps to host cache"],
              ],
              [2.1, 3.25, 2.75, 4.13])
    add_card(s, 0.55, 4.15, 12.23, 2.65, "Why Both Beam Nulling AND PRB Blanking Are Required in Commercial 5G", [
        "Regulatory & Spectrum Sharing (CBRS / Radar / Tactical): Requires strict ZERO RF emission on protected UL/DL PRBs — spatial nulling alone is not permitted.",
        "DoF Saturation & 1-Rx Cells: When interferer count K >= Nr (or on 1-Rx SDR/RU hardware), PRB blanking cleanly moves UEs onto unjammed PRB islands.",
        "ISAC & Noise Calibration: Periodic SFN/slot-locked quiet windows carve clean measurement slots without interrupting cell service.",
        "Host-Owned Composition: Class C writes to OCUDU's host interference cache; Class B borrows it in zero-wait lock-free reads (no peer-to-peer dApp calls)."
    ], TEAL)

    # Slide 3: 3-Source Blanking Architecture & Priority
    s = prs.slides.add_slide(blank)
    add_header(s, "Three-Source Deterministic Blanking Engine & Capacity Guardrails",
               "Strict priority ordering guarantees regulatory compliance while preventing full-band cell starvation", 3)
    cards = [
        ("Priority 4: Static Incumbent Zones", RED, [
            "Live E3 string: static_blank_ranges='0-3,24-27'",
            "Enforced on UL, DL, or Both (CBRS / radar / band edges).",
            "Always preserved first under capacity clamping."
        ]),
        ("Priority 3: Periodic Quiet Windows", BLUE, [
            "SFN/slot-synchronized: (abs_slot % period) < duration.",
            "Carves deterministic ISAC & noise calibration windows.",
            "Zero jitter across 15/30/60/120 kHz numerologies."
        ]),
        ("Priority 2: Dynamic Hysteresis + Holdover", TEAL, [
            "Consumes Class-C interference map (0..255).",
            "Schmitt enter/exit thresholds + holdover_slots.",
            "Reacts in 1 slot (0.5 ms); eliminates burst chatter."
        ]),
        ("Priority 1: Guard-Band Expansion & Cap", AMBER, [
            "Auto-expands +/- 0..4 guard PRBs around jammed bands.",
            "Hard cap: min(max_blanked_prbs, max_blanked_fraction * N).",
            "Deterministic priority sort keeps cell alive under barrage."
        ]),
    ]
    for i, (t, c, b) in enumerate(cards):
        add_card(s, 0.55 + (i % 2) * 6.25, 1.35 + (i // 2) * 2.75, 5.98, 2.50, t, b, c)

    # Slide 4: UL & DL Clean-Island Multi-UE Packing
    s = prs.slides.add_slide(blank)
    add_header(s, "Clean-Island Multi-UE Hard Packing (UL & DL Blanking Enforcement)",
               "OCUDU ABI v1 reserves avoid_prb_mask for UL; clean-island hard packing enforces blanking on BOTH UL and DL", 4)
    add_card(s, 0.55, 1.35, 5.95, 5.4, "How Clean-Island Packing Works", [
        "Combines host free_vrb_mask with !combined_blank into working_free[0..N_PRB-1].",
        "Ranks candidate UEs by conventional priority + SR urgency bonus.",
        "Estimates per-UE PRB demand from pending_bytes, MCS spectral efficiency, layers, and normalized UL PHR.",
        "Selects the contiguous clean island maximizing spectral margin from blanked edges (pushing away from single edges or centering between dual notches).",
        "Paints committed PRBs occupied so multi-UE assignments are 100% non-overlapping and strictly obey remaining_slice_prbs.",
        "Applies conservative MCS back-off (mcs_backoff_near_blank) whenever a UE grant touches a blanked PRB boundary."
    ], BLUE)
    add_card(s, 6.80, 1.35, 5.95, 5.4, "Strict OCUDU Host Authority & Safety Compliance", [
        "Every output flag is gated by input.allowed_output_flags (emit_only_allowed=true): zero host validation rejections.",
        "3 selectable packing modes via E3: avoid_mask_only, soft_clean_prefer, hard_clean_pack.",
        "Supports OCUDU scheduler_evaluation_only: true canary mode before granting live PRB authority.",
        "Preserves HARQ retransmissions, PDCCH/UCI legality, and slice budgets inside OCUDU host validator.",
        "Instant bypass (enabled=false) or host circuit breaker reverts cleanly to conventional scheduler with zero dropped UEs."
    ], TEAL)

    # Slide 5: Latency Benchmark
    s = prs.slides.add_slide(blank)
    add_header(s, "Measured Real-Time Latency vs. 100 µs Class-B Hard Deadline",
               "Zero heap allocations on hot path; 2.3× to 110× safety margin across 20 MHz to 100 MHz (up to 128 UEs)", 5)
    s.shapes.add_picture(str(IMG_DIR / "fig1_class_b_latency.png"), Inches(0.55), Inches(1.25), width=Inches(8.8))
    add_card(s, 9.55, 1.35, 3.22, 5.3, "Deadline Margin", [
        "20 MHz 4 UE: 0.34 µs P50 / 0.91 µs P99.9 (110× margin).",
        "40 MHz 16 UE: 1.22 µs P50 / 5.43 µs P99.9.",
        "100 MHz 16 UE: 2.53 µs P50 / 10.0 µs P99.9 (10× margin).",
        "100 MHz 64 UE: 8.47 µs P50 / 29.6 µs P99.9.",
        "100 MHz 128 UE: 16.4 µs P50 / 43.9 µs P99.9 (<44% of budget!)."
    ], BLUE)

    # Slide 6: Burst Hysteresis & Holdove
    s = prs.slides.add_slide(blank)
    add_header(s, "Measured Pulsed-Jammer Timeline: Hysteresis, Holdover & Guard Band",
               "60-slot (30 ms) pulsed radar/jammer stress test with momentary dips at slots 13 & 15", 6)
    s.shapes.add_picture(str(IMG_DIR / "fig2_burst_hysteresis.png"), Inches(0.55), Inches(1.22), width=Inches(12.2))

    # Slide 7: Clean Packing Efficiency
    s = prs.slides.add_slide(blank)
    add_header(s, "Measured Multi-UE Clean-Island Packing Efficiency (40 MHz, 12 UEs)",
               "Achieves 100.0% utilization of remaining clean spectrum with 0.00% jammer collisions up to 50% blanking", 7)
    s.shapes.add_picture(str(IMG_DIR / "fig3_clean_packing_efficiency.png"), Inches(0.55), Inches(1.25), width=Inches(8.85))
    add_card(s, 9.60, 1.35, 3.18, 5.2, "Key Results", [
        "Unblanked host collides with 10%–50% jammed PRBs, triggering severe HARQ reTX storms.",
        "PRB Blanking dApp achieves 0.00% collisions across every blanking fraction.",
        "Clean spectrum utilization remains 100.0% even when the band is split into fragmented islands.",
        "Graceful partial-fit sizing prevents UE starvation when demand exceeds one island."
    ], GREEN)

    # Slide 8: Live E3 Policy Presets & Controls
    s = prs.slides.add_slide(blank)
    add_header(s, "Live E3 Operational Control & Commercial Policy Presets",
               "19 hot-swappable E3 package_config keys with dry-run validation and optimistic generation CAS", 8)
    add_table(s, 0.55, 1.32, 12.23, 3.65,
              ["Policy Preset (prb_blanking_policy.yaml)", "Dir", "Packing Mode", "Commercial Use Case"],
              [
                  ["dynamic_interference_blanking", "ul", "hard_clean_pack", "Closed-loop Class-C FCME → Class-B UL blanking + ±1 PRB guard"],
                  ["cbrs_incumbent_notch", "both", "hard_clean_pack", "Static UL+DL CBRS/radar notch (PRBs 20-27) + dynamic avoidance"],
                  ["isac_periodic_quiet_window", "ul", "hard_clean_pack", "SFN-locked periodic 4-PRB quiet window every 20 slots (10 ms)"],
                  ["bidirectional_ul_dl_blanking", "both", "hard_clean_pack", "Band-edge coexistence guards (PRBs 0-3, 47-50) on UL and DL"],
                  ["conservative_mask_only", "ul", "avoid_mask_only", "Minimal authority: UL avoid_prb_mask only, host owns UE packing"],
                  ["bypass_disabled", "—", "bypass", "Instant zero-drop bypass to conventional OCUDU scheduler"],
              ],
              [3.15, 0.85, 2.15, 6.08])
    add_card(s, 0.55, 5.20, 12.23, 1.65, "Live E3 CLI Commands (Zero DU Restart)", [
        "prb_blanking_e3_controller.py set-zones --instance <ID> --ranges '0-3,24-31' --direction both",
        "prb_blanking_e3_controller.py set-periodic --instance <ID> --enable --period-slots 20 --duration-slots 1 --start-prb 0 --nof-prbs 4"
    ], CYAN)

    # Slide 9: Verification & Security Scorecard
    s = prs.slides.add_slide(blank)
    add_header(s, "Verification, ABI Conformance & Security Admission Scorecard",
               "All DeepSig OCUDU ABI, cryptographic trust, unit, and real-time deadline gates passing", 9)
    add_table(s, 0.55, 1.35, 12.23, 4.35,
              ["Gate", "Tool / Suite", "Verified Result", "Status"],
              [
                  ["DeepSig Class-B ABI Contract", "module_contract_test (0x00010006, Class B)", "Query, lifecycle, worker, invoke & intent contract", "PASS"],
                  ["ECDSA P-256 & SPDX-2.3 SBOM", "ocudu-dapp-package sign / trust / inspect", "signature=verified, sbom=verified, policy-epoch=1", "PASS"],
                  ["Static, Periodic & Guard Tests", "ctest (unit.prb_blanking)", "Range parser, hysteresis, holdover, budget clamp", "PASS (100%)"],
                  ["UL & DL Clean Hard Packing", "ctest (unit.prb_blanking)", "0 overlaps, 0 blanked collisions on UL and DL", "PASS (100%)"],
                  ["Live E3 CAS & Zone Hot-Swap", "ctest (dlopen ABI test)", "Dry-run, gen bump, CONFLICT reject, live zones", "PASS (100%)"],
                  ["<100 µs Deadline Stress Bench", "prb_blanking_bench (6 NR profiles)", "0.34–16.4 µs P50; max P99.9 = 43.9 µs @ 128 UE", "PASS"],
                  ["E3 Controller Rollout", "prb_blanking_e3_controller.py --dry-run", "Full staged load→config→shadow→activate", "PASS"],
              ],
              [2.8, 3.65, 4.48, 1.3])

    # Slide 10: Quick Setup Summary
    s = prs.slides.add_slide(blank)
    add_header(s, "Quick Setup & Production Deployment Workflow",
               "One-command build & qualification on branch feat/dapp-prb-blanking", 10)
    add_card(s, 0.55, 1.35, 12.23, 5.4, "5-Step Commercial Bring-Up", [
        "1. Checkout branch: git checkout feat/dapp-prb-blanking",
        "2. Build, ABI contract-test, ECDSA P-256 sign/inspect, unit-test & benchmark: make dapp-prb-blanking-build",
        "3. Stage signed 4-file bundles for Class A + Class B + Class C into /opt/ocudu/dapps/ and unified trust store into /etc/ocudu/dapp-trust-store.json.",
        "4. Launch OCUDU DU with configs/ocudu/du_dapp_prb_blanking.yml (start with scheduler_evaluation_only: true for canary verification, then set false).",
        "5. Manage static zones, periodic quiet windows, and dynamic blanking live over E3 via prb_blanking_e3_controller.py."
    ], TEAL)

    prs.save(str(OUT_PPTX))
    print(f"Saved 10-slide presentation deck to {OUT_PPTX}")


if __name__ == "__main__":
    build_deck()
