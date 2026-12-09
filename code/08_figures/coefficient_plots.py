"""Coefficient plots for overall, subgroup, quarterly and industry estimates."""
import argparse
import csv
import hashlib
import io
import json
import math
from pathlib import Path
from datetime import datetime, timezone

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib import font_manager
from matplotlib.ticker import MaxNLocator, FuncFormatter
from matplotlib.textpath import TextPath
from matplotlib.patches import PathPatch
from matplotlib.transforms import Affine2D
import numpy as np
from PIL import Image
import pymupdf

OUTCOMES = ["log_wage_growth", "promotion_at_entry", "curr_pagerank_z",
            "curr_parent_headcount", "cross_metro_move"]
TITLES = ["Log Wage\nGrowth", "Upward Seniority\nMove", "Employer Centrality\nScore",
          "Log Employer\nSize", "Cross-Metro\nJob Change"]
UNITS = ["Log points", "Probability points", "Supplied PageRank z-score units",
         "Log(1 + headcount) points", "Probability points"]
COLORS = {"positive": "#4C72B0", "negative": "#C44E52"}
TERCILE_COLORS = ["#009E73", "#E69F00", "#CC79A7"]
GROUPS = [
    ("Overall", ["overall"], ["Overall"]),
    ("Sex", ["gender_Male", "gender_Female"], ["Male", "Female"]),
    ("Managerial role", ["managerialRole_Managerial", "managerialRole_NonManagerial"],
     ["Managerial", "Non-managerial"]),
    ("Engineer role", ["engineerRole_Engineer", "engineerRole_NonEngineer"],
     ["Engineer", "Non-engineer"]),
    ("Previous wage\ntercile", ["wageTercile_H", "wageTercile_M", "wageTercile_L"],
     ["Wage: High", "Wage: Middle", "Wage: Low"]),
]
SENIORITY = [f"seniority_{x}" for x in ["1 Entry", "2 Junior", "3 Associate", "4 Manager",
                                        "5 Director", "6 Executive", "7 SrExecutive"]]
NOTE_ZH = "样本地域口径不同，不属于同一美国总体的直接复现比较"
NOTE_EN = "Different geographic sample / weight scope; not a direct replication within the same US population."
FOOT = "Formal 95% CIs; * p < 0.05, ** p < 0.01, *** p < 0.001; no marks at p >= 0.05."
NUMERIC = ["coef_eligible", "se_eligible", "ci_low_95", "ci_high_95", "p_value"]


def stars(p):
    if not math.isfinite(p) or p >= 0.05:
        return ""
    return "***" if p < 0.001 else "**" if p < 0.01 else "*"

def select(rows, family, outcome, **filters):
    return [r for r in rows if r["family"] == family and r["outcome"] == outcome
            and all(r.get(k) == v for k, v in filters.items())]

def one(rows, outcome, spec):
    found = [r for r in rows if r["outcome"] == outcome and r["spec"] == spec
             and r["family"] in ["overall", "subgroup"]]
    if len(found) != 1:
        raise ValueError(f"Expected single estimate: {outcome}, {spec}")
    return found[0]

def bounds(rows, padding=0.18):
    valid = [r for r in rows if r["status"] == "estimated"]
    lo = min([0] + [r["ci_low_95"] for r in valid])
    hi = max([0] + [r["ci_high_95"] for r in valid])
    span = hi - lo or 1
    return lo - padding * span, hi + padding * span

def format_coef(r):
    digits = 3 if r["outcome"] in OUTCOMES[:2] + OUTCOMES[4:] else 2
    return f"{r['coef_eligible']:.{digits}f}{r['plot_stars']}"

def axis_style(ax, grid=False):
    ax.tick_params(labelsize=9, length=3, width=.65)
    for spine in ax.spines.values():
        spine.set_linewidth(.7)
        spine.set_color("#444444")
    if grid:
        ax.grid(True, color="#e8e8e8", linewidth=.5, zorder=0)
    ax.xaxis.set_major_locator(MaxNLocator(4))
    ax.yaxis.set_major_locator(MaxNLocator(4))

def forest_cell(ax, vals, labels, limits, show_labels=True, header=None):
    ax.axvline(0, color="#888888", linestyle="--", lw=.7)
    for i, r in enumerate(vals):
        if r["status"] == "N/A_ceiling":
            ax.text(.5, i, "N/A (ceiling)", transform=ax.get_yaxis_transform(),
                    ha="center", va="center", fontsize=10, color="#555555")
            continue
        c, lo, hi = (r[k] for k in ["coef_eligible", "ci_low_95", "ci_high_95"])
        color = COLORS["positive" if c >= 0 else "negative"]
        ax.errorbar(c, i, xerr=[[c-lo], [hi-c]], fmt="o", ms=4.2, color=color,
                    capsize=2.5, elinewidth=1.1)
        ax.text(c, i-.25, format_coef(r), ha="center", va="bottom", fontsize=8.5)
    ax.set_xlim(*limits)
    ax.set_ylim(len(vals)-.35, -.8)
    axis_style(ax)
    # Explicit categorical ticks must survive axis_style's numeric locator.
    ax.set_yticks(range(len(labels)), labels if show_labels else [""]*len(labels))
    ax.tick_params(axis="y", length=0, pad=5)
    ax.xaxis.set_major_formatter(FuncFormatter(lambda x, _: f"{x:g}"))
    if header:
        ax.set_title(header, fontsize=11, fontweight="bold", pad=13,
                     bbox=dict(facecolor="#e7e7e7", edgecolor="none", pad=6))

def forest(rows, seniority=False, wage_only=False):
    ocs = OUTCOMES[:1] if wage_only else OUTCOMES
    groups = [("Previous seniority", SENIORITY,
               [s.replace("seniority_", "").replace("SrExecutive", "Senior executive") for s in SENIORITY])] if seniority else GROUPS
    fig = plt.figure(figsize=(7 if wage_only else 17, 7.5 if seniority else 9))
    gs = fig.add_gridspec(len(groups), len(ocs), height_ratios=[len(g[1])+.45 for g in groups],
                          left=.29 if wage_only else .18, right=.98, bottom=.14 if seniority else .11,
                          top=.80 if seniority or wage_only else .87,
                          hspace=.20, wspace=.35)
    for j, oc in enumerate(ocs):
        allvals = [one(rows, oc, s) for _, specs, _ in groups for s in specs]
        limits = bounds(allvals, .23)
        for i, (group, specs, labels) in enumerate(groups):
            ax = fig.add_subplot(gs[i,j])
            vals = [one(rows, oc, s) for s in specs]
            forest_cell(ax, vals, labels, limits, show_labels=j==0,
                        header=TITLES[OUTCOMES.index(oc)] if i==0 else None)
            if i != len(groups)-1:
                ax.tick_params(axis="x", labelbottom=False)
            else:
                ax.set_xlabel("Effect (95% CI)", fontsize=10)
            if j==0 and not seniority:
                pos = ax.get_position()
                fig.text(.015, (pos.y0+pos.y1)/2, group, fontsize=10, fontweight="bold",
                         va="center", bbox=dict(facecolor="#e7e7e7", edgecolor="none", pad=7))
    title = "Seven-level previous-seniority review" if seniority else "Figure 3 | Career outcomes and worker subgroups"
    if wage_only:
        title = "Figure 3 | Wage panel review"
    fig.suptitle(title, y=.98, fontsize=16, fontweight="bold")
    fig.text(.5,.925,"New data: current job in the United States, 2020-2024 | overall ATT-IPW",ha="center",fontsize=10)
    fig.text(.02,.037,FOOT,fontsize=9)
    fig.text(.02,.015,"Native coefficient units; no percent or odds-ratio conversion. " +
             ("Seniority 7 promotion is N/A, not a zero effect." if seniority else "All subgroup models reuse overall weights."),fontsize=9)
    return fig

def quarter_panel(ax, rows, oc, title=None, highlight=True):
    vals = sorted(select(rows,"quarter",oc), key=lambda r:r["quarter"])
    expected = [f"{y}-Q{q}" for y in range(2020,2025) for q in range(1,5)]
    if [r["quarter"] for r in vals] != expected:
        raise ValueError("Missing / duplicated quarter labels")
    x = np.arange(20)
    ax.axhline(0, color="#d55e5e", ls="--", lw=.8)
    ax.fill_between(x,[r["ci_low_95"] for r in vals],[r["ci_high_95"] for r in vals],
                    color="#2E86AB",alpha=.2,lw=0)
    ax.plot(x,[r["coef_eligible"] for r in vals],"o-",color="#2E86AB",lw=1.2,ms=3)
    ax.set_xticks([0,4,8,12,16],["2020","2021","2022","2023","2024"])
    ax.set_xlim(-.4,19.4)
    ax.set_ylim(*bounds(vals,.12))
    axis_style(ax,grid=True)
    # axis_style sets a locator; restore exact year tick positions.
    ax.set_xticks([0,4,8,12,16],["2020","2021","2022","2023","2024"])
    ax.set_title(title or TITLES[OUTCOMES.index(oc)].replace("\n"," "),loc="left",fontsize=11,fontweight="bold")
    ax.set_ylabel(UNITS[OUTCOMES.index(oc)],fontsize=9)
    if highlight and oc=="log_wage_growth":
        r=vals[2]
        ax.annotate(f"2020 Q3: {r['coef_eligible']:.5f}",xy=(2,r["coef_eligible"]),
                    xytext=(.40,.08),textcoords="axes fraction",fontsize=8.5,
                    arrowprops=dict(arrowstyle="-",lw=.7,color="#555555"),
                    bbox=dict(facecolor="white",alpha=.85,edgecolor="none",pad=2))
    ax.set_xlabel("Job-entry quarter",fontsize=9)

def region_panel(ax,rows,oc,title=None):
    vals=sorted(select(rows,"region",oc),key=lambda r:r["spec"])
    if len(vals)!=4 or [r["spec"].split("_")[1] for r in vals]!=["Q1","Q2","Q3","Q4"]:
        raise ValueError("Missing / duplicated region quartile labels")
    c=[r["coef_eligible"] for r in vals]
    ax.bar(range(4),c,width=.6,color=["#D48841" if x>=0 else "#4C819B" for x in c])
    ax.errorbar(range(4),c,yerr=[[r["coef_eligible"]-r["ci_low_95"] for r in vals],
                [r["ci_high_95"]-r["coef_eligible"] for r in vals]],fmt="none",ecolor="#555555",capsize=4,lw=1)
    ax.axhline(0,color="#333333",lw=.8)
    ax.set_ylim(*bounds(vals,.17))
    axis_style(ax)
    ax.set_xticks(range(4),["Q1","Q2","Q3","Q4"])
    ax.set_title(title or TITLES[OUTCOMES.index(oc)].replace("\n"," "),loc="left",fontsize=11,fontweight="bold")
    ax.set_ylabel(UNITS[OUTCOMES.index(oc)],fontsize=9)
    label="Median rent" if oc=="cross_metro_move" else "High-tech employment share"
    ax.set_xlabel(label+"\nof previous-job MSA (low to high)",fontsize=9)

def industry_panel(ax,rows,oc,previous=False):
    prefix="US_byPrevNAICS2" if previous else "US_byNAICS2"
    vals=[]
    for t in ["L","M","H"]:
        rr=select(rows,"industry",oc,scope=f"{prefix}_indTercile_{t}")
        if len(rr)!=1: raise ValueError("Missing / duplicate industry cell")
        vals.append(rr[0])
    # Display binary-outcome coefficients and CIs in percentage points only.
    scale=100 if oc in ("promotion_at_entry", "cross_metro_move") else 1
    lo,hi=(v*scale for v in bounds(vals,.22))
    span=hi-lo
    for i,(r,color) in enumerate(zip(vals,TERCILE_COLORS)):
        c=r["coef_eligible"]*scale
        ax.errorbar(i,c,yerr=[[c-r["ci_low_95"]*scale],[r["ci_high_95"]*scale-c]],fmt="o",color=color,capsize=4,ms=5,lw=1.2)
        ax.text(i,r["ci_high_95"]*scale+.025*span,r["plot_stars"],ha="center",va="bottom",fontsize=14,color=color)
    ax.axhline(0,color="#e06060",ls="--",lw=.8)
    ax.set_ylim(lo,hi)
    ax.set_xlim(-.55,2.55)
    axis_style(ax,grid=True)
    ax.set_xticks(range(3),["Low","Medium","High"])
    ax.tick_params(labelsize=12)
    ax.set_title(TITLES[OUTCOMES.index(oc)],fontsize=14,fontweight="bold",
                 bbox=dict(facecolor="#e7e7e7",edgecolor="none",pad=6),pad=13)
    labels=["Log points", "Percentage points", "Standardized score",
            "Log points", "Percentage points"]
    ax.set_ylabel(labels[OUTCOMES.index(oc)],fontsize=11)

def industry(rows,previous=False):
    fig,axs=plt.subplots(1,5,figsize=(14,4.2))
    for ax,oc in zip(axs,OUTCOMES): industry_panel(ax,rows,oc,previous)
    which="Previous" if previous else "Current"
    fig.subplots_adjust(left=.055,right=.99,bottom=.25,top=.82,wspace=.55)
    fig.text(.5,.12,f"Industry Remote-Intensity Tercile ({which} Job)",ha="center",fontsize=14,fontweight="bold")
    return fig

def save(fig,out,name):
    for ext in ["png","pdf","svg"]:
        fig.savefig(out/f"{name}.{ext}",dpi=300,facecolor="white")
    plt.close(fig)
