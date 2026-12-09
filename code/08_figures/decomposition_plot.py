from pathlib import Path
import numpy as np
import matplotlib.pyplot as plt
from matplotlib.ticker import FuncFormatter,PercentFormatter
from access_plot import read_access_csv,plot_figure5a
from table_io import one,require
CHANNELS = {
    "occ_wage_rank_change": ("Change in occupational wage rank","Destination K50 wage rank minus previous K50 wage rank using the same destination entry-year rank map.", "occupation_year_wage_rank.csv and code/5_3_modeling_mechanism.R"),
    "promotion_at_entry": ("Upward seniority move","Indicator that destination seniority exceeds previous-job seniority.", "Step 2 main table and code/2_1_merge_datasets.py"),
    "avail_remote_share": ("Remote/hybrid job-posting share","Classified COSMOS ads that are remote or hybrid divided by all work-arrangement-classified ads in destination country, metro, company NAICS-2, and entry year.", "Step 1A postings_monthly.parquet, Step 10 availability output and code/auxiliary_data_generation/5_1_calculate_available_jobs.R"),
    "curr_parent_headcount_log": ("Employer size","Log(1 + destination employer ultimate-parent headcount).", "Step 2 main table and code/5_3_modeling_mechanism.R"),
    "curr_pagerank_z": ("Employer centrality","Destination ultimate-parent PageRank standardized against the global Step 2 reference distribution.", "Step 2 main table and code/2_1_merge_datasets.py"),
    "cross_metro_move": ("Cross-metro job change","Indicator for different previous and destination job metro labels.", "Step 2 main table and code/2_1_merge_datasets.py"),
}
BINS = tuple(map(str,range(1,11)))

def f(row,key):
    return float(row[key])

def close(actual,expected,description):
    require(np.allclose(actual,expected,rtol=2e-13,atol=1e-15),description)

def figure(out,b,channels):
    a=read_access_csv(out/"tables/figure5a_access.csv")
    fig=plt.figure(figsize=(11.6,8.5))
    axa=fig.add_axes([.113,.565,.353,.361])
    ak,ae=plot_figure5a(axa,a)
    axa.yaxis.set_major_formatter(FuncFormatter(lambda v,_:f"{100*v:.1f}"))
    axa.set_ylabel("Share entering\nremote-eligible jobs (%)",fontsize=13)
    axa.set_xlabel("Previous wage decile",fontsize=13)
    axa.tick_params(labelsize=11)
    require(np.array_equal([p.get_height() for p in ak],a.access.to_numpy()),"Panel A bars")
    close([s[:,1] for s in ae.lines[2][0].get_segments()],
          np.column_stack((a.ci_low_wilson95,a.ci_high_wilson95)),"Panel A Wilson CI artist")

    axb=fig.add_axes([.568,.565,.404,.361])
    x=np.arange(10)
    for group,color,shift in (("0","#b2abd2",-.17),("1","#5e3c99",.17)):
        points=[one(b,wage_decile=d,eligible_sharp=group) for d in BINS]
        y=np.array([f(r,"mean_w") for r in points])
        lo=[f(r,"ci_low") for r in points]
        hi=[f(r,"ci_high") for r in points]
        bars=axb.bar(x+shift,y,width=.34,color=color,edgecolor="black",linewidth=.6,label=points[0]["group"])
        errors=axb.errorbar(x+shift,y,yerr=np.vstack((y-lo,hi-y)),fmt="none",ecolor="black",elinewidth=.8,capsize=2)
        require(np.array_equal([p.get_height() for p in bars],y),"Panel B means")
        close([p[:,1] for p in errors.lines[2][0].get_segments()],np.column_stack((lo,hi)),"Panel B CI artist")
    axb.set_xticks(x,[f"D{i}" for i in BINS])
    axb.set_xlabel("Previous wage decile",fontsize=13)
    axb.set_ylabel("Average log wage growth",fontsize=13)
    axb.legend(loc="lower center",bbox_to_anchor=(.5,-.28),ncol=2,frameon=False,fontsize=10.7,columnspacing=1.15)

    axc=fig.add_axes([.40,.100,.49,.326])
    by=np.arange(len(channels))
    values=[f(r,"share_of_baseline") for r in channels]
    bars=axc.barh(by,values,color=["#1f4e79" if v>0 else "#b0b0b0" for v in values],height=.6)
    axc.set_yticks(by,[CHANNELS[r["channel"]][0] for r in channels])
    axc.set_ylim(5.6,-.6)
    axc.set_xlim(-.30,.535)
    axc.set_xticks(np.arange(-.2,.51,.1))
    axc.xaxis.set_major_formatter(PercentFormatter(1,decimals=0))
    axc.set_xlabel("Contribution to wage-growth association (%)",fontsize=12.4)
    axc.axvline(0,color="black",lw=.8)
    for i,value in enumerate(values):
        axc.text(value+(.013 if value>=0 else -.013),i,f"{value*100:+.2f}%".replace("-","−"),
                 ha="left" if value>=0 else "right",va="center",fontsize=10.7)
    require([p.get_width() for p in bars]==values,"Panel C signed contributions")
    require([t.get_text() for t in axc.texts]==[f"{v:+.2f}%".replace("-","−") for v in [100*x for x in values]],"Panel C labels")
    for ax in (axb,axc):
        ax.tick_params(labelsize=11)
        for side in ("top","right"):
            ax.spines[side].set_visible(False)
    for label,x,y in (("A",.038,.936),("B",.501,.936),("C",.158,.436)):
        fig.text(x,y,label,fontsize=17,fontweight="bold",va="top")
    fig.canvas.draw()
    renderer=fig.canvas.get_renderer()
    for ax in fig.axes:
        extent=ax.get_tightbbox(renderer)
        require(fig.bbox.contains(extent.x0,extent.y0) and fig.bbox.contains(extent.x1,extent.y1),"Axes clipped")
    for ext in ("pdf","svg","png"):
        fig.savefig(out/"figures"/("Figure5."+ext),dpi=300,facecolor="white")
    plt.close(fig)
