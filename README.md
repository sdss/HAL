# HAL

![Versions](https://img.shields.io/badge/python-≥3.12-blue)
[![Documentation Status](https://readthedocs.org/projects/sdss-hal/badge/?version=latest)](https://sdss-hal.readthedocs.io/en/latest/?badge=latest)
[![Test](https://github.com/sdss/hal/actions/workflows/test.yml/badge.svg)](https://github.com/sdss/hal/actions/workflows/test.yml)
[![codecov](https://codecov.io/gh/sdss/hal/branch/main/graph/badge.svg)](https://codecov.io/gh/sdss/hal)

High-level observing actor for SDSS-V (replaces SOP)

## Installation

You should be able to install `HAL` by doing

```console
pip install sdss-hal
```

To build from source, use

```console
git clone git@github.com:sdss/hal
cd hal
pip install .
```

### CentOS 7

`numpy` 2.3 and newer do not provide wheels for CentOS 7 (glibc 2.17), and compiling `numpy` with the system tools fails with ``no such instruction: `endbr64'``. Install `HAL` with an older version of `numpy`, using [uv](https://docs.astral.sh/uv/)

```console
uv pip install --only-binary numpy sdss-hal "numpy<2.3"
```

or, from the root of a clone of the repository

```console
uv venv --python 3.12
uv pip install --only-binary numpy -e . "numpy<2.3"
```

In the second case do not use `uv sync`, which installs the version of `numpy` in `uv.lock`, and run commands with `uv run --no-sync`.
