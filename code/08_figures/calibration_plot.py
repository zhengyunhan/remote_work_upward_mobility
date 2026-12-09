import numpy as np
import matplotlib.pyplot as plt
from matplotlib.colors import LinearSegmentedColormap
from matplotlib.ticker import FuncFormatter
from pathlib import Path
from table_io import read,one
import coefficient_plots as review
SENIORITY=['1 Entry','2 Junior','3 Associate','4 Manager','5 Director','6 Executive','7 SrExecutive']
SIZE = ["1-10", "11-50", "51-200", "201-500", "501-1,000", "1,001-5,000", "5,001-10,000", "10,001+"]
def draw(score_path,out):
    records=read(score_path)
    assert len(records)==56
    assert len({(r['job_seniority'],r['size_bucket']) for r in records})==56
    grid=[[np.exp(float(one(records,job_seniority=sen,size_bucket=size)['posted_score'])) for size in SIZE] for sen in SENIORITY]
    assert np.isfinite(grid).all()
    cmap = LinearSegmentedColormap.from_list("viridis_trim", plt.get_cmap("viridis")(np.linspace(.2, 1, 256)))
    fig, ax = plt.subplots(figsize=(10.5, 4.8))
    # Draw each heatmap cell as a vector quadrilateral in PDF and SVG.
    im = ax.pcolormesh(np.arange(9) - .5, np.arange(8) - .5, grid, cmap=cmap,
                       shading="flat", edgecolors="face", linewidth=.12)
    ax.set_ylim(6.5, -.5)
    ax.set_xticks(range(8), SIZE, rotation=30, ha="right", fontsize=9)
    labels = [s.replace("SrExecutive", "Senior executive") for s in SENIORITY]
    ax.set_yticks(range(7), labels, fontsize=9)
    ax.set_xlabel("Entity employer size (headcount bucket)", fontsize=11)
    ax.set_ylabel("Seniority", fontsize=11)
    ax.tick_params(length=0)
    cbar = fig.colorbar(im, ax=ax, fraction=.035, pad=.02)
    cbar.set_label("Calibrated wage (USD)")
    cbar.solids.set_rasterized(False)
    cbar.solids.set_edgecolor("face")
    cbar.ax.yaxis.set_major_formatter(FuncFormatter(lambda v, _: f"${v/1000:.0f}k"))
    for i, row in enumerate(grid):
        for j, value in enumerate(row):
            ax.text(j, i, f"{value:,.0f}", ha="center", va="center", fontsize=8,
                    color="white" if im.norm(value) < .4 else "black")
    fig.tight_layout()
    review.save(fig, out / "figures", "FigureS2_9D")
