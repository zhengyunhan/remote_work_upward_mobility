# Software environment

The analysis used Python3.12.3 and R4.5.3, including fixest0.14.2. `requirements.txt` pins the recorded direct Python dependencies. `python-packages.production.json` and `R-packages.production.csv` record installed package versions. These are software inventories, not research data.

Create an isolated Python environment:

```sh
python3.12 -m venv env-python
env-python/bin/python -m pip install -r environment/requirements.txt
```

The Linux64 R environment can be restored from the real explicit conda package export, without solving new package versions:

```sh
micromamba create --yes --prefix ./env-r --file environment/R-linux-64.explicit.txt
```

Use `env-r/bin/Rscript` for the example commands. The explicit list contains exact package URLs/checksums and is Linux-x86_64-specific. It is not a cross-platform renv lock. A separate macOS/Windows dependency resolution may be necessary and must not silently change the statistical library version or SSC settings.

## Validation scope

The Linux64 explicit R environment was restored in a fresh prefix and its main-model synthetic tests passed. The Python code and examples passed in the recorded analysis virtual environment. Dependency metadata for a new isolated Python environment resolved, but a complete new installation did not finish within a bounded network-download test. It is not marked as independently restored.

For Python builds without ensurepip, create a venv with `python3.12 -m venv --without-pip env-python`; an existing user-owned pip can install into it using `existing-python -m pip --python env-python/bin/python install -r environment/requirements.txt`. Do not replace the statistical dependencies with arbitrary versions to bypass installation failures.

A bounded supplementary offline installation check found the local cache lacked the required pyarrow26.0.0 wheel, so a fresh cache-only install could not complete. The existing controlled Python environment was checked against all12 direct pins and imported them successfully. This confirms current usability, not a completed independent clean install; new installations require network access or a complete matching wheel set. No package versions were relaxed.
