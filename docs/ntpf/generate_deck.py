#!/usr/bin/env python3
"""Generate the executive & engineering PowerPoint deck for NTPF.

Outputs:
    docs/ntpf/NTPF_Overview_and_Deployment_Deck.pptx
"""

from __future__ import annotations

from pathlib import Path
from typing import Iterable

from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
from pptx.util import Inches, Pt

# Palette (matching NTPF Dark Tactical Command Center UI)
BG_VOID = RGBColor(0x07, 0x0B, 0x14)
BG_SURFACE = RGBColor(0x0D, 0x14, 0x24)
BG_CARD = RGBColor(0x11, 0x1B, 0x31)
BG_CODE = RGBColor(0x09, 0x0E, 0x1A)
BORDER_SUBTLE = RGBColor(0x23, 0x34, 0x54)
TEXT_PRIMARY = RGBColor(0xF1, 0xF5, 0xF9)
TEXT_SECONDARY = RGBColor(0x94, 0xA3, 0xB8)
TEXT_MUTED = RGBColor(0x64, 0x74, 0x8B)

CYAN = RGBColor(0x22, 0xD3, 0xEE)
BLUE = RGBColor(0x38, 0xBD, 0xF8)
VIOLET = RGBColor(0xA7, 0x8B, 0xFA)
EMERALD = RGBColor(0x10, 0xB9, 0x81)
AMBER = RGBColor(0xF5, 0x9E, 0x0B)
TEAL = RGBColor(0x14, 0xB8, 0xA6)
ROSE = RGBColor(0xF4, 0x3F, 0x5E)

FONT_SANS = "Segoe UI"
FONT_MONO = "Consolas"

SLIDE_W = Inches(13.333)
SLIDE_H = Inches(7.5)


def set_bg(slide, color: RGBColor = BG_VOID) -> None:
    bg = slide.background
    fill = bg.fill
    fill.solid()
    fill.fore_color.rgb = color


def add_rect(
    slide,
    left: float,
    top: float,
    width: float,
    height: float,
    fill_color: RGBColor = BG_CARD,
    border_color: RGBColor | None = BORDER_SUBTLE,
    border_pt: float = 1.0,
    rounded: bool = True,
):
    shape_type = MSO_SHAPE.ROUNDED_RECTANGLE if rounded else MSO_SHAPE.RECTANGLE
    shp = slide.shapes.add_shape(
        shape_type, Inches(left), Inches(top), Inches(width), Inches(height)
    )
    shp.fill.solid()
    shp.fill.fore_color.rgb = fill_color
    if border_color is not None:
        shp.line.color.rgb = border_color
        shp.line.width = Pt(border_pt)
    else:
        shp.line.fill.background()
    if rounded and hasattr(shp, "adjustments") and len(shp.adjustments) > 0:
        shp.adjustments[0] = 0.04
    return shp


def add_text(
    slide,
    left: float,
    top: float,
    width: float,
    height: float,
    text: str,
    size: int = 12,
    bold: bool = False,
    color: RGBColor = TEXT_PRIMARY,
    font: str = FONT_SANS,
    align=PP_ALIGN.LEFT,
    valign=MSO_ANCHOR.TOP,
):
    tb = slide.shapes.add_textbox(
        Inches(left), Inches(top), Inches(width), Inches(height)
    )
    tf = tb.text_frame
    tf.word_wrap = True
    tf.vertical_anchor = valign
    tf.margin_left = Inches(0.04)
    tf.margin_right = Inches(0.04)
    tf.margin_top = Inches(0.02)
    tf.margin_bottom = Inches(0.02)
    p = tf.paragraphs[0]
    p.alignment = align
    run = p.add_run()
    run.text = text
    run.font.name = font
    run.font.size = Pt(size)
    run.font.bold = bold
    run.font.color.rgb = color
    return tb


def add_bullets(
    slide,
    left: float,
    top: float,
    width: float,
    height: float,
    items: Iterable[tuple[str, str] | str],
    size: int = 11,
    lead_color: RGBColor = CYAN,
    body_color: RGBColor = TEXT_PRIMARY,
    space_after: int = 6,
):
    tb = slide.shapes.add_textbox(
        Inches(left), Inches(top), Inches(width), Inches(height)
    )
    tf = tb.text_frame
    tf.word_wrap = True
    tf.margin_left = Inches(0.04)
    tf.margin_right = Inches(0.04)
    tf.margin_top = Inches(0.02)
    tf.margin_bottom = Inches(0.02)
    for idx, item in enumerate(items):
        p = tf.paragraphs[0] if idx == 0 else tf.add_paragraph()
        p.space_after = Pt(space_after)
        if isinstance(item, tuple):
            lead, body = item
            r0 = p.add_run()
            r0.text = "▸ "
            r0.font.name = FONT_SANS
            r0.font.size = Pt(size)
            r0.font.bold = True
            r0.font.color.rgb = lead_color

            r1 = p.add_run()
            r1.text = f"{lead}: "
            r1.font.name = FONT_SANS
            r1.font.size = Pt(size)
            r1.font.bold = True
            r1.font.color.rgb = TEXT_PRIMARY

            r2 = p.add_run()
            r2.text = body
            r2.font.name = FONT_SANS
            r2.font.size = Pt(size)
            r2.font.color.rgb = TEXT_SECONDARY
        else:
            r0 = p.add_run()
            r0.text = f"▸ {item}"
            r0.font.name = FONT_SANS
            r0.font.size = Pt(size)
            r0.font.color.rgb = body_color
    return tb


def add_header(
    slide,
    tag: str,
    title: str,
    subtitle: str,
    slide_num: int,
    total_slides: int,
    accent: RGBColor = CYAN,
) -> None:
    set_bg(slide, BG_VOID)
    # Top subtle accent bar
    add_rect(slide, 0, 0, 13.333, 0.06, fill_color=accent, border_color=None, rounded=False)
    # Tag pill
    pill = add_rect(slide, 0.55, 0.28, 1.85, 0.30, fill_color=BG_SURFACE, border_color=accent, border_pt=1.0)
    tf = pill.text_frame
    tf.vertical_anchor = MSO_ANCHOR.MIDDLE
    p = tf.paragraphs[0]
    p.alignment = PP_ALIGN.CENTER
    r = p.add_run()
    r.text = tag.upper()
    r.font.name = FONT_MONO
    r.font.size = Pt(9.5)
    r.font.bold = True
    r.font.color.rgb = accent

    add_text(slide, 2.55, 0.22, 9.6, 0.44, title, size=22, bold=True, color=TEXT_PRIMARY)
    add_text(slide, 0.55, 0.68, 12.1, 0.32, subtitle, size=11.5, color=TEXT_SECONDARY)

    # Subtle divider line
    add_rect(slide, 0.55, 1.04, 12.233, 0.015, fill_color=BORDER_SUBTLE, border_color=None, rounded=False)

    # Footer
    add_text(
        slide,
        0.55,
        7.12,
        9.0,
        0.26,
        "NTPF // 5G Core Network Topology & Position Function  ·  OCUDU + Duranta + Open5GS Workspace  ·  Branch: feat/ntpf-5gc",
        size=8.5,
        color=TEXT_MUTED,
        font=FONT_MONO,
    )
    add_text(
        slide,
        11.6,
        7.12,
        1.18,
        0.26,
        f"{slide_num:02d} / {total_slides:02d}",
        size=9,
        bold=True,
        color=TEXT_SECONDARY,
        font=FONT_MONO,
        align=PP_ALIGN.RIGHT,
    )


def add_card_with_title(
    slide,
    left: float,
    top: float,
    width: float,
    height: float,
    title: str,
    accent: RGBColor = CYAN,
    fill_color: RGBColor = BG_CARD,
):
    add_rect(slide, left, top, width, height, fill_color=fill_color, border_color=BORDER_SUBTLE, border_pt=1.0)
    # Left colored accent bar
    add_rect(slide, left, top + 0.08, 0.07, height - 0.16, fill_color=accent, border_color=None, rounded=False)
    add_text(slide, left + 0.18, top + 0.10, width - 0.28, 0.30, title, size=13, bold=True, color=accent)


def add_framed_image(
    slide,
    img_path: Path,
    left: float,
    top: float,
    max_w: float,
    max_h: float,
    caption: str | None = None,
) -> None:
    from PIL import Image

    add_rect(slide, left - 0.04, top - 0.04, max_w + 0.08, max_h + 0.08, fill_color=BG_SURFACE, border_color=CYAN, border_pt=1.2)
    if img_path.is_file():
        with Image.open(img_path) as im:
            iw, ih = im.size
        aspect = iw / ih
        box_aspect = max_w / max_h
        if aspect > box_aspect:
            w = max_w
            h = max_w / aspect
        else:
            h = max_h
            w = max_h * aspect
        dx = left + (max_w - w) / 2
        dy = top + (max_h - h) / 2
        slide.shapes.add_picture(str(img_path), Inches(dx), Inches(dy), width=Inches(w), height=Inches(h))
    else:
        add_text(
            slide,
            left,
            top + max_h / 2 - 0.2,
            max_w,
            0.4,
            f"[Image not found: {img_path.name}]",
            size=12,
            color=ROSE,
            align=PP_ALIGN.CENTER,
        )
    if caption:
        add_text(slide, left, top + max_h + 0.08, max_w, 0.26, caption, size=9.5, color=TEXT_SECONDARY, font=FONT_MONO)


def build_deck(docs_dir: Path) -> Path:
    img_dir = docs_dir / "images"
    prs = Presentation()
    prs.slide_width = SLIDE_W
    prs.slide_height = SLIDE_H
    blank_layout = prs.slide_layouts[6]
    total = 12

    # =========================================================================
    # SLIDE 1: TITLE
    # =========================================================================
    s = prs.slides.add_slide(blank_layout)
    set_bg(s, BG_VOID)
    add_rect(s, 0, 0, 13.333, 0.10, fill_color=CYAN, border_color=None, rounded=False)
    add_rect(s, 0, 7.42, 13.333, 0.08, fill_color=VIOLET, border_color=None, rounded=False)

    # Top pill
    p1 = add_rect(s, 0.75, 0.85, 4.3, 0.36, fill_color=BG_SURFACE, border_color=CYAN, border_pt=1.1)
    p1.text_frame.vertical_anchor = MSO_ANCHOR.MIDDLE
    pr = p1.text_frame.paragraphs[0]
    pr.alignment = PP_ALIGN.CENTER
    rr = pr.add_run()
    rr.text = "PROPOSED 3GPP 5G CORE NETWORK FUNCTION"
    rr.font.name = FONT_MONO
    rr.font.size = Pt(10)
    rr.font.bold = True
    rr.font.color.rgb = CYAN

    add_text(
        s,
        0.75,
        1.45,
        7.5,
        1.65,
        "NTPF — Network Topology &\nPosition Function",
        size=40,
        bold=True,
        color=TEXT_PRIMARY,
    )
    add_text(
        s,
        0.75,
        3.25,
        7.3,
        1.15,
        "A formal, deployable 5G Core NF (Nntpf) and mission-control visualization UI tracking real-time 3D positions, kinematics, multi-layer topology, cells, and multi-hop IAB/mIAB routes across mobile and modular 5G networks.",
        size=15,
        color=TEXT_SECONDARY,
    )

    # Badges 2x2 grid (clean margin from right-hand 5-tier card)
    badges = [
        ("3GPP SBA & NEF Aligned", CYAN),
        ("OpenAPI 3.1.0 + ProblemDetails", VIOLET),
        ("OCUDU + Duranta + Open5GS", EMERALD),
        ("Dockerized & Verified (7/7)", AMBER),
    ]
    for bi, (label, col) in enumerate(badges):
        bx = 0.75 + (bi % 2) * 3.65
        by = 4.48 + (bi // 2) * 0.48
        shp = add_rect(s, bx, by, 3.45, 0.36, fill_color=BG_CARD, border_color=col, border_pt=1.0)
        shp.text_frame.vertical_anchor = MSO_ANCHOR.MIDDLE
        pp = shp.text_frame.paragraphs[0]
        pp.alignment = PP_ALIGN.CENTER
        r = pp.add_run()
        r.text = label
        r.font.name = FONT_MONO
        r.font.size = Pt(9.5)
        r.font.bold = True
        r.font.color.rgb = col

    add_text(
        s,
        0.75,
        5.68,
        7.5,
        1.05,
        "Workspace: ocudu-duranta-5g-workspace   |   Git Branch: feat/ntpf-5gc\n"
        "NF Endpoint: http://localhost:8085  (10.53.1.8:8085 on ocudu_ran_net)\n"
        "Interactive Docs: /docs (Swagger UI) · /redoc (ReDoc) · /openapi.json",
        size=10.5,
        color=TEXT_MUTED,
        font=FONT_MONO,
    )

    # Right visual stack: 5 tracked 5G layers
    add_rect(s, 8.65, 0.85, 4.05, 5.85, fill_color=BG_SURFACE, border_color=BORDER_SUBTLE, border_pt=1.2)
    add_text(s, 8.9, 1.05, 3.6, 0.34, "5-TIER MOBILE 5G DIGITAL TWIN", size=11, bold=True, color=CYAN, font=FONT_MONO)

    layers = [
        ("TIER 0 · 5G CORE", "NRF, AMF, SMF, UPF, LMF, NTPF", AMBER),
        ("TIER 1 · CU LAYER", "Mobile / Anchor CU-CP & CU-UP (N2/N3/E1/Xn)", VIOLET),
        ("TIER 2 · DU & IAB", "Donor-DU, Multi-Hop IAB-DU, Rel-18 mIAB-DU", BLUE),
        ("TIER 3 · RU & CELLS", "O-RU / SDR Frontends, NR-CGI, PCI, RF Sectors", TEAL),
        ("TIER 4 · UE & MT", "Access UEs, Co-Located IAB-MT & mIAB-MT", EMERALD),
    ]
    ly = 1.55
    for title_l, desc_l, col_l in layers:
        add_rect(s, 8.9, ly, 3.55, 0.88, fill_color=BG_CARD, border_color=col_l, border_pt=1.1)
        add_rect(s, 8.9, ly + 0.08, 0.08, 0.72, fill_color=col_l, border_color=None, rounded=False)
        add_text(s, 9.1, ly + 0.10, 3.25, 0.28, title_l, size=11, bold=True, color=col_l, font=FONT_MONO)
        add_text(s, 9.1, ly + 0.40, 3.25, 0.40, desc_l, size=10, color=TEXT_SECONDARY)
        ly += 1.02

    # =========================================================================
    # SLIDE 2: WHY NTPF? (BEYOND 3GPP LMF)
    # =========================================================================
    s = prs.slides.add_slide(blank_layout)
    add_header(
        s,
        "MOTIVATION",
        "Why NTPF? Preparing 5G Cores for Fully Mobile & Modular Networks",
        "3GPP LMF assumes fixed towers and tracks only UEs — NTPF tracks the live position and topology of EVERY network element.",
        2,
        total,
        CYAN,
    )

    # Left card: Today's LMF
    add_card_with_title(s, 0.55, 1.25, 5.95, 3.35, "3GPP LMF Today (TS 23.273 / TS 29.572)", ROSE)
    add_bullets(
        s,
        0.78,
        1.72,
        5.55,
        2.75,
        [
            ("UE-Only Scope", "Tracks UE positions via LPP/NRPPa; assumes Core, CU, DU, and RU infrastructure are statically surveyed."),
            ("No Topology Graph", "Cannot represent CU-CP/CU-UP/DU/RU split hierarchies, cell-to-RU bindings, or Xn/F1/E1/N2/N3 links."),
            ("Blind to Multi-Hop IAB", "No visibility into 10-bit BAP addresses, multi-hop wireless backhaul routes, NR-DC SCG legs, or Rel-18 mIAB migration."),
            ("No Platform Co-Location", "Cannot model mobile vehicles or UAVs hosting co-located Core/CU/DU/RU/IAB-MT modules sharing one GNSS/INS feed."),
        ],
        size=11.5,
        lead_color=ROSE,
    )

    # Right card: NTPF
    add_card_with_title(s, 6.80, 1.25, 5.98, 3.35, "NTPF — Network Topology & Position Function (New 5GC NF)", EMERALD)
    add_bullets(
        s,
        7.03,
        1.72,
        5.58,
        2.75,
        [
            ("Whole-Network Kinematics", "Tracks live 3D WGS-84 + ENU position, velocity, heading, attitude, and TS 23.032 GAD uncertainty for ALL 17 node types."),
            ("Multi-Layer Dynamic Graph", "Real-time digital twin across 5GC, CU, DU, RU, Cells, and UEs with 14 3GPP interface link types and live 3D slant-range."),
            ("First-Class IAB / mIAB / NR-DC", "Tracks BAP routing IDs, ordered wireless hop chains, F1-terminating anchor CUs, and full end-to-end UE → UPF path traces."),
            ("Standards-Ready Exposure", "Registers with NRF (TS 29.510), fuses LMF (TS 29.572), and exposes external 3GPP AF APIs (TS 29.522) + live WebSocket UI."),
        ],
        size=11.5,
        lead_color=EMERALD,
    )

    # Bottom 4 mission driver cards
    drivers = [
        ("Expeditionary 5G Bubbles", "Portable core kits, vehicle shelters, and maritime vessels deploying modular RAN on the move.", AMBER),
        ("Airborne & Convoy IAB", "Multi-hop ground + UAV IAB relays dynamically re-parenting as nodes move in 3D space.", CYAN),
        ("Rel-18 Mobile IAB (mIAB)", "Moving cells (PCI 20) roaming between Donor CUs over Xn-C while keeping F1 anchored.", VIOLET),
        ("Closed-Loop RF Digital Twin", "Distance-derived TR 38.901 path loss & delay synced live into ZMQ Virtual RF Broker.", TEAL),
    ]
    dx = 0.55
    for title_d, body_d, col_d in drivers:
        add_card_with_title(s, dx, 4.82, 2.93, 2.08, title_d, col_d)
        add_text(s, dx + 0.18, 5.26, 2.62, 1.48, body_d, size=10.5, color=TEXT_SECONDARY)
        dx += 3.10

    # =========================================================================
    # SLIDE 3: 5GC REFERENCE ARCHITECTURE (SBA)
    # =========================================================================
    s = prs.slides.add_slide(blank_layout)
    add_header(
        s,
        "ARCHITECTURE",
        "3GPP Service-Based Architecture (SBA) & Data Flow",
        "NTPF operates natively on the 5GC SBA alongside NRF, AMF, SMF, UPF, LMF, and NEF with southbound RAN/RF telemetry collectors.",
        3,
        total,
        VIOLET,
    )

    # Row 1: External Consumers & Visualization
    add_rect(s, 0.55, 1.25, 12.23, 1.05, fill_color=BG_SURFACE, border_color=CYAN, border_pt=1.0)
    add_text(s, 0.72, 1.32, 4.5, 0.25, "NORTHBOUND CONSUMERS (EXTERNAL SERVICES & NOC)", size=9.5, bold=True, color=CYAN, font=FONT_MONO)
    nb_boxes = [
        ("NTPF Command Center UI\nhttp://localhost:8085/ (WS + REST)", 0.75, 3.65, CYAN),
        ("External AF / Fleet / C2 Services\n/3gpp-topology-position/v1/{afId}/...", 4.65, 3.95, VIOLET),
        ("OSS/BSS, Swagger & Prometheus\n/docs · /redoc · /metrics · Webhooks", 8.85, 3.70, EMERALD),
    ]
    for lbl, x, w, col in nb_boxes:
        b = add_rect(s, x, 1.62, w, 0.56, fill_color=BG_CARD, border_color=col, border_pt=1.0)
        b.text_frame.vertical_anchor = MSO_ANCHOR.MIDDLE
        pp = b.text_frame.paragraphs[0]
        pp.alignment = PP_ALIGN.CENTER
        r = pp.add_run()
        r.text = lbl
        r.font.name = FONT_SANS
        r.font.size = Pt(9.5)
        r.font.bold = True
        r.font.color.rgb = TEXT_PRIMARY

    # Row 2: 5GC SBA Bus
    add_rect(s, 0.55, 2.55, 12.23, 0.34, fill_color=RGBColor(0x16, 0x26, 0x43), border_color=AMBER, border_pt=1.2)
    add_text(
        s,
        0.65,
        2.59,
        12.0,
        0.26,
        "5G CORE SERVICE-BASED INTERFACE BUS  (HTTP/2 + JSON + TS 29.571 ProblemDetails + OAuth2 Nnrf_AccessToken)",
        size=10,
        bold=True,
        color=AMBER,
        font=FONT_MONO,
        align=PP_ALIGN.CENTER,
    )

    # Row 3: 5GC Network Functions
    nfs = [
        ("NRF", "Nnrf_NFManagement\n10.53.1.2:7777", AMBER, 1.75),
        ("AMF / SMF", "N2 / N4 / UE Reg\n10.53.1.2", AMBER, 1.75),
        ("UPF", "N3 / N6 Data Plane\n10.45.0.1", AMBER, 1.55),
        ("LMF", "Nlmf_Location\nTS 29.572 UE Fixes", VIOLET, 1.75),
        ("NTPF (NEW NF)", "Nntpf SBA + External AF API\nGraph Store · Fusion · Path Trace\n10.53.1.8:8085  (SQLite + WS)", CYAN, 4.75),
    ]
    nx = 0.55
    for title_n, sub_n, col_n, w_n in nfs:
        is_ntpf = "NTPF" in title_n
        add_rect(
            s,
            nx,
            3.12,
            w_n,
            1.42,
            fill_color=RGBColor(0x0E, 0x22, 0x38) if is_ntpf else BG_CARD,
            border_color=col_n,
            border_pt=2.0 if is_ntpf else 1.0,
        )
        add_text(s, nx + 0.10, 3.22, w_n - 0.20, 0.30, title_n, size=12 if is_ntpf else 11, bold=True, color=col_n, align=PP_ALIGN.CENTER)
        add_text(s, nx + 0.10, 3.55, w_n - 0.20, 0.90, sub_n, size=9.5, color=TEXT_SECONDARY, align=PP_ALIGN.CENTER)
        nx += w_n + 0.17

    # Row 4: Southbound Collectors & Telemetry Sources
    add_rect(s, 0.55, 4.82, 12.23, 2.05, fill_color=BG_SURFACE, border_color=BORDER_SUBTLE, border_pt=1.0)
    add_text(s, 0.72, 4.90, 8.0, 0.25, "SOUTHBOUND INGESTION & LIVE 5G STACK COLLECTORS", size=9.5, bold=True, color=EMERALD, font=FONT_MONO)

    collectors = [
        ("Open5GS Collector", "Parses AMF/SMF/UPF configs & logs; tracks gNB N2 links, UE IMSIs & 10.45.x.y PDU IPs.", AMBER),
        ("OCUDU RAN Collector", "Ingests CU-CP/CU-UP/DU YAML + iab_topology_manager logs (BAP, mIAB, NR-DC SCG).", BLUE),
        ("Duranta UE Collector", "Parses Access UE & IAB-MT configs/logs, RSRP, serving PCI, and co-located IPC links.", EMERALD),
        ("ZMQ RF Broker Sync", "Queries 10.53.1.15:5555 status; pushes TR 38.901 atten_db & 23.04 Msps delay.", TEAL),
        ("Platform PNT / LMF", "Accepts RTK-GNSS/INS platform reports & TS 29.572 Nlmf_Location reports via REST.", VIOLET),
    ]
    cx = 0.72
    for ct, cb, ccol in collectors:
        add_rect(s, cx, 5.24, 2.26, 1.46, fill_color=BG_CARD, border_color=ccol, border_pt=1.0)
        add_text(s, cx + 0.10, 5.32, 2.06, 0.28, ct, size=10.5, bold=True, color=ccol)
        add_text(s, cx + 0.10, 5.62, 2.06, 1.00, cb, size=9.0, color=TEXT_SECONDARY)
        cx += 2.40

    # =========================================================================
    # SLIDE 4: UNIFIED INFORMATION MODEL
    # =========================================================================
    s = prs.slides.add_slide(blank_layout)
    add_header(
        s,
        "DATA MODEL",
        "Unified Spatial & Multi-Layer Topological Information Model",
        "Formally specified in TS_NTPF_Architecture_and_SBI.md and enforced via Pydantic v2 + OpenAPI 3.1.0 (50 schemas).",
        4,
        total,
        BLUE,
    )

    cards_model = [
        (
            "1. Platform & Containment",
            AMBER,
            [
                ("7 Types", "FIXED_SITE, GROUND_VEHICLE, AIRBORNE_UAV, MARITIME_VESSEL, PORTABLE_KIT, HANDHELD, SATELLITE."),
                ("Kinematic Inheritance", "Updating a mobile vehicle/UAV automatically propagates 3D position, velocity & attitude to co-located Core/CU/DU/RU/IAB-MT nodes."),
            ],
        ),
        (
            "2. NetworkNode (17 Types / 5 Layers)",
            BLUE,
            [
                ("Full 5G Stack", "CORE (NRF/AMF/SMF/UPF/LMF/NTPF), CU (CU-CP/CU-UP), DU (DU/Donor/IAB/mIAB), RU, UE (UE/IAB-MT/mIAB-MT)."),
                ("3GPP Identities & TTL", "PLMN, TAC, gNB-ID, gNB-DU-ID, 10-bit BAP addr, SUPI, TNL IPs; TTL reaper (ONLINE→STALE→OFFLINE)."),
            ],
        ),
        (
            "3. 3D Kinematics & 10-Tier PNT Fusion",
            CYAN,
            [
                ("WGS-84 + Local ENU", "Lat/Lon/Alt + ECEF slant range + ENU meters + 3D velocity + roll/pitch/yaw + TS 23.032 GAD uncertainty."),
                ("Priority Fusion", "RTK_GNSS (100) > INS (90) > GNSS (85) > LMF_NRPPA (75) > LMF_LPP (70) > RF_RANGING > DEAD_RECKONING."),
            ],
        ),
        (
            "4. CellInfo & RF Sector Geometry",
            TEAL,
            [
                ("NR Radio Params", "NR-CGI, PCI, TAC, DL-ARFCN (632628), Band n78, 20 MHz, 30 kHz SCS, IAB & mIAB support flags."),
                ("Coverage Footprint", "Directional azimuth, beamwidth, tilt, TX power, range_m (or omni) linked to radiating RU and attached UEs."),
            ],
        ),
        (
            "5. TopologyLink (14 3GPP Interfaces)",
            VIOLET,
            [
                ("6 Planes", "Control (SBI/N2/N4/E1/F1-C/Xn-C), User (N3/F1-U/Xn-U), Fronthaul (O-FH), RF Access (Uu), RF BH (MCG/SCG), IPC."),
                ("Live Metrics", "Auto-computed 3D distance_m, TR 38.901 atten_db, RSRP/SINR, propagation latency_ms, and UP/DEGRADED/DOWN state."),
            ],
        ),
        (
            "6. IabRoute, Path Trace & Geofences",
            EMERALD,
            [
                ("BAP Routing State", "20-bit Routing ID (BAP<<10 | PathID), hop chains, MCG vs SCG, DSCP steering, Rel-18 F1-anchor CU."),
                ("Graph & Spatial Ops", "Dijkstra UE→UPF path tracing, bounding-box & proximity queries, and real-time GEOFENCE_ENTER/EXIT alerts."),
            ],
        ),
    ]

    for idx, (ctitle, ccol, citems) in enumerate(cards_model):
        col_i = idx % 3
        row_i = idx // 3
        lx = 0.55 + col_i * 4.16
        ty = 1.25 + row_i * 2.86
        add_card_with_title(s, lx, ty, 3.92, 2.66, ctitle, ccol)
        add_bullets(s, lx + 0.16, ty + 0.46, 3.64, 2.08, citems, size=10.2, lead_color=ccol, space_after=5)

    # =========================================================================
    # SLIDE 5: LIVE UI SHOWCASE 1 — 2-HOP IAB CONVOY
    # =========================================================================
    s = prs.slides.add_slide(blank_layout)
    add_header(
        s,
        "UI SHOWCASE · 01",
        "Mission-Control UI: 2-Hop Mobile IAB Convoy & End-to-End Path Trace",
        "Synchronized Geospatial Tactical Map + 5-Tier 3GPP Logical Graph tracing UE-01 across Ground Relay & Airborne UAV to UPF.",
        5,
        total,
        CYAN,
    )
    add_framed_image(
        s,
        img_dir / "ui_01_2hop_iab_traced.png",
        0.55,
        1.22,
        8.85,
        5.42,
        "Live capture (http://localhost:8085/) — Scenario: iab-2hop-convoy · 19 nodes · 3 cells · 2 BAP routes · 10-hop traced path",
    )
    add_card_with_title(s, 9.60, 1.22, 3.18, 5.42, "Key Visual Capabilities", CYAN)
    add_bullets(
        s,
        9.78,
        1.68,
        2.88,
        4.95,
        [
            ("Dual Synchronized Views", "Select any node, cell, or route to highlight simultaneously on the WGS-84 map and 5-tier 3GPP graph."),
            ("Geospatial Tactical Map", "Displays RF coverage wedges, platform co-location halos, altitude badges (UAV 120m+), trails, and geofences."),
            ("10-Hop UE → UPF Trace", "ue-field-01 → RU-2 → IAB-DU-2 → IAB-MT-2 → RU-1 → IAB-DU-1 → IAB-MT-1 → Donor-DU → CU-UP → UPF."),
            ("Live Kinematics Inspector", "Shows 3GPP IDs, WGS-84/ENU coords, speed, heading, fix source, and inline position override."),
            ("Zero-Build Air-Gap Ready", "Pure ES modules + HTML5 Canvas served directly by NTPF; optional dark OSM tiles."),
        ],
        size=10.2,
        lead_color=CYAN,
        space_after=7,
    )

    # =========================================================================
    # SLIDE 6: LIVE UI SHOWCASE 2 — REL-18 mIAB INTER-DONOR MIGRATION
    # =========================================================================
    s = prs.slides.add_slide(blank_layout)
    add_header(
        s,
        "UI SHOWCASE · 02",
        "Rel-18 Mobile IAB (mIAB): Live Inter-Donor Xn-C Migration",
        "Mobile transit cell (PCI 20) roams from Donor-CU-1 (gNB 411) to Donor-CU-2 (gNB 412) while keeping F1 anchored at Donor-CU-1.",
        6,
        total,
        VIOLET,
    )
    add_framed_image(
        s,
        img_dir / "ui_02_miab_interdonor_handover.png",
        0.55,
        1.22,
        8.85,
        5.55,
        "Live capture — Scenario: miab-interdonor after triggering Rel-18 Inter-Donor Xn Handover",
    )
    add_card_with_title(s, 9.60, 1.22, 3.18, 5.55, "Rel-18 mIAB Highlights", VIOLET)
    add_bullets(
        s,
        9.78,
        1.68,
        2.88,
        4.95,
        [
            ("Dual Donor Architecture", "Donor-CU-1 (F1-Terminating Anchor) and Donor-CU-2 (Target Non-F1-Terminating) linked via Xn-C."),
            ("Moving Onboard Cell", "mIAB-MT + mIAB-DU (PCI 20) + Cabin RU + Passenger UEs inherit live vehicle RTK-GNSS kinematics."),
            ("Live Handover Trigger", "Automatically migrates when crossing the Xn Handover Geofence or on-demand via the Handover control."),
            ("Real-Time Event Feed", "Nntpf_EventExposure WebSocket streams HANDOVER_EVENT, GEOFENCE_ENTER, and updated BAP TNL anchoring."),
        ],
        size=10.4,
        lead_color=VIOLET,
        space_after=8,
    )

    # =========================================================================
    # SLIDE 7: LIVE UI SHOWCASE 3 — NR-DC DUAL-PARENT FAILOVER
    # =========================================================================
    s = prs.slides.add_slide(blank_layout)
    add_header(
        s,
        "UI SHOWCASE · 03",
        "NR-DC Dual-Parent IAB & Resilient BH-RLF Failover",
        "Simultaneous MCG (path_id=0) + SCG (path_id=1, DSCP EF) wireless backhaul with instant failover visualization upon Cut BH.",
        7,
        total,
        EMERALD,
    )
    add_framed_image(
        s,
        img_dir / "ui_03_nrdc_failover.png",
        0.55,
        1.22,
        8.85,
        5.55,
        "Live capture — Scenario: nrdc-dual-parent after Cut BH (MCG link red/DOWN; UE path rerouted via SCG Donor-DU)",
    )
    add_card_with_title(s, 9.60, 1.22, 3.18, 5.55, "Resilience & Controls", EMERALD)
    add_bullets(
        s,
        9.78,
        1.68,
        2.88,
        4.95,
        [
            ("Dual-CG Visibility", "Distinct visual encoding for UU_BH_MCG (cyan) and UU_BH_SCG (magenta) backhaul legs."),
            ("Fault Injection", "Top bar Cut BH / Restore BH buttons simulate BH-RLF and emit LINK_STATE_CHANGED + IAB_ROUTE_UPDATED."),
            ("Dynamic Rerouting", "End-to-end UE path tracer immediately computes the surviving SCG route through du-scg → cu-up-mn → upf-0."),
            ("Interactive Drag-to-Move", "Hold Shift + Drag any node or platform on the map to inject live POST /nntpf-position/v1/reports updates."),
        ],
        size=10.4,
        lead_color=EMERALD,
        space_after=8,
    )

    # =========================================================================
    # SLIDE 8: EXTERNAL & 3GPP SBA APIS + SWAGGER UI
    # =========================================================================
    s = prs.slides.add_slide(blank_layout)
    add_header(
        s,
        "3GPP APIS",
        "Standardized External Service & 5GC SBA APIs (OpenAPI 3.1.0)",
        "Same conventions as AMF/SMF/NRF/LMF/NEF: camelCase TS 29.522/29.572 schemas, RFC 7807 ProblemDetails, ETag/304, 201+Location.",
        8,
        total,
        AMBER,
    )

    # Left column: API surface summary + ProblemDetails code box
    add_card_with_title(s, 0.55, 1.22, 5.65, 3.32, "External AF & Internal SBA Endpoints", AMBER)
    add_bullets(
        s,
        0.73,
        1.66,
        5.32,
        2.78,
        [
            ("External AF API (TS 29.522)", "/3gpp-topology-position/v1/{afId}/{topology, nodes, nodes/{id}/location, cells, iab-routes, paths/{id}, subscriptions}"),
            ("Internal SBA (Nntpf)", "/nntpf-registry/v1 · /nntpf-position/v1 (incl. /lmf-reports) · /nntpf-topology/v1 · /nntpf-events/v1 · /nntpf-ops/v1"),
            ("Real-Time Streams", "WS /nntpf-events/v1/stream (snapshot + live deltas), SSE /nntpf-events/v1/sse, and HTTP webhook callbacks."),
            ("3GPP Headers & Caching", "3gpp-Sbi-Sender-Timestamp, X-NTPF-Revision, ETag / If-None-Match (304), Location header on 201 Created."),
        ],
        size=10.2,
        lead_color=AMBER,
        space_after=6,
    )

    # Code card: ProblemDetails example
    add_card_with_title(s, 0.55, 4.70, 5.65, 2.15, "TS 29.571 ProblemDetails (application/problem+json)", ROSE, fill_color=BG_CODE)
    add_text(
        s,
        0.73,
        5.12,
        5.35,
        1.65,
        '{\n'
        '  "type": "urn:3gpp:ntpf:problem:context-not-found",\n'
        '  "title": "Resource Not Found",\n'
        '  "status": 404,\n'
        '  "detail": "Node \'ue-999\' not found",\n'
        '  "cause": "CONTEXT_NOT_FOUND"\n'
        '}',
        size=9.5,
        color=CYAN,
        font=FONT_MONO,
    )

    # Right column: Live Swagger UI screenshot (tight 16:10 frame) + External curl example
    add_framed_image(
        s,
        img_dir / "ui_04_swagger_api_docs.png",
        6.42,
        1.22,
        6.36,
        3.98,
        "Live Swagger UI: http://localhost:8085/docs  |  ReDoc: /redoc  |  Guide: docs/ntpf/API_GUIDE.md",
    )
    add_card_with_title(s, 6.42, 5.62, 6.36, 1.23, "External AF Quick Call (TS 29.522 / 29.572)", CYAN, fill_color=BG_CODE)
    add_text(
        s,
        6.60,
        6.00,
        6.05,
        0.78,
        'curl -s http://localhost:8085/3gpp-topology-position/v1/fleet-c2/topology\n'
        'curl -s http://localhost:8085/3gpp-topology-position/v1/fleet-c2/nodes/iab-du-2/location',
        size=8.8,
        color=EMERALD,
        font=FONT_MONO,
    )

    # =========================================================================
    # SLIDE 9: LIVE 5G STACK INTEGRATION
    # =========================================================================
    s = prs.slides.add_slide(blank_layout)
    add_header(
        s,
        "INTEGRATION",
        "Native Integration with OCUDU + Duranta + Open5GS + ZMQ Broker",
        "Switch scenario to 'live-stack' to ingest topology directly from the running 5G containers without modifying RAN C++ code.",
        9,
        total,
        TEAL,
    )

    integ = [
        (
            "Open5GS 5G Core (10.53.1.2)",
            AMBER,
            [
                ("NRF Registration", "NrfRegistrationClient calls PUT /nnrf-nfm/v1/nf-instances/{id} + periodic PATCH heartbeats (auto-fallback to STANDALONE)."),
                ("Live Core Collector", "Reads configs/open5gs/*.yaml and logs/open5gs/{amf,smf,upf}.log to track NRF/AMF/SMF/UPF, N2 gNBs, UE IMSIs & 10.45.x.y IPs."),
            ],
        ),
        (
            "OCUDU Split RAN (10.53.1.10–12)",
            BLUE,
            [
                ("Config & Log Ingestion", "Parses cu_cp.yml, cu_up.yml, du_zmq_broker.yml to discover CU-CP, CU-UP, DU, RU (ru_sdr), and NR Cells."),
                ("IAB / mIAB Live Parser", "Matches exact iab_topology_manager.cpp log events: Donor-DU, child IAB-MT/IAB-DU binding, BAP routes, migration & NR-DC SCG."),
            ],
        ),
        (
            "Duranta 5G NR UE (10.53.1.20)",
            EMERALD,
            [
                ("UE & IAB-MT Telemetry", "Parses configs/duranta/*.conf and logs/duranta/*.log for IMSI/SUPI, serving PCI, RSRP dBm, and oaitun_ue1 IP."),
                ("Co-Located IPC Links", "Links IAB-MT / mIAB-MT to co-located OCUDU IAB-DU on the same mobile platform via COLOCATED_IPC edges."),
            ],
        ),
        (
            "ZMQ Virtual RF Broker (10.53.1.15:5555)",
            TEAL,
            [
                ("Live Matrix Polling", "Sends TCP JSON {\"cmd\":\"status\"} to ingest real attached RF nodes, active RF links, attenuation dB & delay samples."),
                ("Closed-Loop RF Sync", "POST /nntpf-topology/v1/sync-rf-broker computes 3D TR 38.901 UMi path loss & 23.04 Msps delay and pushes set_bidir updates."),
            ],
        ),
    ]
    for idx, (ititle, icol, iitems) in enumerate(integ):
        ci = idx % 2
        ri = idx // 2
        lx = 0.55 + ci * 6.22
        ty = 1.25 + ri * 2.86
        add_card_with_title(s, lx, ty, 6.00, 2.66, ititle, icol)
        add_bullets(s, lx + 0.18, ty + 0.48, 5.68, 2.05, iitems, size=10.8, lead_color=icol, space_after=8)

    # =========================================================================
    # SLIDE 10: HOW TO SET UP & DEPLOY EVERYTHING
    # =========================================================================
    s = prs.slides.add_slide(blank_layout)
    add_header(
        s,
        "DEPLOYMENT GUIDE",
        "How to Set Up, Run & Configure NTPF",
        "Deploy standalone in seconds or overlay onto docker-compose.yml / docker-compose.iab-2hop.yml on ocudu_ran_net.",
        10,
        total,
        EMERALD,
    )

    # Left: Deployment commands
    add_card_with_title(s, 0.55, 1.25, 7.25, 5.60, "Step-by-Step Setup & Deployment Commands", EMERALD, fill_color=BG_CODE)
    cmd_text = (
        "# 1. Switch to the NTPF feature branch\n"
        "git checkout feat/ntpf-5gc\n\n"
        "# 2. Option A — Deploy NTPF in Docker (Recommended, exposes :8085)\n"
        "make ntpf-up\n"
        "#    Or overlay directly onto the full 5G SA / 2-Hop IAB stack:\n"
        "docker compose -f docker-compose.yml -f docker-compose.ntpf.yml up -d\n"
        "docker compose -f docker-compose.iab-2hop.yml -f docker-compose.ntpf.yml up -d\n\n"
        "# 3. Option B — Run locally in Python 3.12 virtualenv\n"
        "python3 -m venv services/ntpf/.venv\n"
        "services/ntpf/.venv/bin/pip install -r services/ntpf/requirements.txt\n"
        "make ntpf-local\n\n"
        "# 4. Run full automated unit, API & OpenAPI verification suite\n"
        "make ntpf-test\n\n"
        "# 5. Smoke-test External 3GPP AF API & Health\n"
        "curl -s http://localhost:8085/healthz\n"
        "curl -s http://localhost:8085/3gpp-topology-position/v1/demo-af/topology"
    )
    add_text(s, 0.78, 1.68, 6.85, 5.05, cmd_text, size=10.0, color=TEXT_PRIMARY, font=FONT_MONO)

    # Right top: URLs & Endpoints
    add_card_with_title(s, 8.02, 1.25, 4.76, 2.72, "Runtime URLs & Network Addressing", CYAN)
    add_bullets(
        s,
        8.20,
        1.68,
        4.45,
        2.20,
        [
            ("Visualization UI", "http://localhost:8085/"),
            ("Swagger / ReDoc", "http://localhost:8085/docs  &  /redoc"),
            ("Container SBI IP", "10.53.1.8:8085 (ocudu_ran_net)"),
            ("WebSocket Stream", "ws://localhost:8085/nntpf-events/v1/stream"),
            ("Prometheus Metrics", "http://localhost:8085/metrics"),
        ],
        size=10.5,
        lead_color=CYAN,
        space_after=6,
    )

    # Right bottom: Config & Env vars
    add_card_with_title(s, 8.02, 4.15, 4.76, 2.70, "Configuration (configs/ntpf/ntpf.yaml)", VIOLET)
    add_bullets(
        s,
        8.20,
        4.58,
        4.45,
        2.18,
        [
            ("NTPF_DEFAULT_SCENARIO", "iab-2hop-convoy | miab-interdonor | nrdc-dual-parent | baseline-sa | live-stack"),
            ("NTPF_NRF_URI", "Open5GS/Aether NRF SBI URL (default http://10.53.1.2:7777)"),
            ("NTPF_HOST_PORT", "Host port binding (default 8085)"),
            ("Persistence Volume", "Docker volume ntpf-data:/data stores SQLite WAL graph & trajectory DB"),
        ],
        size=10.0,
        lead_color=VIOLET,
        space_after=6,
    )

    # =========================================================================
    # SLIDE 11: DELIVERABLES & VERIFICATION SCORECARD
    # =========================================================================
    s = prs.slides.add_slide(blank_layout)
    add_header(
        s,
        "VERIFICATION",
        "Deliverables Inventory & Verification Scorecard",
        "Every specification, API endpoint, collector, container image, and UI workflow has been automatically and visually verified.",
        11,
        total,
        BLUE,
    )

    # Left: Deliverables table
    add_card_with_title(s, 0.55, 1.25, 6.75, 5.60, "Repository Deliverables (Branch: feat/ntpf-5gc)", BLUE)
    deliverables = [
        ("docs/ntpf/TS_NTPF_Architecture_and_SBI.md", "Formal 3GPP Stage 1/2/3 Technical Specification + Mermaid diagrams"),
        ("docs/ntpf/API_GUIDE.md", "External AF & Internal SBA developer guide with curl/Python/JS"),
        ("docs/ntpf/openapi/Nntpf_TopologyPosition.yaml", "Validated OpenAPI 3.1.0 contract (36 endpoints, 50 schemas)"),
        ("docs/ntpf/requirements.yaml", "20 traceable REQ-NTPF-* requirements mapped to code & tests"),
        ("docs/ntpf/NTPF_Overview_and_Deployment_Deck.pptx", "This presentation + live UI screenshots (docs/ntpf/images/)"),
        ("services/ntpf/ntpf/", "FastAPI NF, SQLite store, geodesy, NRF client, 4 collectors, scenarios"),
        ("services/ntpf/ntpf/api/{external,problems}.py", "TS 29.522 external AF API + TS 29.571 ProblemDetails handlers"),
        ("web/ntpf-ui/", "Zero-build mission-control Geospatial Map + 5-Tier Logical Graph UI"),
        ("docker/ntpf/ + docker-compose.ntpf.yml + Makefile", "Deployable Ubuntu/Python 3.12 container & Compose overlay"),
    ]
    dy = 1.70
    for path_s, desc_s in deliverables:
        add_text(s, 0.75, dy, 6.35, 0.22, path_s, size=9.2, bold=True, color=CYAN, font=FONT_MONO)
        add_text(s, 0.75, dy + 0.21, 6.35, 0.24, desc_s, size=9.2, color=TEXT_SECONDARY)
        dy += 0.55

    # Right: Verification Scorecard
    add_card_with_title(s, 7.55, 1.25, 5.23, 5.60, "Verification Results (All Passing)", EMERALD)
    checks = [
        ("PASS", "Geodesy & 3GPP TR 38.901 RF Math", "ECEF/ENU, slant range, path loss, 23.04 Msps delay"),
        ("PASS", "Platform Inheritance & PNT Fusion", "RTK-GNSS > RF-Ranging priority + force override"),
        ("PASS", "LMF TS 29.572 + Geofences + TTL Reaper", "Auto-UE creation, enter/exit alerts, ONLINE→STALE→OFFLINE"),
        ("PASS", "Full Nntpf SBA REST + WebSocket", "Snapshots, 10-hop path trace, mIAB HO, NR-DC failover"),
        ("PASS", "3GPP External AF API + ProblemDetails", "camelCase TS 29.522/29.572, ETag 304, 201+Location, 404/422 JSON"),
        ("PASS", "Live Stack Collectors", "Parsed real workspace Open5GS/OCUDU/Duranta configs & IAB logs"),
        ("PASS", "OpenAPI 3.1.0 & JS ESM Syntax", "All 168 $ref pointers valid; node --check exit 0 on UI"),
        ("PASS", "Docker Container & Live Browser UI", "ocudu-ntpf healthy on :8085; 0 console/network errors"),
    ]
    cy = 1.72
    for status_c, name_c, detail_c in checks:
        pill = add_rect(s, 7.75, cy + 0.04, 0.64, 0.26, fill_color=RGBColor(0x06, 0x3B, 0x2B), border_color=EMERALD, border_pt=0.9)
        pill.text_frame.vertical_anchor = MSO_ANCHOR.MIDDLE
        pp = pill.text_frame.paragraphs[0]
        pp.alignment = PP_ALIGN.CENTER
        r = pp.add_run()
        r.text = status_c
        r.font.name = FONT_MONO
        r.font.size = Pt(8.5)
        r.font.bold = True
        r.font.color.rgb = EMERALD

        add_text(s, 8.48, cy, 4.18, 0.22, name_c, size=10.0, bold=True, color=TEXT_PRIMARY)
        add_text(s, 8.48, cy + 0.22, 4.18, 0.24, detail_c, size=8.8, color=TEXT_SECONDARY)
        cy += 0.62

    # =========================================================================
    # SLIDE 12: ROADMAP & NEXT STEPS
    # =========================================================================
    s = prs.slides.add_slide(blank_layout)
    add_header(
        s,
        "ROADMAP",
        "Production Deployment Roadmap & Next Steps",
        "Clear engineering path from verified containerized testbed NF to hardened field-deployed mobile 5G core capability.",
        12,
        total,
        CYAN,
    )

    phases = [
        (
            "PHASE 1 · COMPLETE",
            "Formal Spec, Core NF & UI",
            EMERALD,
            [
                "3GPP Stage 1/2/3 spec & OpenAPI 3.1.0",
                "Deployable FastAPI NTPF + SQLite + WS",
                "3GPP TS 29.522 External AF + ProblemDetails",
                "Open5GS/OCUDU/Duranta/ZMQ collectors",
                "Dual Map + Logical Graph Command UI",
            ],
        ),
        (
            "PHASE 2 · NEXT",
            "Aether SD-Core & OCUDU WS",
            CYAN,
            [
                "Add Intel Aether SD-Core collector (AMF/NRF/BESS-UPF on aether_cp_net)",
                "Subscribe directly to OCUDU remote_control WebSocket JSON metrics",
                "Auto-register NTPF into Aether NRF over HTTPS SBI",
            ],
        ),
        (
            "PHASE 3 · SECURITY",
            "3GPP Zero-Trust Hardening",
            VIOLET,
            [
                "Enforce TLS 1.3 mTLS across all Nntpf & external AF endpoints",
                "Validate Nnrf_AccessToken OAuth2 JWT scopes per NF/AF",
                "SUPI → GPSI pseudonymization for untrusted external AFs",
                "PostgreSQL + PostGIS HA backend for multi-region scale",
            ],
        ),
        (
            "PHASE 4 · FIELD OTA",
            "Hardware PNT & Mobile HIL",
            AMBER,
            [
                "Deploy lightweight gpsd / NMEA / MAVLink PNT agents on mobile vehicles & UAVs",
                "Validate on 3-PC / 4-USRP B210 OTA mobile IAB testbed",
                "Package Helm chart for tactical Kubernetes / K3s edge nodes",
            ],
        ),
    ]
    px = 0.55
    for ptag, ptitle, pcol, pitems in phases:
        add_rect(s, px, 1.35, 2.93, 5.25, fill_color=BG_CARD, border_color=pcol, border_pt=1.3)
        add_rect(s, px, 1.35, 2.93, 0.42, fill_color=BG_SURFACE, border_color=pcol, border_pt=1.0, rounded=False)
        add_text(s, px + 0.12, 1.43, 2.70, 0.28, ptag, size=9.5, bold=True, color=pcol, font=FONT_MONO)
        add_text(s, px + 0.14, 1.90, 2.66, 0.44, ptitle, size=13, bold=True, color=TEXT_PRIMARY)
        add_bullets(s, px + 0.14, 2.46, 2.68, 3.95, pitems, size=10.2, lead_color=pcol, space_after=8)
        px += 3.10

    out_path = docs_dir / "NTPF_Overview_and_Deployment_Deck.pptx"
    prs.save(str(out_path))
    return out_path


if __name__ == "__main__":
    out = build_deck(Path(__file__).resolve().parent)
    print(f"Generated PowerPoint deck: {out}")
