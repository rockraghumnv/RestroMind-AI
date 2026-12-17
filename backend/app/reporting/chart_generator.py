"""Headless Matplotlib chart generator plotting verified PostgreSQL series only."""

from __future__ import annotations

from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.ticker as mtick

from .report_models import ReportChartSpec

_PALETTE = ("#1B365D", "#0D9488", "#D97706", "#6366F1", "#DC2626")


def _format_inr_tick(val: float, _pos: int) -> str:
    abs_v = abs(val)
    if abs_v >= 10_000_000:
        return f"INR {val / 10_000_000:.1f}Cr"
    if abs_v >= 100_000:
        return f"INR {val / 100_000:.1f}L"
    if abs_v >= 1_000:
        return f"INR {val / 1_000:.0f}k"
    return f"{val:,.0f}"


def generate_chart_image(spec: ReportChartSpec, output_path: Path) -> Path | None:
    """Render one ReportChartSpec to a PNG file; returns None if dataset is empty."""
    if not spec.labels or not spec.series:
        return None

    output_path.parent.mkdir(parents=True, exist_ok=True)
    fig, ax = plt.subplots(figsize=(7.6, 3.6), dpi=160)
    try:
        series_items = list(spec.series.items())
        n_labels = len(spec.labels)
        x_positions = list(range(n_labels))

        if spec.chart_type == "line":
            for idx, (series_name, values) in enumerate(series_items):
                color = _PALETTE[idx % len(_PALETTE)]
                ax.plot(
                    x_positions,
                    values[:n_labels],
                    marker="o",
                    linewidth=2.0,
                    label=series_name,
                    color=color,
                )
        elif spec.chart_type == "grouped_bar" or len(series_items) > 1:
            n_series = len(series_items)
            total_width = 0.78
            bar_width = total_width / max(1, n_series)
            offset_start = -total_width / 2 + bar_width / 2
            for idx, (series_name, values) in enumerate(series_items):
                color = _PALETTE[idx % len(_PALETTE)]
                xs = [x + offset_start + idx * bar_width for x in x_positions]
                ax.bar(xs, values[:n_labels], width=bar_width * 0.92, label=series_name, color=color)
        else:
            series_name, values = series_items[0]
            bars = ax.bar(
                x_positions,
                values[:n_labels],
                width=0.6,
                color=_PALETTE[0],
                label=series_name,
            )
            if n_labels <= 10:
                for bar in bars:
                    h = bar.get_height()
                    ax.annotate(
                        _format_inr_tick(h, 0).replace("INR ", ""),
                        xy=(bar.get_x() + bar.get_width() / 2, h),
                        xytext=(0, 3),
                        textcoords="offset points",
                        ha="center",
                        va="bottom",
                        fontsize=7.2,
                        color="#334155",
                    )

        ax.set_title(spec.title, fontsize=10.5, fontweight="bold", color="#1B365D", pad=10)
        ax.set_ylabel(spec.y_axis_label, fontsize=8.5, color="#334155")
        ax.set_xticks(x_positions)
        ax.set_xticklabels(
            [lbl[:22] for lbl in spec.labels],
            rotation=28 if n_labels > 5 else 0,
            ha="right" if n_labels > 5 else "center",
            fontsize=8,
            color="#334155",
        )
        if "inr" in spec.y_axis_label.lower() or "amount" in spec.y_axis_label.lower() or "sales" in spec.y_axis_label.lower():
            ax.yaxis.set_major_formatter(mtick.FuncFormatter(_format_inr_tick))
        ax.tick_params(axis="y", labelsize=8, colors="#334155")
        ax.grid(axis="y", linestyle="--", linewidth=0.5, alpha=0.45)
        ax.spines["top"].set_visible(False)
        ax.spines["right"].set_visible(False)
        if len(series_items) > 1 or spec.chart_type == "line":
            ax.legend(frameon=False, fontsize=8, loc="best")

        fig.tight_layout()
        fig.savefig(output_path, bbox_inches="tight")
        return output_path
    finally:
        plt.close(fig)
