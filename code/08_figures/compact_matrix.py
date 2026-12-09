#!/usr/bin/env python3
"""Plot overall and subgroup estimates in a compact coefficient matrix."""
import argparse
import csv
import hashlib
import json
from pathlib import Path
import re
import shutil
import xml.etree.ElementTree as ET

import matplotlib
matplotlib.use("Agg")
from matplotlib.patches import Rectangle
import numpy as np
from PIL import Image
import pymupdf

import coefficient_plots as review

FIGURE_SIZE = (13.59, 7.10)
PAPER_WIDTH = 6.5  # Letter minus two one-inch geometry margins in main.tex.
PANEL_WIDTH = 1.95
COLUMN_GAP = .20
STRIP_LEFT = .10
STRIP_WIDTH = 1.48
FIRST_COLUMN = 2.90
ROW_GAP = .083
HEADER_HEIGHT = .58
TOP = .10
BOTTOM = .54
STRIP_FILL = "#e7e7e7"
ROW_LABELS = ["Overall", "Gender", "Managerial role", "Engineering\noccupation", "Previous wage\ntercile"]
COLUMN_LABELS = ["Log Wage\nGrowth", "Upward Seniority\nMove", "Employer\nCentrality Score",
                 "Log Employer\nSize", "Cross-Metro\nJob Change"]
FONTS = dict(outcome=13, attribute=11.8, subgroup=10.8, estimate=10.2, tick=10.8, xlabel=12)
FIELDS = {"coef_eligible": "coefficient", "se_eligible": "SE", "ci_low_95": "ci_low",
          "ci_high_95": "ci_high", "p_value": "p"}
HREF = "{http://www.w3.org/1999/xlink}href"


def compact_matrix(rows):
    # Keep the accepted axes artists and scales. Reposition the axes as facets,
    # with dedicated full-width and full-height strip rectangles.
    fig = review.forest(rows)
    for text in list(fig.texts):
        text.remove()
    fig.set_size_inches(*FIGURE_SIZE)
    w, h = FIGURE_SIZE
    weights = [len(group) + .45 for _, group, _ in review.GROUPS]
    panel_top = h - TOP - HEADER_HEIGHT
    usable_height = panel_top - BOTTOM - 4 * ROW_GAP
    row_boxes = []
    upper = panel_top
    for weight in weights:
        height = usable_height * weight / sum(weights)
        row_boxes.append((upper - height, height))
        upper -= height + ROW_GAP

    def strip(gid, x, y, width, height, label, size):
        box = Rectangle((x / w, y / h), width / w, height / h, transform=fig.transFigure,
                        facecolor=STRIP_FILL, edgecolor="none", gid=gid)
        fig.add_artist(box)
        text = fig.text((x + width / 2) / w, (y + height / 2) / h, label, ha="center", va="center",
                        fontsize=size, fontweight="bold", linespacing=1.08)
        return box, text

    strips = []
    for col, title in enumerate(COLUMN_LABELS):
        x = FIRST_COLUMN + col * (PANEL_WIDTH + COLUMN_GAP)
        strips.append(strip(f"outcome_strip_{col + 1}", x, panel_top, PANEL_WIDTH, HEADER_HEIGHT, title, FONTS["outcome"]))
        for row, (y, height) in enumerate(row_boxes):
            ax = fig.axes[5 * col + row]
            ax.set_position((x / w, y / h, PANEL_WIDTH / w, height / h))
            ax.set_title("")
            ax.set_xlabel("")
            ax.tick_params(axis="y", labelsize=FONTS["subgroup"], pad=5)
            ax.tick_params(axis="x", labelsize=FONTS["tick"])
            for label in ax.texts:
                label.set_fontsize(FONTS["estimate"])
    for row, ((y, height), label) in enumerate(zip(row_boxes, ROW_LABELS, strict=True)):
        strips.append(strip(f"attribute_strip_{row + 1}", STRIP_LEFT, y, STRIP_WIDTH, height, label, FONTS["attribute"]))
    plot_middle = (FIRST_COLUMN + (5 * PANEL_WIDTH + 4 * COLUMN_GAP) / 2) / w
    fig.text(plot_middle, .09 / h, "Effect (95% CI)", ha="center", va="bottom", fontsize=FONTS["xlabel"])
    return fig, strips
