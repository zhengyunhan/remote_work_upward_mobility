from pathlib import Path
import pandas as pd
import numpy as np
import matplotlib.pyplot as plt
from matplotlib.gridspec import GridSpec
from figure2_helpers import LOG_SIZE,draw_panel,build_figure2
import matplotlib.dates as mdates
from matplotlib.ticker import FixedLocator
from posting_map_trend import add_letter
from table_io import load
QUARTERS=pd.date_range("2020-01-01",periods=20,freq="QS")
TITLES=["Log wage growth at job entry","Upward seniority move (%)","Cross-metro job change (%)","Destination employer centrality","Destination employer size (log)"]
OUTCOMES=["log_wage_growth","promotion_at_entry","cross_metro_move","curr_pagerank_z",LOG_SIZE]
def save_figure(fig,out,name):
 for ext in ('pdf','png','svg'):fig.savefig(Path(out)/'figures'/f'{name}.{ext}',dpi=300,facecolor='white')
 plt.close(fig)
def quarterly(out, sources, checks, final_labels=False):
    q = pd.read_csv(sources["quarterly_source"], parse_dates=["bin_start"])
    size = pd.read_csv(sources["size_record_log"], parse_dates=["bin_start"])
    use = ["bin_start", "eligible_sharp", "avg", "sd", "n", "outcome", "se", "ci_low", "ci_high"]
    actual_size = q.loc[q.outcome.eq(LOG_SIZE), use].reset_index(drop=True)
    pd.testing.assert_frame_equal(actual_size, size[use].reset_index(drop=True), check_exact=True)
    assert not q.outcome.eq("curr_parent_headcount").any()
    assert q.shape[0] == 200 and not q.duplicated(["outcome", "bin_start", "eligible_sharp"]).any()
    for y in OUTCOMES:
        for t in (0, 1):
            np.testing.assert_array_equal(q.loc[q.outcome.eq(y) & q.eligible_sharp.eq(t), "bin_start"], QUARTERS)
    np.testing.assert_allclose(q.ci_low, q.avg - 1.96 * q.se, atol=1e-13, rtol=1e-14)
    np.testing.assert_allclose(q.ci_high, q.avg + 1.96 * q.se, atol=1e-13, rtol=1e-14)
    canonical, old_axes = build_figure2(q)
    canonical.canvas.draw()

    def panel(ax, source_i, letter=""):
        draw_panel(ax, q, OUTCOMES[source_i], TITLES[source_i], source_i, log_size=True)
        assert_same_artists(ax, old_axes[source_i])
        for text in list(ax.texts):
            text.remove()
        if letter:
            add_letter(ax, letter)
        if ax.get_legend():
            ax.get_legend().remove()
        title = ("Log destination employer size"
                 if final_labels and source_i == 4 else TITLES[source_i])
        ax.set_title(title, fontsize=12, pad=10)
        ax.tick_params(axis="both", labelsize=9.5)
        ax.xaxis.set_major_locator(FixedLocator(mdates.date2num(QUARTERS[::4])))
        ax.set_xlim(old_axes[source_i].get_xlim())
        ax.set_ylim(old_axes[source_i].get_ylim())
        assert ax.get_ylabel() == ""

    fig, axs = plt.subplots(2, 2, figsize=(10.8, 6.9))
    fig.subplots_adjust(left=.105, right=.972, top=.92, bottom=.20, wspace=.30, hspace=.43)
    for ax, i, label in zip(axs.flat, [0, 1, 3, 4], "ABCD"):
        panel(ax, i, label)
    fig.supxlabel("Calendar quarter of job entry", fontsize=11.5, y=.107)
    handles, labels = axs[0, 0].get_legend_handles_labels()
    fig.legend(handles, labels, loc="lower center", bbox_to_anchor=(.5, .025), ncol=2,
               frameon=False, fontsize=10)
    band_sizes = []
    if final_labels:
        # Describe the existing bands at the handoff PDF's native and placed widths.
        fig.canvas.draw()
        renderer = fig.canvas.get_renderer()
        for ax, source_i, letter in zip(axs.flat, [0, 1, 3, 4], "ABCD"):
            title_box = ax.title.get_window_extent(renderer)
            assert title_box.x0 >= ax.bbox.x0 and title_box.x1 <= ax.bbox.x1
            outcome = OUTCOMES[source_i]
            scale = 100 if outcome == "promotion_at_entry" else 1
            for treatment in (0, 1):
                z = q.loc[q.outcome.eq(outcome) & q.eligible_sharp.eq(treatment)]
                thickness = (z.ci_high - z.ci_low).to_numpy() * scale * ax.bbox.height * 72 / fig.dpi
                thickness /= np.diff(ax.get_ylim()).item()
                assert np.all(thickness > 0)
                band_sizes.append(dict(panel=letter, group=treatment, quarters=len(z),
                                       min_native_pt=float(thickness.min()), max_native_pt=float(thickness.max()),
                                       max_at_179mm_pt=float(thickness.max() * (179 / 25.4) / fig.get_figwidth())))
        # Bound the only permitted changed pixels in the Figure 2 PNG.
        title_box = axs[1, 1].title.get_window_extent(renderer)
        factor = 300 / fig.dpi
        limits_px = [int(np.floor(title_box.x0 * factor)) - 3,
                     int(np.floor((fig.bbox.height - title_box.y1) * factor)) - 3,
                     int(np.ceil(title_box.x1 * factor)) + 3,
                     int(np.ceil((fig.bbox.height - title_box.y0) * factor)) + 3]
    save_figure(fig, out, "figure_main_descriptive")
    if not final_labels:
        fig, ax = plt.subplots(figsize=(6.6, 3.78))
        fig.subplots_adjust(left=.12, right=.97, top=.86, bottom=.26)
        panel(ax, 2)
        ax.set_xlabel("Calendar quarter of job entry", fontsize=10)
        fig.legend(*ax.get_legend_handles_labels(), loc="lower center", bbox_to_anchor=(.5, .018),
                   ncol=2, frameon=False, fontsize=9)
        save_figure(fig, out, "si_quarterly_cross_metro")
    plt.close(canonical)
    checks["Figure2"] = {"old_to_new": {"A": "A", "B": "B", "C": "SI", "D": "C", "E": "D"},
                         "exact_curves_and_CI_paths": 10, "quarters_per_group": 20,
                         "record_log_quarters_equal": 40,
                         "sum_outcome_observations": {y: {str(t): int(q.loc[
                             q.outcome.eq(y) & q.eligible_sharp.eq(t), "n"].sum()) for t in (0, 1)}
                             for y in OUTCOMES}}
    if final_labels:
        checks["Figure2"].update(final_title="Log destination employer size",
                                  title_pixel_bounds=limits_px, panel_band_thickness=band_sizes)

def assert_same_artists(new, ref):
    assert len(new.lines) == len(ref.lines) == 2
    assert len(new.collections) == len(ref.collections) == 2
    for got, want in zip(new.lines, ref.lines):
        for axis in ("x", "y"):
            np.testing.assert_array_equal(getattr(got, f"get_{axis}data")(), getattr(want, f"get_{axis}data")())
        assert (got.get_color(), got.get_linestyle(), got.get_marker(), got.get_linewidth(),
                got.get_label()) == (want.get_color(), want.get_linestyle(), want.get_marker(),
                                    want.get_linewidth(), want.get_label())
    for got, want in zip(new.collections, ref.collections):
        np.testing.assert_array_equal(got.get_facecolor(), want.get_facecolor())
        assert len(got.get_paths()) == len(want.get_paths()) == 1
        np.testing.assert_array_equal(got.get_paths()[0].vertices, want.get_paths()[0].vertices)
