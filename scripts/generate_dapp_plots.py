#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-3-Clause-Clear
"""
Generate publication-grade visual charts from measured C++ benchmark CSV outputs
for the Commercial OCUDU Beam Nulling & Interference Cancellation dApp documentation
and presentation deck.
"""

import argparse
import csv
from pathlib import Path
from typing import Dict, List

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np


def load_csv(path: Path) -> List[Dict[str, str]]:
    with path.open("r", encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def style_axes(ax: plt.Axes) -> None:
    ax.set_facecolor("#F8FAFC")
    ax.grid(True, linestyle="--", alpha=0.45, color="#94A3B8")
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    ax.spines["left"].set_color("#475569")
    ax.spines["bottom"].set_color("#475569")


def plot_beampattern(csv_dir: Path, out_dir: Path) -> None:
    rows = load_csv(csv_dir / "beampattern.csv")
    angles = np.array([float(r["angle_deg"]) for r in rows])
    mrc = np.array([float(r["mrc_gain_db"]) for r in rows])
    mvdr = np.array([float(r["fast_mvdr_gain_db"]) for r in rows])

    fig, ax = plt.subplots(figsize=(9.5, 4.8), dpi=200)
    fig.patch.set_facecolor("white")
    style_axes(ax)

    ax.plot(angles, mrc, label="Conventional MRC (Unconstrained)", color="#94A3B8", linestyle="--", linewidth=1.8)
    ax.plot(angles, mvdr, label="Fast OAS-MVDR / MMSE-IRC dApp (Cholesky)", color="#0F4C81", linewidth=2.4)

    # Annotate UE and Jammers
    ax.axvline(15.0, color="#10B981", linestyle=":", linewidth=1.8)
    ax.annotate("Desired UE (+15°)\nDistortionless 0.00 dB",
                xy=(15.0, 0.0), xytext=(23.0, -7.5),
                fontsize=9.5, fontweight="bold", color="#065F46",
                arrowprops=dict(arrowstyle="->", color="#10B981", lw=1.4),
                bbox=dict(boxstyle="round,pad=0.3", fc="#ECFDF5", ec="#10B981"))

    j1_idx = int(np.argmin(np.abs(angles - (-35.0))))
    j2_idx = int(np.argmin(np.abs(angles - 50.0)))
    ax.axvline(-35.0, color="#DC2626", linestyle=":", linewidth=1.5)
    ax.scatter([-35.0], [mvdr[j1_idx]], color="#DC2626", s=55, zorder=5)
    ax.annotate(f"Jammer 1 (-35°, +30 dB)\nNull = {mvdr[j1_idx]:.1f} dB",
                xy=(-35.0, mvdr[j1_idx]), xytext=(-82.0, -52.0),
                fontsize=9, fontweight="bold", color="#991B1B",
                arrowprops=dict(arrowstyle="->", color="#DC2626", lw=1.4),
                bbox=dict(boxstyle="round,pad=0.3", fc="#FEF2F2", ec="#DC2626"))

    ax.axvline(50.0, color="#DC2626", linestyle=":", linewidth=1.5)
    j2_y = max(float(mvdr[j2_idx]), -94.0)
    ax.scatter([50.0], [j2_y], color="#DC2626", s=55, zorder=5)
    ax.annotate(f"Jammer 2 (+50°, +25 dB)\nNull = {mvdr[j2_idx]:.1f} dB",
                xy=(50.0, j2_y), xytext=(55.0, -56.0),
                fontsize=9, fontweight="bold", color="#991B1B",
                arrowprops=dict(arrowstyle="->", color="#DC2626", lw=1.4),
                bbox=dict(boxstyle="round,pad=0.3", fc="#FEF2F2", ec="#DC2626"))

    ax.set_xlim(-90, 90)
    ax.set_ylim(-98, 8)
    ax.set_xlabel("Azimuth Angle of Arrival (degrees)", fontsize=11, fontweight="bold", color="#1E293B")
    ax.set_ylabel("Spatial Array Response (dB)", fontsize=11, fontweight="bold", color="#1E293B")
    ax.set_title("8-Rx ULA Spatial Beampattern: Distortionless UE Gain + Dual-Jammer Null Steering",
                 fontsize=12, fontweight="bold", color="#0F172A", pad=10)
    ax.legend(loc="upper left", frameon=True, facecolor="white", edgecolor="#CBD5E1", fontsize=9)
    fig.tight_layout()
    fig.savefig(out_dir / "fig1_beampattern_nulling.png", dpi=200)
    plt.close(fig)


def plot_sinr_vs_jsr(csv_dir: Path, out_dir: Path) -> None:
    rows = load_csv(csv_dir / "sinr_vs_jsr.csv")
    jsr = np.array([float(r["jsr_db"]) for r in rows])
    conv = np.array([float(r["conv_mrc_db"]) for r in rows])
    fcme = np.array([float(r["fcme_only_db"]) for r in rows])
    smi = np.array([float(r["naive_smi_mvdr_db"]) for r in rows])
    hybrid = np.array([float(r["hybrid_fcme_fast_mvdr_db"]) for r in rows])

    fig, ax = plt.subplots(figsize=(9.5, 4.8), dpi=200)
    fig.patch.set_facecolor("white")
    style_axes(ax)

    ax.plot(jsr, conv, "o--", color="#64748B", linewidth=2.0, markersize=6, label="Conventional MRC / Scalar MMSE")
    ax.plot(jsr, fcme, "s:", color="#F59E0B", linewidth=2.0, markersize=5, label="FCME Frequency Excision Only (Wideband)")
    ax.plot(jsr, smi, "^-.", color="#06B6D4", linewidth=1.8, markersize=6, label="Naive SMI-MVDR (No Shrinkage)")
    ax.plot(jsr, hybrid, "D-", color="#0F4C81", linewidth=2.8, markersize=7,
            label="Hybrid FCME + Subspace-OAS Fast MVDR (Recommended)")

    # Highlight 5G NR 64-QAM / QPSK operating thresholds
    ax.axhline(15.0, color="#10B981", linestyle="--", linewidth=1.1, alpha=0.8)
    ax.text(-4.5, 15.8, "64-QAM Operating Threshold (~15 dB)", fontsize=8.5, color="#047857", fontweight="bold")
    ax.axhline(0.0, color="#EF4444", linestyle="--", linewidth=1.1, alpha=0.7)
    ax.text(-4.5, 0.8, "Link Failure Threshold (0 dB)", fontsize=8.5, color="#B91C1C", fontweight="bold")

    gain_35 = hybrid[-1] - conv[-1]
    ax.annotate(f"+{gain_35:.1f} dB SINR Gain\nat JSR = +35 dB",
                xy=(35.0, hybrid[-1]), xytext=(19.5, 9.0),
                fontsize=9.5, fontweight="bold", color="#0F4C81",
                arrowprops=dict(arrowstyle="->", color="#0F4C81", lw=1.6),
                bbox=dict(boxstyle="round,pad=0.35", fc="#EFF6FF", ec="#0F4C81"))

    ax.set_xlim(-6, 37)
    ax.set_ylim(-18, 30)
    ax.set_xlabel("Jammer-to-Signal Ratio, JSR (dB) — 2 Simultaneous Wideband Directional Jammers",
                  fontsize=10.5, fontweight="bold", color="#1E293B")
    ax.set_ylabel("Post-Equalization PUSCH SINR (dB)", fontsize=10.5, fontweight="bold", color="#1E293B")
    ax.set_title("4-Rx 5G NR PUSCH (20 MHz, 51 PRBs): Post-Equalization SINR vs. Jammer Power",
                 fontsize=12.5, fontweight="bold", color="#0F172A", pad=12)
    ax.legend(loc="lower left", frameon=True, facecolor="white", edgecolor="#CBD5E1", fontsize=9)
    fig.tight_layout()
    fig.savefig(out_dir / "fig2_sinr_vs_jsr.png", dpi=200)
    plt.close(fig)


def plot_snapshot_and_fcme(csv_dir: Path, out_dir: Path) -> None:
    snap_rows = load_csv(csv_dir / "snapshot_robustness.csv")
    fcme_rows = load_csv(csv_dir / "fcme_narrowband.csv")

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(11.5, 4.6), dpi=200)
    fig.patch.set_facecolor("white")
    style_axes(ax1)
    style_axes(ax2)

    # Panel A: Finite-Snapshot Robustness (8-Rx)
    prgs = [r["prg_prbs"] + f" PRB\n({r['snapshots']})" for r in snap_rows]
    x = np.arange(len(prgs))
    w = 0.25
    ax1.bar(x - w, [float(r["fixed_dl_db"]) for r in snap_rows], width=w, color="#F59E0B", label="Fixed Diag. Loading (5%)")
    ax1.bar(x, [float(r["naive_smi_db"]) for r in snap_rows], width=w, color="#06B6D4", label="Naive SMI-MVDR")
    ax1.bar(x + w, [float(r["oas_fast_mvdr_db"]) for r in snap_rows], width=w, color="#0F4C81",
            label="Subspace-OAS Fast MVDR")
    ax1.axhline(float(snap_rows[0]["conv_mrc_db"]), color="#DC2626", linestyle="--", linewidth=1.4,
                label="Conventional MRC (-12 dB)")
    ax1.set_xticks(x)
    ax1.set_xticklabels(prgs, fontsize=8.5)
    ax1.set_ylabel("Post-EQ SINR (dB)", fontsize=10, fontweight="bold", color="#1E293B")
    ax1.set_xlabel("Subband PRG Size (DM-RS Snapshots)", fontsize=10, fontweight="bold", color="#1E293B")
    ax1.set_title("A. Finite-Snapshot Stability (8-Rx, 25 dB JSR)", fontsize=11, fontweight="bold", color="#0F172A")
    ax1.set_ylim(-15, 31)
    ax1.legend(loc="lower right", fontsize=8, frameon=True, facecolor="white")

    # Panel B: Narrowband/Pulsed Jamming — FCME 1-Rx & Hybrid 4-Rx
    pcts = [int(r["jammed_pct"]) for r in fcme_rows]
    conv_nb = [float(r["conv_sinr_db"]) for r in fcme_rows]
    fcme_1rx = [float(r["fcme_1rx_sinr_db"]) for r in fcme_rows]
    hyb_4rx = [float(r["hybrid_4rx_sinr_db"]) for r in fcme_rows]

    ax2.plot(pcts, conv_nb, "o--", color="#64748B", linewidth=1.8, label="1-Rx Conventional MRC")
    ax2.plot(pcts, fcme_1rx, "s-", color="#F59E0B", linewidth=2.2, label="1-Rx FCME Soft-Excision")
    ax2.plot(pcts, hyb_4rx, "D-", color="#0F4C81", linewidth=2.5, label="4-Rx Hybrid FCME + Fast MVDR")
    ax2.set_xlabel("Jammed Bandwidth Fraction (% of PRBs, +25 dB JSR)", fontsize=10, fontweight="bold", color="#1E293B")
    ax2.set_ylabel("Post-EQ SINR (dB)", fontsize=10, fontweight="bold", color="#1E293B")
    ax2.set_title("B. Partial-Band Jamming (FCME Pd=100%, Noise Err <0.1 dB)", fontsize=11, fontweight="bold", color="#0F172A")
    ax2.set_ylim(-45, 32)
    ax2.legend(loc="center right", fontsize=8.5, frameon=True, facecolor="white")

    fig.tight_layout()
    fig.savefig(out_dir / "fig3_snapshot_and_fcme.png", dpi=200)
    plt.close(fig)


def plot_realtime_latency(csv_dir: Path, out_dir: Path) -> None:
    rows = load_csv(csv_dir / "realtime_latency.csv")
    labels = [r["profile"].replace("_", " ") for r in rows]
    p50 = [float(r["p50_us"]) for r in rows]
    p99 = [float(r["p99_us"]) for r in rows]

    fig, ax = plt.subplots(figsize=(10.2, 4.9), dpi=200)
    fig.patch.set_facecolor("white")
    style_axes(ax)

    y = np.arange(len(labels))
    h = 0.36
    b1 = ax.barh(y - h / 2, p50, height=h, color="#0F4C81", label="Median Latency (P50, Single CPU Core)")
    b2 = ax.barh(y + h / 2, p99, height=h, color="#38BDF8", label="Tail Latency (P99, Single CPU Core)")

    ax.axvline(500.0, color="#10B981", linestyle="--", linewidth=1.8, label="5G NR 30 kHz Slot Duration (500 µs)")
    ax.axvline(2000.0, color="#DC2626", linestyle="-.", linewidth=1.8, label="OCUDU Class-A Demod Wall Budget (2000 µs)")

    for bar in b1:
        val = bar.get_width()
        ax.text(val + 35, bar.get_y() + bar.get_height() / 2, f"{val:.0f} µs", va="center", fontsize=8.5,
                fontweight="bold", color="#0F4C81")
    for bar in b2:
        val = bar.get_width()
        ax.text(val + 35, bar.get_y() + bar.get_height() / 2, f"{val:.0f} µs", va="center", fontsize=8,
                color="#0369A1")

    ax.set_yticks(y)
    ax.set_yticklabels(labels, fontsize=9.5, fontweight="bold", color="#1E293B")
    ax.invert_yaxis()
    ax.set_xlim(0, max(p99) * 1.20)
    ax.set_xlabel("Measured Execution Latency (µs) — AVX2/FMA Single Core, Zero Heap Allocation",
                  fontsize=10.5, fontweight="bold", color="#1E293B")
    ax.set_title("Real-Time Per-Slot Latency Across Commercial 5G NR Profiles (Single CPU Core)",
                 fontsize=11.5, fontweight="bold", color="#0F172A", pad=10)
    ax.legend(loc="upper right", frameon=True, facecolor="white", edgecolor="#CBD5E1", fontsize=8.5)
    fig.tight_layout()
    fig.savefig(out_dir / "fig4_realtime_latency.png", dpi=200)
    plt.close(fig)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--csv-dir", type=Path, required=True)
    parser.add_argument("--out-dir", type=Path, required=True)
    args = parser.parse_args()
    args.out_dir.mkdir(parents=True, exist_ok=True)

    plot_beampattern(args.csv_dir, args.out_dir)
    plot_sinr_vs_jsr(args.csv_dir, args.out_dir)
    plot_snapshot_and_fcme(args.csv_dir, args.out_dir)
    plot_realtime_latency(args.csv_dir, args.out_dir)
    print(f"Generated 4 benchmark figures in {args.out_dir}")


if __name__ == "__main__":
    main()
