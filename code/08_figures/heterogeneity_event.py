import numpy as np
import matplotlib.pyplot as plt
import coefficient_plots as review
from table_io import require,one
OUTCOMES=review.OUTCOMES
DDD_OUTCOMES=("log_wage_growth","promotion_at_entry")
YEARS=list(range(2015,2025))
NAMES=dict(zip(OUTCOMES,["Wage growth","Upward seniority","Employer centrality","Employer size","Cross-metro job change"]))
UNITS=dict(zip(OUTCOMES,["Log points","Probability units","PageRank z units","Log(1 + headcount)","Probability units"]))
def step4_panel(ax, rows, outcome, family):
    selected=review.select(rows,family,outcome)
    if family=="quarter":
        vals=sorted(selected,key=lambda r:r["quarter"])
        review.quarter_panel(ax,rows,outcome,highlight=False)
        coef=np.array([r["coef_eligible"] for r in vals])
        require(np.array_equal(ax.lines[1].get_ydata(),coef) and np.array_equal(ax.lines[1].get_xdata(),np.arange(20)),"Quarter plotted values")
        band=ax.collections[0].get_paths()[0].vertices
        for i,r in enumerate(vals):
            require({r["ci_low_95"],r["ci_high_95"]}==set(band[band[:,0]==i,1]),"Quarter CI artist")
        require(ax.get_ylim()==review.bounds(vals,.12) and ax.get_xlim()==(-.4,19.4),"Quarter axis limits")
    else:
        vals=sorted(selected,key=lambda r:r["spec"])
        review.region_panel(ax,rows,outcome)
        require([bar.get_height() for bar in ax.patches]==[r["coef_eligible"] for r in vals],"Quartile plotted values")
        for seg,r in zip(ax.collections[0].get_segments(),vals,strict=True):
            require(np.allclose(seg[:,1],[r["ci_low_95"],r["ci_high_95"]],rtol=1e-14,atol=1e-16),"Quartile plotted CI")
        require(ax.get_ylim()==review.bounds(vals,.17),"Region axis limits")
    ax.set_title("",loc="left")
    ax.set_ylabel(UNITS[outcome],fontsize=11)
    ax.set_xlabel("")
    ax.tick_params(labelsize=10.5)

def paper_figures(out,plotting,event,figure4_only=False):
    from matplotlib.patches import Rectangle
    from matplotlib.ticker import FuncFormatter, Formatter
    # At the existing 6.5-inch placed width, 17 native points print as 8.125 pt.
    fig,axs=plt.subplots(2,4,figsize=(13.6,9.0))
    fig.subplots_adjust(left=.09,right=.986,bottom=.145,top=.86,wspace=.42,hspace=.9)
    main_units=("Log points","Percentage points","Standardized score","Log points")
    for j,y in enumerate(OUTCOMES[:4]):
        for i,family in enumerate(("quarter","region")):
            a=axs[i,j]
            step4_panel(a,plotting,y,family)
            a.set_ylabel(main_units[j],fontsize=18)
            a.tick_params(axis="both",labelsize=17)
            if i==0:
                # Retain all five year ticks; rotation prevents enlarged labels touching.
                plt.setp(a.get_xticklabels(),rotation=70,ha="right",rotation_mode="anchor")
            if j==1:
                # Display only: artists and limits retain the original 0--1 units.
                a.yaxis.set_major_formatter(FuncFormatter(lambda value,_: Formatter.fix_minus(f"{100*value:.10g}")))
        top=axs[0,j].get_position()
        lower=axs[1,j].get_position()
        fig.add_artist(Rectangle((top.x0,top.y1),top.width,.085,transform=fig.transFigure,facecolor="#e7e7e7",edgecolor="none"))
        fig.text(top.x0+.004,top.y1+.0425,chr(65+j),fontweight="bold",fontsize=19,va="center")
        header=NAMES[y].replace("Upward seniority","Upward\nseniority").replace("Employer centrality","Employer\ncentrality")
        fig.text((top.x0+top.x1)/2+.008,top.y1+.0425,header,fontsize=17.5,fontweight="bold",ha="center",va="center")
        fig.add_artist(Rectangle((lower.x0,lower.y1),lower.width,.085,transform=fig.transFigure,facecolor="#e7e7e7",edgecolor="none"))
        fig.text(lower.x0+.004,lower.y1+.0425,chr(69+j),fontweight="bold",fontsize=19,va="center")
        fig.text((lower.x0+lower.x1)/2+.008,lower.y1+.0425,header,fontsize=17.5,fontweight="bold",ha="center",va="center")
    middle=(axs[0,0].get_position().x0+axs[0,3].get_position().x1)/2
    fig.text(middle,axs[0,0].get_position().y0-.12,"Job-entry quarter",ha="center",fontsize=18)
    fig.text(middle,.048,"High-tech employment share of previous-job area (lowest to highest)",ha="center",fontsize=18)
    review.save(fig,out/"figures","Figure4")
    if figure4_only:
        return

    fig,axs=plt.subplots(1,2,figsize=(10.9,4.0))
    fig.subplots_adjust(left=.105,right=.978,bottom=.194,top=.896,wspace=.31)
    for ax,family,title,xlabel in zip(axs,("quarter","region"),("A  Entry-quarter estimates","B  Median-rent quartiles"),
                                       ("Job-entry quarter","Median rent of previous-job area (lowest to highest)"),strict=True):
        step4_panel(ax,plotting,"cross_metro_move",family)
        ax.set_title(title,loc="left",fontweight="bold",fontsize=12.5)
        ax.set_xlabel(xlabel,fontsize=11)
    review.save(fig,out/"figures","SI_cross_metro_adjusted")

    fig,axs=plt.subplots(1,2,figsize=(10.9,4.0))
    fig.subplots_adjust(left=.115,right=.972,bottom=.19,top=.885,wspace=.35)
    color="#315B7D"
    for i,(ax,y) in enumerate(zip(axs,DDD_OUTCOMES,strict=True)):
        points=[one(event,outcome=y,term_family="triple",entry_year=str(year)) for year in YEARS]
        b=[float(r["coefficient"]) for r in points]
        ax.axhline(0,color="#888888",lw=.65)
        ax.axvline(2019.5,color="#999999",ls="--",lw=.65)
        line,=ax.plot(YEARS,b,"o-",color=color,ms=3.7,lw=.85)
        intervals=[(int(r["entry_year"]),float(r["ci_low_95"]),float(r["ci_high_95"])) for r in points if r["entry_year"]!="2019"]
        ci=ax.vlines([r[0] for r in intervals],[r[1] for r in intervals],[r[2] for r in intervals],color=color,lw=.9)
        require(np.array_equal(line.get_xdata(),YEARS) and np.array_equal(line.get_ydata(),b),"Event Study plotted values")
        require([tuple((int(s[0,0]),s[0,1],s[1,1])) for s in ci.get_segments()]==intervals,"Event Study plotted intervals")
        ax.plot(2019,0,"o",color=color,markerfacecolor="white",ms=4.0)
        review.axis_style(ax)
        ax.set_xticks(YEARS)
        ax.set_xlim(2014.65,2024.35)
        ax.set_title(("A  Mean log wage growth","B  Upward-seniority rate")[i],loc="left",fontsize=12.5,fontweight="bold")
        ax.set_ylabel("Triple interaction ("+("log points","probability units")[i]+")",fontsize=10.5)
        ax.tick_params(labelsize=10)
        ax.set_xlabel("Destination entry year (2019 reference)",fontsize=11)
    review.save(fig,out/"figures","SI_event_study")
