#!/usr/bin/env python3
"""Generate publication-grade 300-DPI empirical figures for VeriAgent README and reports."""

from __future__ import annotations

from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
ASSETS = ROOT / "assets"
ASSETS.mkdir(parents=True, exist_ok=True)

plt.rcParams.update(
    {
        "font.family": "DejaVu Sans",
        "font.size": 10,
        "axes.titlesize": 11.5,
        "axes.titleweight": "bold",
        "axes.labelsize": 10,
        "axes.spines.top": False,
        "axes.spines.right": False,
        "axes.grid": True,
        "grid.alpha": 0.25,
        "grid.linestyle": "--",
        "figure.facecolor": "white",
        "axes.facecolor": "#fbfcfd",
    }
)


def make_post_training_evolution() -> None:
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(13.2, 5.2), dpi=300, gridspec_kw={"width_ratios": [1.35, 1.0]})

    models = [
        "Base\n(Qwen3-8B)",
        "SFT-v2\n(420 pool)",
        "DPO-v2\n(6.5% on-pol\nG6 REJECT)",
        "DPO-v3\n(100% on-pol\nold pool)",
        "RPO-v4\n(RCA 548\n+0.25 NLL)",
        "RPO-v5\n(548+360\nSFT replay)",
    ]
    v1 = [31.82, 50.00, 46.59, 50.00, 52.27, 51.14]
    v2 = [29.55, 53.41, 50.00, 52.27, 55.68, 53.41]
    x = np.arange(len(models))
    w = 0.36

    b1 = ax1.bar(x - w / 2, v1, w, label="Olist v1 (Frozen Baseline)", color="#6b8ba4", edgecolor="white")
    b2 = ax1.bar(x + w / 2, v2, w, label="Olist v2 (Half-Open Fixed)", color="#1f6f8b", edgecolor="white")
    b2[2].set_color("#c95b5b")  # Highlight DPO-v2 collapse
    b2[4].set_color("#2a9d8f")  # Highlight RPO-v4 new peak
    b2[5].set_color("#3a86a8")  # Highlight RPO-v5 replay balance

    for bars in (b1, b2):
        for bar in bars:
            h = bar.get_height()
            ax1.text(
                bar.get_x() + bar.get_width() / 2,
                h + 0.9,
                f"{h:.1f}%",
                ha="center",
                va="bottom",
                fontsize=7.6,
                fontweight="bold",
                color="#222",
            )

    ax1.set_xticks(x)
    ax1.set_xticklabels(models, fontsize=8.0)
    ax1.set_ylim(0, 72)
    ax1.set_ylabel("End-to-End Pass Rate (%)")
    ax1.set_title("A. 6-Stage Post-Training Evolution (Olist 88-Task Benchmark)")
    ax1.legend(loc="upper left", frameon=True, facecolor="white", framealpha=0.9, fontsize=8.5)
    ax1.annotate(
        "Peak 55.7% (DI 60%)\nSQL err 15.7%",
        xy=(4 + w / 2, 58.6),
        xytext=(2.35, 63.8),
        fontsize=7.8,
        color="#1d6b61",
        fontweight="bold",
        arrowprops={"arrowstyle": "->", "color": "#2a9d8f", "lw": 1.2},
    )
    ax1.annotate(
        "SQL err 15.7%->7.1%\n+5 reg. recovered",
        xy=(5 + w / 2, 56.6),
        xytext=(4.15, 63.8),
        fontsize=7.6,
        color="#255f7a",
        fontweight="bold",
        arrowprops={"arrowstyle": "->", "color": "#3a86a8", "lw": 1.2},
    )

    # Panel B: Preference optimization dynamics (chosen vs rejected log-prob delta)
    dpo_runs = [
        "DPO-v2\n(6.5% on-pol,\nno NLL)",
        "DPO-v3\n(100% on-pol,\nno NLL)",
        "RPO-v4\n(548 RCA,\n0.25 NLL)",
        "RPO-v5\n(548+replay,\n0.15 NLL)",
    ]
    chosen_d = [-1.90, -0.87, 62.29, 46.30]
    rejected_d = [-78.86, -8.90, -34.57, -16.94]
    x2 = np.arange(len(dpo_runs))
    w2 = 0.34

    c_bars = ax2.bar(x2 - w2 / 2, chosen_d, w2, label="Chosen log-p delta (vs SFT-v2)", color="#2a9d8f", edgecolor="white")
    r_bars = ax2.bar(x2 + w2 / 2, rejected_d, w2, label="Rejected log-p delta (vs SFT-v2)", color="#d66853", edgecolor="white")
    ax2.axhline(0, color="#333", linewidth=0.9)

    for bar in list(c_bars) + list(r_bars):
        h = bar.get_height()
        va = "bottom" if h >= 0 else "top"
        offset = 2.0 if h >= 0 else -2.5
        ax2.text(
            bar.get_x() + bar.get_width() / 2,
            h + offset,
            f"{h:+.1f}",
            ha="center",
            va=va,
            fontsize=8.0,
            fontweight="bold",
        )

    ax2.set_xticks(x2)
    ax2.set_xticklabels(dpo_runs, fontsize=8.0)
    ax2.set_ylim(-92, 78)
    ax2.set_ylabel("Validation Log-Prob Shift from SFT-v2")
    ax2.set_title("B. Curing Off-Policy Collapse & Likelihood Displacement")
    ax2.legend(loc="lower right", frameon=True, facecolor="white", framealpha=0.9, fontsize=8.3)

    fig.tight_layout()
    fig.savefig(ASSETS / "post_training_evolution.png", dpi=300, bbox_inches="tight")
    plt.close(fig)


def make_harness_v3_pareto() -> None:
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(13.6, 5.3), dpi=300, gridspec_kw={"width_ratios": [1.30, 1.0]})

    # Panel A: Pareto frontier on Olist v2 (Harness v3 vs Harness v4 SFT-v2 & RPO-v4)
    base_pts = [
        ("SFT-v2 n=1\n(53.4%)", 0.0, 53.41, "#6c757d", "s"),
        ("Hist 1/1\n(71.6%)", 28.41, 71.59, "#8d99ae", "o"),
        ("Full DeepSeek-v2\n(89.8%)", 100.0, 89.77, "#264653", "*"),
    ]
    pure_x = [45.45, 53.41, 57.95]
    pure_y = [75.00, 78.41, 80.68]
    v3_vp_x = [55.68, 62.50, 67.05]
    v3_vp_y = [85.23, 87.50, 89.77]
    v4_sft_x = [37.50, 51.14, 63.64]
    v4_sft_y = [81.82, 89.77, 89.77]
    v4_rpo_x = [54.55, 63.64, 75.00]
    v4_rpo_y = [88.64, 89.77, 89.77]

    ax1.plot(pure_x, pure_y, "o--", color="#8d99ae", lw=1.7, markersize=6, label="v3 SFT-v2 Pure Voting (3/5..5/5)")
    ax1.plot(v3_vp_x, v3_vp_y, "s-.", color="#457b9d", lw=2.0, markersize=6.5, label="v3 SFT-v2 + VP L1-L3 (3/5..5/5)")
    ax1.plot(v4_rpo_x, v4_rpo_y, "^:", color="#e76f51", lw=1.9, markersize=6.8, label="v4 RPO-v4 + L2/L3 Repair + R3 (3/5..5/5)")
    ax1.plot(v4_sft_x, v4_sft_y, "D-", color="#2a9d8f", lw=2.5, markersize=7.8, label="v4 SFT-v2 + L2/L3 Repair + R3 (n=5 Frontier)")
    ax1.scatter([55.68], [90.91], color="#7b2cbf", marker="*", s=220, zorder=7, label="v4 Hetero 5xSFT+5xRPO (6/10, 0% silent)")

    ax1.annotate("v3 5/5+VP\n89.8% @ 67.0%", (67.05, 89.77), xytext=(69.5, 82.8), fontsize=7.6, color="#35607c",
                 arrowprops={"arrowstyle": "->", "color": "#457b9d", "lw": 1.0})
    ax1.annotate("v4 3/5 R3\n81.8% @ 37.5%", (37.50, 81.82), xytext=(21.0, 82.8), fontsize=7.7, fontweight="bold", color="#1b6b61")
    ax1.annotate("v4 4/5 R3+VP\n89.8% @ 51.1%!\n(-24% expert)", (51.14, 89.77), xytext=(25.0, 91.5), fontsize=7.9, fontweight="bold", color="#1b6b61",
                 arrowprops={"arrowstyle": "->", "color": "#2a9d8f", "lw": 1.2})
    ax1.annotate("Hetero 6/10 R6+VP\n90.9% @ 55.7% (0% silent!)", (55.68, 90.91), xytext=(56.5, 94.8), fontsize=7.9, fontweight="bold", color="#5a189a",
                 arrowprops={"arrowstyle": "->", "color": "#7b2cbf", "lw": 1.3})

    for lbl, bx, by, col, mk in base_pts:
        ms = 12 if mk == "*" else 8
        ax1.scatter([bx], [by], color=col, marker=mk, s=ms**2, zorder=5)
        ox = 3.0 if bx < 50 else -19.0
        oy = 1.8 if bx < 50 else -5.2
        ax1.annotate(lbl, (bx, by), xytext=(bx + ox, by + oy), fontsize=8.0, fontweight="bold", color=col)

    ax1.axhline(89.77, color="#264653", ls=":", lw=1.1, alpha=0.55)
    ax1.set_xlim(-4, 108)
    ax1.set_ylim(48, 100.5)
    ax1.set_xlabel("Expert Escalation Rate (% of 88 Tasks)")
    ax1.set_ylabel("Routed End-to-End Pass Rate (%, Olist v2)")
    ax1.set_title("A. Harness v3 -> v4 & Hetero Ensemble Pareto (Olist v2)")
    ax1.legend(loc="lower right", frameon=True, facecolor="white", framealpha=0.92, fontsize=7.3)

    # Panel B: Harness v3 -> v4 Pass@n Ceiling, Green Accuracy, and Silent Error Waterfall
    stages = [
        "n=1\nSFT-v2",
        "v3 SFT\n5/5+VP",
        "v4 SFT\n4/5 R3",
        "v4 SFT\n5/5 R3",
        "v4 RPO\n5/5 R3",
        "Hetero\n6/10 R6",
    ]
    pass5_or_1 = [53.41, 59.09, 69.32, 69.32, 75.00, 82.95]
    green_acc = [57.41, 100.00, 90.62, 100.00, 100.00, 100.00]
    silent = [26.14, 0.00, 3.41, 0.00, 0.00, 0.00]
    x2 = np.arange(len(stages))
    w2 = 0.27

    b_p = ax2.bar(x2 - w2, pass5_or_1, w2, label="Pool Pass@n Ceiling (%)", color="#1f6f8b", edgecolor="white")
    b_g = ax2.bar(x2, green_acc, w2, label="Green Selective Accuracy (%)", color="#2a9d8f", edgecolor="white")
    b_s = ax2.bar(x2 + w2, silent, w2, label="Silent Error Rate (% of 88)", color="#e76f51", edgecolor="white")

    for bars, col in ((b_p, "#154f63"), (b_g, "#1b6b61"), (b_s, "#b84225")):
        for b in bars:
            h = b.get_height()
            ax2.text(b.get_x() + b.get_width() / 2, h + 1.2, f"{h:.0f}%", ha="center", va="bottom", fontsize=7.0, fontweight="bold", color=col)

    ax2.set_xticks(x2)
    ax2.set_xticklabels(stages, fontsize=7.7)
    ax2.set_ylim(0, 132)
    ax2.set_ylabel("Percentage (%)")
    ax2.set_title("B. Pass@n Ceiling Leap (53% -> 83%) & 0% Silent Control")
    ax2.legend(loc="upper left", frameon=True, facecolor="white", framealpha=0.92, fontsize=7.6)

    fig.tight_layout()
    fig.savefig(ASSETS / "harness_v3_pareto.png", dpi=300, bbox_inches="tight")
    plt.close(fig)


def make_cross_domain_and_multiturn() -> None:
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(13.2, 5.0), dpi=300)

    # Panel A: SaaS RevOps Zero-Shot Cross-Domain Transfer (24 tasks)
    configs = [
        "Base\n(n=1)",
        "SFT-v2\n(n=1)",
        "RPO-v4\n(n=1)",
        "RPO-v5\n(n=1)",
        "SFT-v2\n(n=3)",
        "RPO-v4\n(n=3)",
        "RPO-v5\n(n=3)",
    ]
    e2e_or_p = [16.7, 37.5, 41.7, 33.3, 50.0, 33.3, 50.0]  # Pass@n (auto E2E for n=1, Pass@3 for n=3)
    silent = [45.8, 25.0, 4.2, 33.3, 4.2, 0.0, 4.2]
    x = np.arange(len(configs))
    w = 0.38

    b1 = ax1.bar(x - w / 2, e2e_or_p, w, label="Pass@n (Auto E2E for n=1; Pass@3 for n=3)", color="#2a9d8f", edgecolor="white")
    b2 = ax1.bar(x + w / 2, silent, w, label="Strict Silent Error Rate (% of 24)", color="#e76f51", edgecolor="white")

    for idx, b in enumerate(b1):
        h = b.get_height()
        ax1.text(b.get_x() + b.get_width() / 2 - 0.03, h + 1.0, f"{h:.1f}%", ha="center", va="bottom", fontsize=6.9, fontweight="bold")
    for idx, b in enumerate(b2):
        h = b.get_height()
        ax1.text(b.get_x() + b.get_width() / 2 + 0.03, h + 1.0, f"{h:.1f}%", ha="center", va="bottom", fontsize=6.9, fontweight="bold")

    ax1.set_xticks(x)
    ax1.set_xticklabels(configs, fontsize=8.0)
    ax1.set_ylim(0, 62)
    ax1.set_ylabel("Percentage (%)")
    ax1.set_title("A. Unseen B2B SaaS RevOps Zero-Shot Transfer (24 Tasks)")
    ax1.legend(loc="upper right", frameon=True, facecolor="white", framealpha=0.92, fontsize=8.0)

    # Panel B: Multi-Turn 12-Dialog (46 Turns, 30 DuckDB Numeric Golds)
    mt_labels = [
        "SFT-v2\nbase_a",
        "SFT-v2\nbase_b",
        "Base\nConvEng",
        "RPO-v4\nConvEng",
        "RPO-v5\nConvEng",
        "SFT-v2\nConvEng",
    ]
    turn_e2e = [21.7, 28.3, 39.1, 39.1, 45.7, 52.2]
    num_acc = [20.0, 26.7, 20.0, 23.3, 23.3, 33.3]
    intent_acc = [30.4, 52.2, 84.8, 82.6, 82.6, 84.8]
    x2 = np.arange(len(mt_labels))
    w2 = 0.26

    m1 = ax2.bar(x2 - w2, turn_e2e, w2, label="Strict Turn E2E (incl. 30 DuckDB Gold)", color="#1f6f8b", edgecolor="white")
    m2 = ax2.bar(x2, num_acc, w2, label="Numeric Gold Accuracy (/30)", color="#2a9d8f", edgecolor="white")
    m3 = ax2.bar(x2 + w2, intent_acc, w2, label="Intent Routing Accuracy (/46)", color="#e9c46a", edgecolor="white")

    for b in list(m1) + list(m2) + list(m3):
        h = b.get_height()
        ax2.text(b.get_x() + b.get_width() / 2, h + 1.0, f"{h:.0f}%", ha="center", va="bottom", fontsize=7.2, fontweight="bold")

    ax2.set_xticks(x2)
    ax2.set_xticklabels(mt_labels, fontsize=8.0)
    ax2.set_ylim(0, 108)
    ax2.set_ylabel("Percentage (%)")
    ax2.set_title("B. Multi-Turn Live Benchmark (12 Dialogs / 46 Turns)")
    ax2.legend(loc="upper left", frameon=True, facecolor="white", framealpha=0.92, fontsize=8.0)

    fig.tight_layout()
    fig.savefig(ASSETS / "cross_domain_and_multiturn.png", dpi=300, bbox_inches="tight")
    plt.close(fig)


if __name__ == "__main__":
    make_post_training_evolution()
    make_harness_v3_pareto()
    make_cross_domain_and_multiturn()
    print("Generated 3 empirical charts in", ASSETS)
