// Shows the forecast for the current hour in Bolivia (UTC-4).
// Runs on load and checks every minute, so the page stays right while it is open.
{
  const LABELS = { "sun": "Clear", "moon": "Clear", "partly-day": "Partly cloudy",
                   "partly-night": "Partly cloudy", "cloud": "Cloudy", "rain": "Showers" };
  const DAYS = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"];
  const MONTHS = ["January", "February", "March", "April", "May", "June", "July",
                  "August", "September", "October", "November", "December"];
  const rows = DATA.rows;
  // Rain in the 24 hours ending at each hour (fewer hours at the start of the forecast)
  const sum24 = rows.map((_, i) => rows.slice(Math.max(0, i - 23), i + 1).reduce((s, r) => s + r.mm, 0));
  const pad = n => String(n).padStart(2, "0");
  const icon = (kind, size) => DATA.icons[kind].replace('width="48" height="48"', `width="${size}" height="${size}"`);
  const hourLabel = time => { const h = +time.slice(11, 13); return `${h % 12 || 12} ${h < 12 ? "AM" : "PM"}`; };
  const dayName = time => { const d = new Date(time + ":00Z"); return `${DAYS[d.getUTCDay()]} ${d.getUTCDate()} ${MONTHS[d.getUTCMonth()]}`; };

  // Current hour in Bolivia as "YYYY-MM-DDTHH:00", whatever the viewer's own time zone is
  const boliviaHour = () => {
    const d = new Date(Date.now() - 4 * 3600 * 1000);
    return `${d.getUTCFullYear()}-${pad(d.getUTCMonth() + 1)}-${pad(d.getUTCDate())}T${pad(d.getUTCHours())}:00`;
  };

  let shown = "";
  const update = () => {
    const nowKey = boliviaHour();
    // Use the matching hour; outside the data range, use the first or last hour
    const key = nowKey < rows[0].time ? rows[0].time : nowKey > rows.at(-1).time ? rows.at(-1).time : nowKey;
    if (key === shown) return;
    shown = key;
    const cur = rows.find(r => r.time === key) || rows[0];
    const day = cur.time.slice(0, 10);

    document.getElementById("day").textContent = dayName(cur.time);
    document.getElementById("now").innerHTML = `${icon(cur.kind, 150)}
      <div><p class="at">At ${hourLabel(cur.time)}</p><p class="big">${cur.temp}°</p>
      <ul><li>${LABELS[cur.kind]}</li><li>Relative humidity <b>${cur.rh}%</b></li>
      <li>Cloud cover <b>${cur.cloud}%</b></li><li>Precipitation <b>${cur.mm} mm</b></li></ul></div>`;

    document.getElementById("slots").innerHTML = DATA.slots.map(h => {
      const r = rows.find(x => x.time === `${day}T${pad(h)}:00`);
      if (!r) return `<div class="slot"><h3>${hourLabel(`${day}T${pad(h)}`)}</h3><p>No data</p></div>`;
      return `<div class="slot"><h3>${hourLabel(r.time)}</h3>${icon(r.kind, 44)}
        <p class="t">${r.temp}°</p><p class="rh">${r.rh}% RH</p><p class="mm"><b>${r.mm}</b> mm</p></div>`;
    }).join("");

    // Rain warning: the highest level reached from now on, by rain in 1 hour or in the
    // 24 hours ending at that hour; shows the first hour that level is reached
    let warn = null;
    rows.forEach((r, i) => {
      if (r.time < key) return;
      DATA.warnings.forEach((lv, n) => {
        const by1 = r.mm >= lv.h1, by24 = lv.h24 != null && sum24[i] >= lv.h24;
        if ((by1 || by24) && (!warn || n > warn.n))
          warn = { n, lv, r, text: by1 ? `${r.mm} mm in 1 h` : `${sum24[i].toFixed(1)} mm in 24 h` };
      });
    });
    // Wind warning: the highest level reached from now on; shows the first hour that level is reached
    let wind = null;
    rows.forEach(r => {
      if (r.time < key) return;
      DATA.wind_warnings.forEach((lv, n) => {
        if (r.ws >= lv.ws && (!wind || n > wind.n)) wind = { n, lv, r };
      });
    });
    // Heat and cold warnings: the highest level reached from now on; each shows the first hour that
    // level is reached. Uses tc (one decimal), not the whole degrees shown on the page
    let heat = null, cold = null;
    rows.forEach(r => {
      if (r.time < key) return;
      DATA.temp_warnings.forEach((lv, n) => {
        if (r.tc >= lv.max && (!heat || n > heat.n)) heat = { n, lv, r };
        if (r.tc <= lv.min && (!cold || n > cold.n)) cold = { n, lv, r };
      });
    });
    const when = r => `${dayName(r.time).split(" ")[0].slice(0, 3)} ${hourLabel(r.time)}`;
    const box = (lv, title) => `<div class="warn"><span class="dot" style="background:${lv.color}">!</span><div><b>${lv.level} warning</b><small>${title}</small></div></div>`;
    const boxes = [];
    if (warn) boxes.push(box(warn.lv, `Heavy rain ${when(warn.r)}, ${warn.text}`));
    if (wind) boxes.push(box(wind.lv, `Strong wind ${when(wind.r)}, ${wind.r.ws} m/s`));
    if (heat) boxes.push(box(heat.lv, `High temperature ${when(heat.r)}, ${heat.r.tc} °C`));
    if (cold) boxes.push(box(cold.lv, `Low temperature ${when(cold.r)}, ${cold.r.tc} °C`));
    document.getElementById("warn").innerHTML = boxes.length
      ? boxes.join("")
      : `<div class="warn ok"><span class="dot">✓</span><div><b>No warnings</b><small>${DATA.city}</small></div></div>`;

    const stale = document.getElementById("stale");  // optional: the note may be left out of the page
    if (stale) stale.textContent = key === nowKey ? ""
      : "The current time is outside the forecast period, so the nearest forecast hour is shown.";
  };

  // Move the yellow "now" line in the charts to the current Bolivia time (to the minute),
  // kept inside the visible chart range
  const moveNow = () => {
    const g = document.querySelector(".charts .plotly-graph-div");
    if (!g || !window.Plotly || !g.layout || !g.layout.xaxis) return;
    const ms = s => new Date(String(s).replace(" ", "T") + "Z").getTime();  // Bolivia wall time as UTC ms
    const [lo, hi] = (g.layout.xaxis.range || []).map(ms);
    let t = Date.now() - 4 * 3600 * 1000;
    if (lo && hi) t = Math.min(Math.max(t, lo), hi);
    const d = new Date(t);
    const x = `${d.getUTCFullYear()}-${pad(d.getUTCMonth() + 1)}-${pad(d.getUTCDate())} ${pad(d.getUTCHours())}:${pad(d.getUTCMinutes())}`;
    const u = {};
    (g.layout.shapes || []).forEach((s, i) => { if (s.name === "now") { u[`shapes[${i}].x0`] = x; u[`shapes[${i}].x1`] = x; } });
    (g.layout.annotations || []).forEach((a, i) => { if (a.name === "now") u[`annotations[${i}].x`] = x; });
    if (Object.keys(u).length) Plotly.relayout(g, u);
  };

  // Each step runs on its own, so an error in one never stops the other or the timer
  const tick = () => {
    try { update(); } catch (e) { console.error(e); }
    try { moveNow(); } catch (e) { console.error(e); }
  };
  tick();
  window.addEventListener("load", () => { shown = ""; tick(); });
  setInterval(tick, 60 * 1000);
}
