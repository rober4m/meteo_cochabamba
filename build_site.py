"""Build a CityStroom city weather page from hourly data.

Real forecast (called from the pipeline):
    python processing_ecmwf.py -o process

Sample data preview:
    python make_sample_data.py
    python build_site.py

Input columns: time, temperature_c, rh_pct, cloud_pct, precip_mm (hourly, local time).
"""
import base64
import json
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from string import Template

import pandas as pd
import plotly.graph_objects as go
from omegaconf import OmegaConf
from plotly.subplots import make_subplots

HERE = Path(__file__).parent
SAMPLE_DATA = HERE / "data" / "cochabamba_hourly.csv"
OUT = Path(tempfile.gettempdir()) / "meteo_sample_preview.html"   # sample data only, never published
LOGO = HERE / "data" / "logo.png"
TEMPLATE = HERE / "template.html"
CITIES = HERE / "etc" / "cities.yml"

SLOT_HOURS = [7, 12, 16, 20]      # the four columns in the main box
HEAVY_RAIN_MM = 5                 # hourly rain for a yellow warning, for cities without precip_warnings
CHART_DAYS = 3                    # the charts show today, tomorrow and the day after tomorrow

# CityStroom colours (from the logo) + SMHI warning yellow
NAVY, NAVY_700, NAVY_900 = "#062740", "#0E3A5C", "#031829"
LEAF, LEAF_700, LEAF_100 = "#7AAD42", "#4E7D27", "#E6F0D9"
SKY, SKY_100 = "#BED5EA", "#EAF2F9"
YELLOW = "#FFD500"
WARN_COLORS = {"Yellow": YELLOW, "Orange": "#FF8C00", "Red": "#E3000F"}
FONT = "Rethink Sans, Arial, sans-serif"


# ---------- weather icons (small inline SVGs) ----------
CLOUD = (f'<path d="M15 38H35A7 7 0 0 0 35 24A10 10 0 0 0 16 22A8 8 0 0 0 15 38Z" '
         f'fill="#fff" stroke="{NAVY}" stroke-width="2.6" stroke-linejoin="round"/>')
SUN = (f'<g stroke="{NAVY}" stroke-width="2.4" stroke-linecap="round">'
       + "".join(f'<line x1="24" y1="7" x2="24" y2="11" transform="rotate({a} 24 24)"/>'
                 for a in range(0, 360, 45))
       + f'<circle cx="24" cy="24" r="8.5" fill="{YELLOW}"/></g>')
MOON = (f'<path d="M28 9A14 14 0 1 0 39 30A11 11 0 0 1 28 9Z" fill="{YELLOW}" '
        f'stroke="{NAVY}" stroke-width="2.4" stroke-linejoin="round"/>')
RAIN = (f'<g stroke="{NAVY_700}" stroke-width="2.4" stroke-linecap="round">'
        '<line x1="19" y1="37" x2="17" y2="43"/><line x1="25" y1="37" x2="23" y2="43"/>'
        '<line x1="31" y1="37" x2="29" y2="43"/></g>')


def icon_kind(cloud, precip, hour):
    night = hour < 6 or hour >= 19
    if precip >= 0.3:
        return "rain"
    if cloud >= 70:
        return "cloud"
    if cloud >= 30:
        return "partly-night" if night else "partly-day"
    return "moon" if night else "sun"


def icon_svg(kind, size=48):
    small = lambda s: f'<g transform="translate(-6 -7) scale(.8)">{s}</g>'
    body = {
        "sun": SUN,
        "moon": MOON,
        "cloud": CLOUD,
        "partly-day": small(SUN) + f'<g transform="translate(3 2)">{CLOUD}</g>',
        "partly-night": small(MOON) + f'<g transform="translate(3 2)">{CLOUD}</g>',
        "rain": f'<g transform="translate(0 -6)">{CLOUD}</g>' + RAIN,
    }[kind]
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 48 48" width="{size}" '
            f'height="{size}" role="img" aria-label="{kind.replace("-", " ")}">{body}</svg>')


def svg_data_uri(svg):
    return "data:image/svg+xml;base64," + base64.b64encode(svg.encode()).decode()


def hour_label(ts):
    return ts.strftime("%I %p").lstrip("0")


# ---------- the hourly charts (Plotly) ----------
def make_chart(df, now):
    fig = make_subplots(rows=4, cols=1, shared_xaxes=True, vertical_spacing=0.075,
                        row_heights=[0.31, 0.23, 0.23, 0.23],
                        subplot_titles=["Temperature (°C)", "Wind speed (m/s)",
                                        "Cloud cover (%)", "Precipitation (mm)"])
    t = df["time"]
    long_range = len(df) > 49                   # more than two days: thin out ticks and symbols
    every = 3 if long_range else 2              # hours between weather symbols
    hover = "%{x|%a %-d %b, %-I %p}<br><b>%{y}</b>"
    fig.add_scatter(x=t, y=df.temperature_c, mode="lines", line=dict(color=NAVY, width=3, shape="spline"),
                    name="Temperature", hovertemplate=hover + " °C<extra></extra>", row=1, col=1)
    fig.add_scatter(x=t, y=df.wind_speed, mode="lines", line=dict(color=LEAF_700, width=3, shape="spline"),
                    name="Wind Speed", hovertemplate=hover + " m/s<extra></extra>", row=2, col=1)
    fig.add_scatter(x=t, y=df.cloud_pct, mode="lines", fill="tozeroy", fillcolor=SKY,
                    line=dict(color=NAVY_700, width=1.5, shape="spline"),
                    name="Cloud cover", hovertemplate=hover + " %<extra></extra>", row=3, col=1)
    fig.add_bar(x=t, y=df.precip_mm, marker_color=NAVY_700, name="Precipitation",
                text=[f"{v:g}" if v > 0 else "" for v in df.precip_mm], textposition="outside",
                textfont=dict(size=11, color=NAVY), cliponaxis=False,
                hovertemplate=hover + " mm<extra></extra>", row=4, col=1)

    # Weather symbols above the temperature curve, every few hours (like SMHI)
    for _, r in df.iloc[::every].iterrows():
        fig.add_layout_image(source=svg_data_uri(icon_svg(r.kind)), xref="x", yref="y domain",
                             x=r.time, y=1.20, sizex=1.05 * every * 3600 * 1000, sizey=0.22,
                             xanchor="center", yanchor="top", layer="above", name="symbol")

    # Shade every second day and mark "now" in warning yellow
    for d in sorted(df.time.dt.normalize().unique())[1::2]:
        fig.add_vrect(x0=d, x1=d + pd.Timedelta(days=1), fillcolor=SKY_100, line_width=0, layer="below")
    fig.add_vline(x=now, line=dict(color=YELLOW, width=3), name="now")
    fig.add_annotation(x=now, y=1.24, xref="x", yref="paper", text="<b>Now</b>", showarrow=False, name="now",
                       bgcolor=YELLOW, font=dict(color=NAVY, size=12), borderpad=3)

    lo, hi = df.temperature_c.min(), df.temperature_c.max()
    lo_ws, hi_ws = df.wind_speed.min(), df.wind_speed.max()
    fig.update_yaxes(range=[lo - 2, hi + 4], row=1, col=1)
    fig.update_yaxes(range=[0, hi_ws + 2], row=2, col=1)  # Wind speed 
    # fig.update_yaxes(range=[0, 100], tickvals=[25, 50, 75, 100], row=2, col=1)  # Relative humidity
    fig.update_yaxes(range=[0, 103], tickvals=[25, 50, 75, 100], row=3, col=1)
    top = max(3, df.precip_mm.max() * 1.3)
    step = 1 if top <= 5 else (2 if top <= 10 else 5)
    fig.update_yaxes(range=[0, top], tickvals=list(range(step, int(top) + 1, step)), row=4, col=1)
    fig.update_yaxes(gridcolor="#E3E8EE", zeroline=False, tickfont=dict(size=12))
    fig.update_xaxes(range=[t.iloc[0] - pd.Timedelta(minutes=30), t.iloc[-1] + pd.Timedelta(minutes=30)],
                     dtick=(6 if long_range else 3) * 3600 * 1000, tickformat="%-I %p", gridcolor="#E3E8EE",
                     showticklabels=True, tickangle=0, tickfont=dict(size=11))
    for d in sorted(df.time.dt.normalize().unique()):  # day names under the last chart
        if d + pd.Timedelta(hours=20) < t.iloc[0]:     # too little of that day shown to label it
            continue
        fig.add_annotation(x=max(d, t.iloc[0] - pd.Timedelta(minutes=30)), y=-0.045, name="day", xref="x", yref="paper", xanchor="left", showarrow=False,
                           text=f"<b>{pd.Timestamp(d):%A %-d %b}</b>", font=dict(size=13, color=NAVY))
    for a in fig.layout.annotations:
        if a.text in ("Temperature (°C)", "Wind speed (m/s)", "Cloud cover (%)", "Precipitation (mm)"):
            a.update(x=0, xanchor="left", font=dict(size=16, color=NAVY), yshift=8)
    fig.layout.annotations[0].update(yshift=44)  # room for the weather symbols
    fig.update_layout(height=980, margin=dict(l=40, r=16, t=86, b=64), showlegend=False,
                      plot_bgcolor="#fff", paper_bgcolor="#fff", bargap=0.15,
                      font=dict(family=FONT, color=NAVY), hovermode="x unified",
                      hoverlabel=dict(font=dict(family=FONT)), dragmode=False)
    fig.update_xaxes(fixedrange=True)
    fig.update_yaxes(fixedrange=True)
    return fig.to_html(full_html=False, include_plotlyjs="cdn",
                       config=dict(displayModeBar=False, responsive=True, scrollZoom=False))


def chart_window(df, today):
    """Today from midnight to the end of the day after tomorrow (CHART_DAYS days, Bolivia time).

    Starts later only if the forecast does (the 06z run begins at 2 AM local time).
    """
    start = today.normalize()
    end = start + pd.Timedelta(days=CHART_DAYS) - pd.Timedelta(hours=1)
    return df[(df.time >= start) & (df.time <= end)].reset_index(drop=True)


# ---------- page ----------
def build(df, source, out_site, city):
    """Write the page out_site from an hourly DataFrame (columns as in the module docstring).

    source: short text naming where the forecast comes from, shown on the page.
    city: entry from etc/cities.yml; its name and altitude (m) are shown on the page.
    """
    df = df.copy()
    df["kind"] = [icon_kind(c, p, t.hour) for c, p, t in zip(df.cloud_pct, df.precip_mm, df.time)]

    # The page picks the current hour itself (Bolivia time) with JavaScript, so it
    # stays up to date. Python only passes the data and the icons.
    bolivia_now = datetime.now(timezone(timedelta(hours=-4))).replace(tzinfo=None, minute=0, second=0, microsecond=0)
    now = min(max(pd.Timestamp(bolivia_now), df.time.iloc[0]), df.time.iloc[-1])
    chart_df = chart_window(df, pd.Timestamp(bolivia_now))
    rows = [dict(time=t.strftime("%Y-%m-%dT%H:%M"), temp=round(float(tc)), tc=round(float(tc), 1), rh=int(rh), cloud=int(cl),
                 mm=float(mm), ws=round(float(ws), 1), kind=k)
            for t, tc, rh, cl, mm, ws, k in zip(df.time, df.temperature_c, df.rh_pct, df.cloud_pct, df.precip_mm,
                                                df.wind_speed, df.kind)]
    icons = {k: icon_svg(k) for k in ["sun", "moon", "cloud", "partly-day", "partly-night", "rain"]}
    # Rain warning levels, lowest first (etc/cities.yml precip_warnings: h1 = mm in 1 h, h24 = mm in 24 h)
    levels = (OmegaConf.to_container(city.precip_warnings) if city.get("precip_warnings")
              else [dict(level="Yellow", h1=HEAVY_RAIN_MM, h24=None)])
    for lv in levels:
        lv["color"] = WARN_COLORS[lv["level"]]
    # Wind warning levels, lowest first (etc/cities.yml wind_warnings: ws = m/s); none if not set
    wind_levels = OmegaConf.to_container(city.wind_warnings) if city.get("wind_warnings") else []
    for lv in wind_levels:
        lv["color"] = WARN_COLORS[lv["level"]]
    # Temperature warning levels, lowest first (etc/cities.yml temp_warnings: max/min = °C); none if not set
    temp_levels = OmegaConf.to_container(city.temp_warnings) if city.get("temp_warnings") else []
    for lv in temp_levels:
        lv["color"] = WARN_COLORS[lv["level"]]
    page = Template((TEMPLATE).read_text()).substitute(
        logo=base64.b64encode(LOGO.read_bytes()).decode(),
        city=city.name,
        altitude=f"{city.altitude:,}",
        data=json.dumps(dict(city=city.name, rows=rows, icons=icons, slots=SLOT_HOURS, warnings=levels,
                               wind_warnings=wind_levels, temp_warnings=temp_levels, chart_hours=len(chart_df))),
        chart=make_chart(chart_df, now),
        script=(HERE / "page.js").read_text(),
        period=f"{df.time.iloc[0]:%-d %b} to {df.time.iloc[-1]:%-d %b %Y}",
        source=source,
    )
    out_site.write_text(page)
    print(f"Wrote {out_site} ({len(page) / 1024:.0f} KB)")
    return out_site


def main():
    df = pd.read_csv(SAMPLE_DATA, parse_dates=["time"])
    # The sample dates are fixed: move them so the first day is today (Bolivia time)
    today = pd.Timestamp(datetime.now(timezone(timedelta(hours=-4))).date())
    df["time"] += today - df.time.iloc[0].normalize()
    city = OmegaConf.load(CITIES).cochabamba     # the sample data is for Cochabamba
    build(df, source="sample data generated in Python", out_site=OUT, city=city)


if __name__ == "__main__":
    main()
