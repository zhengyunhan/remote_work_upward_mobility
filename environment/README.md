# Software environment

The analysis used Python 3.12.3 and R 4.5.3, including fixest 0.14.2. [requirements.txt](requirements.txt) pins direct Python dependencies. [python-packages.production.json](python-packages.production.json) and [R-packages.production.csv](R-packages.production.csv) record installed package versions.

## Python

From the repository root:

```sh
python3.12 -m venv env-python
env-python/bin/python -m pip install -r environment/requirements.txt
```

For Python builds without `ensurepip`, create the environment with `--without-pip` and use an existing pip installation with `--python env-python/bin/python`.

## R

The explicit package file specifies the Linux x86-64 environment:

```sh
micromamba create --yes --prefix ./env-r --file environment/R-linux-64.explicit.txt
export RSCRIPT="$PWD/env-r/bin/Rscript"
```

The file includes exact package URLs and checksums. Other operating systems require a platform-specific environment; retain the recorded statistical package versions and small-sample correction settings.

## Validation

Static checks and synthetic examples passed in the recorded analysis environment. A separate Linux R environment was restored and passed synthetic main-model tests. Independent clean-environment Python installation has not been fully verified; the pinned dependencies were checked and imported in the existing environment.
