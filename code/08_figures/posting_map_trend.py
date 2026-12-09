from pathlib import Path
from tempfile import TemporaryDirectory
import subprocess
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import matplotlib.dates as mdates
from matplotlib.colors import BoundaryNorm,LinearSegmentedColormap
from matplotlib.patches import Rectangle
from matplotlib.ticker import PercentFormatter,FixedLocator
from matplotlib.transforms import Bbox
import pandas as pd
import numpy as np
from table_io import load
GRAY='#e5e5e5'
GRAY='#d9d9d9'
PALETTE=['#f7f4f9','#e0ecf4','#bfd3e6','#7bccc4','#2b8cbe']
COLORS = ["#4E79A7", "#F28E2B", "#E15759", "#76B7B2", "#59A14F", "#EDC948",
          "#B07AA1", "#FF9DA7", "#9C755F", "#BAB0AC"]
def add_letter(ax, label):
    ax.text(-.075, 1.04, label, transform=ax.transAxes, fontsize=13, fontweight="bold",
            va="baseline", ha="left", clip_on=False)

def attach_geometry(g, table, key, cols):
    """Preserve exact geometry keys and AK/HI classifications in the display sidecars."""
    assert table[key].is_unique
    assert set(g[key]) == set(table[key])
    return g.merge(table[[key, *cols]], on=key, validate="one_to_one", sort=False)

def inset_maps(ax, g, paint, insets):
    paint(ax, g.loc[g.conus])
    for box, flag in insets:
        paint(ax.inset_axes(box), g.loc[g[flag]])

def save_figure(fig, out, name):
    path = out / "figures" / name
    for ext in ("pdf", "svg", "png"):
        dest = path.with_suffix("." + ext)
        assert not dest.exists(), dest
        if ext == "pdf" and name in {"figure_map", "si_transition_networks",
                                     "si_r27_retention_difference", "si_matched_entry_geography"}:
            # Re-encode the finished vector page with Cairo's compact path encoding.
            # Full geometry and editable artists remain available in the SVG.
            with TemporaryDirectory(dir=out) as tmp:
                full = Path(tmp) / "uncompressed_cartography.pdf"
                fig.savefig(full, dpi=300, facecolor="white")
                subprocess.run(["pdftocairo", "-pdf", str(full), str(dest)], check=True)
        else:
            fig.savefig(dest, dpi=300, facecolor="white")
    plt.close(fig)

def align_figure1_panels(fig, map_ax, trend_ax, colorbar_ax, legend):
    """Align the full content bounds without changing either data extent."""
    fig.canvas.draw()
    renderer = fig.canvas.get_renderer()
    map_contents = Bbox.union([map_ax.get_tightbbox(renderer), colorbar_ax.get_tightbbox(renderer)])
    trend = trend_ax.get_window_extent(renderer)
    # The panel letter is at 1.04 axes heights and the legend at -0.092.
    top_padding = trend_ax.get_tightbbox(renderer).ymax - trend.ymax - .04 * trend.height
    bottom_padding = legend.get_window_extent(renderer).height
    height = (map_contents.height - top_padding - bottom_padding) / 1.132
    bottom = map_contents.ymin + bottom_padding + .092 * height
    x, _, width, _ = trend_ax.get_position().bounds
    trend_ax.set_position([x, bottom / fig.bbox.height, width, height / fig.bbox.height])
    fig.canvas.draw()
    renderer = fig.canvas.get_renderer()
    trend_contents = trend_ax.get_tightbbox(renderer)
    assert map_contents.xmax < trend_contents.xmin, "The panel content boxes overlap"
    for box in (map_contents, trend_contents):
        assert 0 < box.xmin < box.xmax < fig.bbox.width
        assert 0 < box.ymin < box.ymax < fig.bbox.height
    differences = np.array([trend_contents.ymin - map_contents.ymin,
                            trend_contents.ymax - map_contents.ymax]) * 72 / fig.dpi
    assert max(abs(differences)) < 1.5, differences
    return {"top_offset_pt": float(differences[1]), "bottom_offset_pt": float(differences[0]),
            "map_axes_width_in": map_ax.bbox.width / fig.dpi,
            "trend_axes_width_in": trend_ax.bbox.width / fig.dpi}

def figure1_ab(out, g, sources, checks, final_labels=False, wide_map=False):
    assert final_labels or not wide_map
    a = pd.read_csv(sources["posting_map_display"])
    geo = attach_geometry(g, a, "display_key", ["new_colored", "geographic_location_ambiguous", "plot_remote_share"])
    assert geo.new_colored.sum() == 136 and geo.geographic_location_ambiguous.sum() == 13
    assert not geo.loc[geo.geographic_location_ambiguous, "new_colored"].any()
    assert (geo.plot_remote_share.notna() == geo.new_colored).all()
    win = geo.loc[geo.display_key.eq("winston-salem metropolitan area"), "plot_remote_share"].item()
    cuts = load(sources["posting_color_scale"])["quintile_breaks"]
    assert win == load(sources["posting_color_scale"])["Winston_Salem_share"] and win > cuts[-1]
    cmap = LinearSegmentedColormap.from_list("accepted_posting_share", PALETTE)
    cmap.set_over(PALETTE[-1])
    norm = BoundaryNorm(cuts, cmap.N)

    prior_height = 4.15
    legend_strip = .45 if final_labels else 0
    if wide_map:
        fig, (ax, trend_ax) = plt.subplots(1, 2, figsize=(12.4, 5.2),
                                          gridspec_kw={"width_ratios": [6, 4]})
        fig.subplots_adjust(left=.055, right=.976, bottom=.06, top=.86, wspace=.17)
    else:
        height = prior_height + legend_strip
        fig, (ax, trend_ax) = plt.subplots(1, 2, figsize=(12.4, height),
                                          gridspec_kw={"width_ratios": [1.04, 1]})
        # Add room underneath while leaving both plots at their previous physical size.
        fig.subplots_adjust(left=.055, right=.976, bottom=(.14 * prior_height + legend_strip) / height,
                            top=(.88 * prior_height + legend_strip) / height, wspace=.25)

    def paint(ax, frame):
        frame.plot(ax=ax, facecolor=GRAY, edgecolor="none")
        # All fills with reliable statistics are drawn last. Approved overlap is zero.
        valid = frame.loc[frame.new_colored]
        if len(valid):
            valid.plot(ax=ax, column="plot_remote_share", cmap=cmap, norm=norm, edgecolor="none")
        ax.set_axis_off()

    inset_maps(ax, geo, paint, [([.03, .04, .20, .22], "ak"), ([.18, .04, .20, .22], "hi")])
    cbax = ax.inset_axes([.135, 1.015, .53, .052])
    cb = fig.colorbar(matplotlib.cm.ScalarMappable(norm=norm, cmap=cmap), cax=cbax,
                      orientation="horizontal", ticks=cuts, extend="max", extendfrac=.02)
    cb.ax.xaxis.set_major_formatter(PercentFormatter(1, decimals=1))
    cb.ax.tick_params(labelsize=9, length=2)
    cb.ax.set_title("Share of remote-eligible job postings", fontsize=9, pad=3)
    ax.add_patch(Rectangle((.702, 1.015), .038, .052, transform=ax.transAxes, facecolor=GRAY,
                           edgecolor="white", lw=.4, clip_on=False))
    ax.text(.746, 1.041, "No data / ambiguous", transform=ax.transAxes, va="center", fontsize=9, clip_on=False)
    ax.text(-.055, 1.08, "A", transform=ax.transAxes, fontsize=13, fontweight="bold")

    trend = pd.read_csv(sources["posting_trend"], parse_dates=["time_period"])
    months = pd.date_range("2020-01-01", periods=60, freq="MS")
    trend = trend.loc[trend.meets_plot_min_cells.astype(str).str.lower().isin(["true", "1"])]
    categories = [c for c in trend.job_category.unique() if c != "Overall Average"]
    assert len(categories) == 7 and len(trend) == 480
    for i, cat in enumerate([*categories, "Overall Average"]):
        x = trend.loc[trend.job_category.eq(cat)].sort_values("time_period")
        np.testing.assert_array_equal(x.time_period, months)
        np.testing.assert_allclose(x.avg_remote_share, x.remote_posts / x.total_posts, rtol=0, atol=2e-16)
        style = {"color": ".4", "lw": 2, "ls": "--"} if cat == "Overall Average" else {
            "color": COLORS[i], "lw": 1.2, "alpha": .6}
        line, = trend_ax.plot(x.time_period, x.avg_remote_share, label=cat, **style)
        np.testing.assert_array_equal(line.get_ydata(), x.avg_remote_share.to_numpy())
        np.testing.assert_array_equal(line.get_xdata(), x.time_period.to_numpy())
    overall = trend.loc[trend.job_category.eq("Overall Average")].set_index("time_period")
    dip = overall.loc[pd.Timestamp("2020-12-01")]
    assert (int(dip.remote_posts), int(dip.total_posts)) == (21495, 2759545)
    trend_ax.yaxis.set_major_formatter(PercentFormatter(1, decimals=0))
    trend_ax.xaxis.set_major_locator(mdates.YearLocator())
    trend_ax.xaxis.set_major_formatter(mdates.DateFormatter("%Y"))
    trend_ax.set_ylabel("Share of remote-eligible\njob postings (%)", fontsize=10)
    trend_ax.tick_params(labelsize=9)
    legend_style = dict(title="Job category", fontsize=9, title_fontsize=9,
                        frameon=True, fancybox=False, columnspacing=1.0)
    if final_labels:
        limits = (trend_ax.get_xlim(), trend_ax.get_ylim())
        ticks = mdates.date2num(months[::12])
        trend_ax.xaxis.set_major_locator(FixedLocator(ticks))
        legend = trend_ax.legend(loc="upper center", bbox_to_anchor=(.5, -.092),
                                 ncol=3 if wide_map else 4, borderaxespad=0, **legend_style)
    else:
        trend_ax.legend(loc="upper left", bbox_to_anchor=(.29, 1), ncol=2, **legend_style)
    trend_ax.grid(alpha=.3, ls="--")
    for side in ("top", "right"):
        trend_ax.spines[side].set_visible(False)
    add_letter(trend_ax, "B")
    checks["Figure1A"] = {"colored": 136, "ambiguous_gray": 13, "original_color_breaks": cuts,
                          "Winston_Salem_existing_share": win}
    checks["Figure1B"] = {"series": 8, "months_per_series": 60, "points_exact_to_source": 480,
                          "December_2020_existing_counts": [21495, 2759545]}
    if final_labels:
        if wide_map:
            checks["layout"] = {"panel_slot_width_ratio": [6, 4],
                                **align_figure1_panels(fig, ax, trend_ax, cbax, legend)}
        fig.canvas.draw()
        renderer = fig.canvas.get_renderer()
        bounds = legend.get_window_extent(renderer)
        axes_bounds = trend_ax.get_window_extent(renderer)
        tick_ymin = min(label.get_window_extent(renderer).ymin for label in trend_ax.get_xticklabels())
        assert 0 < bounds.ymin < bounds.ymax < tick_ymin < axes_bounds.ymin
        assert axes_bounds.xmin <= bounds.xmin < bounds.xmax <= axes_bounds.xmax
        assert (trend_ax.get_xlim(), trend_ax.get_ylim()) == limits
        assert [label.get_text() for label in trend_ax.get_xticklabels()] == [str(y) for y in range(2020, 2025)]
        checks["Figure1B"].update(xlim_mpl_days=list(limits[0]), ylim=list(limits[1]),
                                  legend_below_axes_and_ticks=True, visible_year_ticks=list(range(2020, 2025)))
    save_figure(fig, out, "figure_map")
