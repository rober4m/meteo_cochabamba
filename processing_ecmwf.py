"""ECMWF IFS pipeline for the Cochabamba weather page.

Usage:
    python processing_ecmwf.py -o download
    python processing_ecmwf.py -o process
    python processing_ecmwf.py -o process -c myconfig

Config keys (YAML in etc/, all optional):
    forecast_file: 3-hourly CSV in data/ to process (default: the newest)
    interpolation: pchip (default), cubicspline or linear
    python processing_ecmwf.py -o git_actions
"""
import earthkit.data as ekd
import numpy as np
import pandas as pd
from pathlib import Path
import datetime as dt
import argparse
import logging
import subprocess
import sys

import build_site

### Logging info
from omegaconf import OmegaConf
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)-8s %(message)s",
                    handlers=[logging.StreamHandler(), logging.FileHandler("run.log")])
logger = logging.getLogger(__name__)

HERE = Path(__file__).parent
CONFIG_DIR = HERE / "etc"
DATA_DIR = HERE / "data"
SITE_DIR = HERE / "site"

CITY = "Cochabamba"
LAT, LON = -17.40125, -66.16757
UTC_OFFSET = pd.Timedelta(hours=-4)     # Bolivia time, no daylight saving

### Parser section
def main() -> None:
    parser = argparse.ArgumentParser(description="Pipeline runner")
    parser.add_argument("-o", "--operation", required=True, choices=OPERATIONS.keys())
    parser.add_argument("-c", "--config", default=None, help="Optional YAML file in etc/")
    args = parser.parse_args()
    try:
        cfg = load_config(args.config)
    except FileNotFoundError as e:
        logger.error(e)
        sys.exit(1)

    OPERATIONS[args.operation](cfg)

#### Config loader
def load_config(path: str | None) -> OmegaConf:
    """Load YAML config from etc/, or return empty config if none given."""
    if path is None:
        return OmegaConf.create({})

    if not path.endswith((".yaml", ".yml")):
        path += ".yaml"

    config_path = CONFIG_DIR / path
    if not config_path.exists():
        raise FileNotFoundError(f"Config file not found: {config_path}")

    return OmegaConf.load(config_path)

### Main functions
def test(cfg):
    logger.info("Test function")
    print("Things are working...")
    print(dt.date.today())


def download(cfg):
    logger.info("Running download step")

    date = dt.date.today()

    # variables = ["2m_temperature", "total_precipitation", "2m_dew_point", "total_cloud_cover"]
    variables = ["2t", "tp", "2d", "tcc"]

    request = {
        "stream": "oper",
        "type": "fc",
        "levtype": "sfc",
        "param": variables,
        "date": date,
        "step": list(range(0, 97, 3)),
    }
    print(f"Downloading IFS data for {CITY}")

    # Try the newest run first, fall back to the previous one
    for run in [6, 0]:
        try:
            request["time"] = run
            ds = ekd.from_source("ecmwf-open-data", request)
            break
        except Exception:
            print(f"{run:02d}z not available, trying the previous run")
    else:
        raise RuntimeError("No IFS run available today! :(")

    DATA_DIR.mkdir(exist_ok=True)
    ds.to_target("file", DATA_DIR / f"ifs_raw_{CITY.lower()}.grib2")

    # Take the grid point nearest to the city
    xr_ds = ds.to_xarray().sel(latitude=LAT, longitude=LON, method="nearest")
    df = xr_ds.to_dataframe().reset_index()

    # Convert units
    t = df["2t"] - 273.15                   # K -> °C
    td = df["2d"] - 273.15
    df["temperature"] = t
    df["relative_humidity"] = 100 * np.exp(17.625 * td / (243.04 + td)) / np.exp(17.625 * t / (243.04 + t))
    df["precipitation"] = (df["tp"] * 1000).diff().clip(lower=0).fillna(0)  # accumulated m -> mm per step
    df["cloud_cover"] = df["tcc"] * 100     # 0-1 -> %

    # Correct UTC time to local time: run start + forecast step, shifted to Bolivia time
    run_start = pd.Timestamp(date) + pd.Timedelta(hours=run)     # UTC
    df["time"] = run_start + pd.to_timedelta(df["step"]) + UTC_OFFSET
    native = to_native(df)

    # Keep the native 3-hourly values; the process step makes them hourly
    out_file = DATA_DIR / f"{CITY.lower()}_ifs_{date}_{run:02d}z_3hourly.csv"
    native.to_csv(out_file, index=False, date_format="%Y-%m-%d %H:%M")

    print(f"Saved 3-hourly data to {out_file}")
    return native


def to_native(df: pd.DataFrame) -> pd.DataFrame:
    """The IFS steps (3-hourly, local time) in the page's units and column names."""
    return pd.DataFrame({
        "time": df["time"],
        "temperature_c": df["temperature"],
        "rh_pct": df["relative_humidity"].clip(0, 100),
        "cloud_pct": df["cloud_cover"],
        "precip_mm": df["precipitation"],    # rain in the step ending at this time
    }).reset_index(drop=True)


# Smooth curves through the 3-hourly points. Both pass exactly through the IFS values:
#   pchip        shape-preserving cubic: smooth, never overshoots (no invented peaks or dips)
#   cubicspline  natural cubic spline: smoothest curve, but can overshoot a little at sharp turns
#   linear       straight lines between points (the old behaviour, with kinks every 3 hours)
INTERPOLATIONS = {"pchip": "pchip", "cubicspline": "cubicspline", "linear": "index"}


def to_hourly(native: pd.DataFrame, method: str = "pchip") -> pd.DataFrame:
    """Interpolate 3-hourly IFS values to every hour."""
    if method not in INTERPOLATIONS:
        raise ValueError(f"interpolation must be one of {list(INTERPOLATIONS)}, not {method!r}")
    df = native.set_index("time")
    hours = pd.date_range(df.index[0], df.index[-1], freq="h")
    hourly = df[["temperature_c", "rh_pct", "cloud_pct"]].reindex(hours)
    # pandas needs a numeric index for the scipy methods: use hours since the start
    hourly.index = (hourly.index - hours[0]) / pd.Timedelta(hours=1)
    hourly = hourly.interpolate(method=INTERPOLATIONS[method]).set_axis(hours)
    hourly[["rh_pct", "cloud_pct"]] = hourly[["rh_pct", "cloud_pct"]].clip(0, 100)

    # Rain is a total over each 3-hour step, not a smooth curve: spread it evenly over those hours
    step_hours = df.index.to_series().diff().dt.total_seconds().div(3600).bfill()
    hourly["precip_mm"] = (df["precip_mm"] / step_hours).reindex(hours).bfill()

    hourly = hourly.round({"temperature_c": 1, "precip_mm": 2})
    hourly[["rh_pct", "cloud_pct"]] = hourly[["rh_pct", "cloud_pct"]].round().astype(int)
    return hourly.rename_axis("time").reset_index()


def process(cfg):
    logger.info("Running process step")

    # Latest forecast file, or the one named in the config (file name in data/)
    forecast_file = cfg.get("forecast_file")
    if forecast_file:
        csv_file = DATA_DIR / forecast_file
    else:
        files = sorted(DATA_DIR.glob(f"{CITY.lower()}_ifs_*z_3hourly.csv"))
        if not files:
            raise FileNotFoundError(f"No IFS forecast in {DATA_DIR}, run the download step first")
        csv_file = files[-1]
    print(f"Processing {csv_file.name}")

    # The run start comes from the file name: <city>_ifs_<YYYY-MM-DD>_<HH>z_3hourly.csv
    _, _, date, run, _ = csv_file.stem.split("_")
    run_start = pd.Timestamp(f"{date} {run[:2]}:00")     # UTC

    # 3-hourly, already in Bolivia time (done in the download step) -> hourly
    method = cfg.get("interpolation", "pchip")
    native = pd.read_csv(csv_file, parse_dates=["time"])
    hourly = to_hourly(native, method)
    hourly_file = csv_file.with_name(csv_file.name.replace("_3hourly", "_hourly"))
    hourly.to_csv(hourly_file, index=False, date_format="%Y-%m-%d %H:%M")
    print(f"Saved hourly data ({method}) to {hourly_file.name}")

    source = f"ECMWF IFS open data, run {run_start:%-d %b %Y %H} UTC"
    page = build_site.build(hourly, source=source)
    print(f"Website updated: {page}")
    return hourly


def git_actions(cfg) -> None:
    logger.info("Running git step")

    remote = cfg.get("git_remote", "origin")
    message = f"Update {CITY} forecast page ({dt.datetime.now(dt.timezone.utc):%Y-%m-%d %H:%M} UTC)"

    try:
        run_git("add", SITE_DIR)
        # Nothing staged means the page did not change: no commit needed
        if run_git("diff", "--cached", "--quiet", check=False).returncode == 0:
            print("Site unchanged, nothing to push")
            return
        run_git("commit", "-m", message)
        run_git("push", remote, "HEAD")
    except subprocess.CalledProcessError as e:
        logger.error(f"git {e.cmd[3]} failed: {e.stderr.strip()}")
        sys.exit(1)

    print(f"Pushed site to {remote}: {message}")


def run_git(*args, check=True) -> subprocess.CompletedProcess:
    """Run a git command in the project folder."""
    return subprocess.run(["git", "-C", HERE, *map(str, args)], check=check, capture_output=True, text=True)

OPERATIONS = {"test": test, "download": download, "process": process, "git_actions": git_actions}

if __name__ == "__main__":
    main()
