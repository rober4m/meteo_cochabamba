"""ECMWF IFS pipeline for the Cochabamba weather page.

Usage:
    python processing_ecmwf.py -o download            # IFS run -> hourly CSV in data/
    python processing_ecmwf.py -o process             # hourly CSV -> out/<city>/index.html
    python processing_ecmwf.py -o process -c myconfig
    python processing_ecmwf.py -o run_git
    python processing_ecmwf.py -o publish_forecast    # all three steps

Config keys (YAML in etc/, all optional):
    interpolation: pchip (default), cubicspline or linear (download step)
    forecast_file: hourly CSV in data/ to process (default: the newest)
"""
import earthkit.data as ekd
import numpy as np
import pandas as pd
from pathlib import Path
import datetime as dt
import time
import argparse
import logging
import subprocess
import sys

import build_site

### Logging info
from omegaconf import OmegaConf
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)-8s %(message)s",
                    datefmt="%Y-%m-%d %H:%M",
                    handlers=[logging.StreamHandler(), logging.FileHandler(Path(__file__).parent / "run.log")])
logger = logging.getLogger(__name__)

HERE = Path(__file__).parent
CONFIG_DIR = HERE / "etc"
DATA_DIR = HERE / "data"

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
def load_config(name: str | None) -> OmegaConf:
    """Load YAML config from etc/, or return empty config if none given."""
    if name is None:
        return OmegaConf.create({})

    path = Path(name).with_suffix(".yml")

    config_path = path if path.is_absolute() else CONFIG_DIR / path
    if not config_path.is_file():
        available = sorted(p.stem for p in CONFIG_DIR.glob("*.yml"))
        raise FileNotFoundError(f"Config not found: {config_path}. Available: {available}")

    return OmegaConf.load(config_path)

### Main functions
def test(cfg):
    logger.info("Test function")
    print("Things are working...")
    print(dt.date.today())
    city = load_config('cities')
    print(city.santacruz.lat)
    cities = [city.cochabamba, city.santacruz]
    for cc in cities:
        LAT = cc.lat
        LON = cc.lon
        logger.info(f'Processing : {cc.name}')


def download(cfg):
    """Download the latest IFS run, interpolate it to hourly and save it as a CSV in data/."""
    logger.info("Running download step")
    method = cfg.get("interpolation", "pchip")
    date = dt.date.today()
    # variables = ["2m_temperature", "total_precipitation", "2m_dew_point", "total_cloud_cover"]
    # variables = ["2t", "tp", "2d", "tcc"]

    request = {
        "stream": "oper",
        "type": "fc",
        "levtype": "sfc",
        "param": ["2t", "tp", "2d", "tcc", "10u", "10v"],     # 2 m temperature, total precip, 2 m dew point, total cloud cover
        "date": date,
        "step": list(range(0, 91, 3)),          # 06z/18z open-data runs only go to 90 h
    }
    logger.info(f"Downloading IFS data for {date}")

    # Try the newest run first, fall back to the previous one
    for run in [12, 6, 0]:
        try:
            request["time"] = run
            ds = ekd.from_source("ecmwf-open-data", request)
            break
        except Exception:
            logger.exception(f"{run:02d}z not available, trying the previous run")
            time.sleep(4)
    else:
        raise RuntimeError("No IFS run available today! :(")

    DATA_DIR.mkdir(exist_ok=True)
    # ds.to_target("file", DATA_DIR / f"ifs_raw_{date}_{run}.grib2")

    # Take the grid point nearest to the city
    city = load_config('cities')
    cities = [city.cochabamba, city.santacruz]
    for cc in cities:
        LAT = cc.lat
        LON = cc.lon
        CITY = cc.code
        logger.info(f"Processing forecast for: {cc.name}")
        df = ds.to_xarray().sel(latitude=LAT, longitude=LON, method="nearest").to_dataframe().reset_index()
        run_start = pd.Timestamp(date) + pd.Timedelta(hours=run)     # UTC
        hourly = to_hourly(to_native(df, run_start), method)

        out_file = DATA_DIR / f"{CITY.lower()}_ifs_{date}_{run:02d}z_hourly.csv"
        hourly.to_csv(out_file, index=False, date_format="%Y-%m-%d %H:%M")
        logger.info(f"Saved hourly data ({method}) to {out_file.name}")
    return 


def to_native(df: pd.DataFrame, run_start: pd.Timestamp) -> pd.DataFrame:
    """The raw IFS steps (3-hourly) in local time, with the page's units and column names."""
    t = df["2t"] - 273.15                   # K -> °C
    td = df["2d"] - 273.15
    ws = np.sqrt(df["10u"]**2 + df["10v"]**2)
    return pd.DataFrame({
        # run start (UTC) + forecast step, shifted to Bolivia time
        "time": run_start + pd.to_timedelta(df["step"]) + UTC_OFFSET,
        "temperature_c": t,
        "rh_pct": (100 * np.exp(17.625 * td / (243.04 + td)) / np.exp(17.625 * t / (243.04 + t))).clip(0, 100),
        "cloud_pct": df["tcc"] * 100,       # 0-1 -> %
        # accumulated m -> mm of rain in the step ending at this time
        "precip_mm": (df["tp"] * 1000).diff().clip(lower=0).fillna(0),
        "wind_speed": ws,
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
    hourly = df[["temperature_c", "rh_pct", "cloud_pct", "wind_speed"]].reindex(hours)
    # pandas needs a numeric index for the scipy methods: use hours since the start
    hourly.index = (hourly.index - hours[0]) / pd.Timedelta(hours=1)
    hourly = hourly.interpolate(method=INTERPOLATIONS[method]).set_axis(hours)
    hourly[["rh_pct", "cloud_pct"]] = hourly[["rh_pct", "cloud_pct"]].clip(0, 100)

    # Rain is a total over each 3-hour step, not a smooth curve: spread it evenly over those hours
    step_hours = df.index.to_series().diff().dt.total_seconds().div(3600).bfill()
    hourly["precip_mm"] = (df["precip_mm"] / step_hours).reindex(hours).bfill()

    hourly = hourly.round({"temperature_c": 1, "precip_mm": 2, "wind_speed":2})
    hourly[["rh_pct", "cloud_pct"]] = hourly[["rh_pct", "cloud_pct"]].round().astype(int)
    return hourly.rename_axis("time").reset_index()


def process(cfg):
    """Build the website from the newest hourly forecast (or the one named in the config)."""
    logger.info("Running process step")

    city = load_config('cities')
    city = load_config('cities')
    cities = [city.cochabamba, city.santacruz]
    for cc in cities:
        CITY = cc.code
        forecast_file = cfg.get("forecast_file")
        if forecast_file:
            csv_file = DATA_DIR / forecast_file
        else:
            files = sorted(DATA_DIR.glob(f"{CITY.lower()}_ifs_*z_hourly.csv"))
            if not files:
                raise FileNotFoundError(f"No IFS forecast in {DATA_DIR}, run the download step first")
            csv_file = files[-1]
        logger.info(f"Processing {csv_file.name}")

        # The run start comes from the file name: <city>_ifs_<YYYY-MM-DD>_<HH>z_hourly.csv
        _, _, date, run, _ = csv_file.stem.split("_")
        run_start = pd.Timestamp(f"{date} {run[:2]}:00")     # UTC
        logger.info(f"Processing... {run_start}")

        hourly = pd.read_csv(csv_file, parse_dates=["time"])
        source = f"ECMWF, run {run_start:%-d %b %Y %H} UTC"
        out_dir = HERE / cc.page_dir 
        out_dir.mkdir(exist_ok=True, parents=True)
        out_site = out_dir / "index.html"
        page = build_site.build(hourly, source=source, out_site=out_site, city=cc)
        logger.info(f"Website updated: {page}")
    return 


def git(*arg):
    res = subprocess.run(["git", *arg], cwd=HERE, check=True, 
                            capture_output=True, text=True)
    logger.info(res.stdout.strip())
    return res


def run_git(cfg) -> None:
    logger.info("Running git step")
    date = dt.date.today()
    message = f"update forecast for {date}"
    git("add", "--all")
    # Nothing new (e.g. same IFS run as last time): commit would fail, so stop here
    if subprocess.run(["git", "diff", "--cached", "--quiet"], cwd=HERE).returncode == 0:
        logger.info("No changes to commit")
        return
    git("commit", "-m", message)
    git("push")

def publish_forecast(cfg):
    download(cfg)
    process(cfg)
    run_git(cfg)

OPERATIONS = {"test": test, "download": download, "process": process, "run_git": run_git, "publish_forecast":publish_forecast}

if __name__ == "__main__":
    main()
