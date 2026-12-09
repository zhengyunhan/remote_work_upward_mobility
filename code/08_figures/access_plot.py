#!/usr/bin/env python3
"""CSV-only Figure5A consumer, visually matched to Manuscript-R0 page 18.

Usage on the project server:
  .venv/bin/python code/plot_figure5a_access.py --output /path/figure5A_check.png

Step12 can import read_access_csv() and plot_figure5a(ax, data) into an assembly.
No Parquet/RAW reads, quantiles, proportions, confidence intervals, IPW or models
are computed here. The input's saved Wilson limits are drawn as asymmetric CI.
The original A producer was not located. Purple is recovered exactly from the
PDF's embedded image; canvas/font/line geometry is a close visual reconstruction
using the existing Figure5B notebook's Matplotlib conventions. No panel letter:
the original manuscript adds A at the assembly layer, outside the A image.
"""
import argparse
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from matplotlib.ticker import FormatStrFormatter
import numpy as np
import pandas as pd

BAR_COLOR = '#8c6bb1'  # Exact dominant fill in the PDF's embedded A PNG.
FIGSIZE = (7.0, 7.0 * 1055 / 1123)  # Original embedded panel's aspect ratio.
AXES_RECT = (207 / 1123, 107 / 1055, 899 / 1123, 932 / 1055)
STYLE = dict(bar_color=BAR_COLOR, bar_width=.6, bar_edge='black', bar_linewidth=.6,
             errorbar_color='black', errorbar_linewidth=.8, capsize=2,
             font_family='DejaVu Sans', label_fontsize=16, tick_fontsize=14,
             y_unit='probability, not percent', y_limits=[0, .0442], y_tick_step=.005,
             legend=False, grid=False, panel_letter='assembly layer only')


def read_access_csv(path):
    data = pd.read_csv(path)
    fields = ['wage_decile', 'access', 'ci_low_wilson95', 'ci_high_wilson95']
    assert set(fields).issubset(data.columns), 'Missing verified input columns'
    assert data.wage_decile.is_unique and len(data) == 10
    data = data.sort_values('wage_decile').reset_index(drop=True)
    np.testing.assert_array_equal(data.wage_decile, np.arange(1, 11))
    assert np.isfinite(data[fields].to_numpy()).all()
    assert ((data.ci_low_wilson95 >= 0) & (data.ci_low_wilson95 <= data.access)
            & (data.access <= data.ci_high_wilson95) & (data.ci_high_wilson95 <= 1)).all()
    assert data.ci_high_wilson95.max() < STYLE['y_limits'][1], 'Original-style axis would clip CI; review before changing scale'
    return data

def plot_figure5a(ax, data):
    """Draw saved access/CI values on an existing Axes for future assembly."""
    x = np.arange(len(data))
    y = data.access.to_numpy()
    low = data.ci_low_wilson95.to_numpy()
    high = data.ci_high_wilson95.to_numpy()
    bars = ax.bar(x, y, width=.6, color=BAR_COLOR, edgecolor='black', linewidth=.6)
    errors = ax.errorbar(x, y, yerr=np.vstack((y-low, high-y)), fmt='none',
                        ecolor='black', elinewidth=.8, capsize=2, capthick=.8)
    ax.set_xlabel('Previous wage decile', fontsize=16, fontfamily='DejaVu Sans')
    ax.set_ylabel('Probability of entering\nremote-eligible job', fontsize=16,
                  fontfamily='DejaVu Sans')
    ax.set_xticks(x, [f'D{i}' for i in data.wage_decile])
    ax.set_xlim(-.8, 9.8)
    ax.set_ylim(*STYLE['y_limits'])
    ax.set_yticks(np.arange(0, .0401, .005))
    ax.yaxis.set_major_formatter(FormatStrFormatter('%.3f'))
    ax.tick_params(axis='both', which='major', labelsize=14, direction='out',
                   length=3.5, width=.8, colors='black')
    ax.minorticks_off()
    for label in ax.get_xticklabels() + ax.get_yticklabels():
        label.set_fontfamily('DejaVu Sans')
    ax.grid(False)
    ax.set_facecolor('white')
    for side in ['top', 'right']:
        ax.spines[side].set_visible(False)
    for side in ['bottom', 'left']:
        ax.spines[side].set_visible(True)
        ax.spines[side].set_color('black')
        ax.spines[side].set_linewidth(.8)
    return bars, errors
