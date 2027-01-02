(() => {
  "use strict";
  const $ = (id) => document.getElementById(id),
    DAY = 86400000,
    now = Date.now();
  const pages = { discover: "Discover", trips: "My trips", explore: "Explore", history: "History" };
  const esc = (v = "") =>
    String(v ?? "").replace(
      /[&<>"']/g,
      (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c],
    );
  const iso = (ms) => new Date(ms).toISOString().slice(0, 10);
  const today = iso(now + 28800000);
  const date = (s, year = false) =>
    s
      ? new Date(s).toLocaleDateString("en-GB", {
          day: "numeric",
          month: "short",
          year: year ? "numeric" : undefined,
          timeZone: "UTC",
        })
      : "";
  const stamp = (s) =>
    s
      ? new Date(s).toLocaleString("en-SG", {
          day: "numeric",
          month: "short",
          year: "numeric",
          hour: "2-digit",
          minute: "2-digit",
          hour12: false,
          timeZone: "Asia/Singapore",
        }) + " SGT"
      : "No successful scan";
  const cash = (n) => "S$" + (+n).toLocaleString("en-SG", { maximumFractionDigits: 2 });
  const code = (a) => DATA.names[a] || a;
  const route = (f) => f.dest + (f.trip === "multi" ? " → " + f.back : "");
  const city = (f) => code(f.dest) + (f.trip === "multi" ? " / " + code(f.back) : "");
  const kind = (f) => ({ ow: "One way", rt: "Return", multi: "Open jaw" })[f.trip];
  const dates = (f) =>
    date(f.depart, f.depart.slice(0, 4) !== (f.ret || today).slice(0, 4)) +
    (f.ret ? " – " + date(f.ret, true) : "");
  const stop = (f) => (!f.stops ? "Nonstop" : f.stops + (f.stops === 1 ? " stop" : " stops"));
  const time = (n) => (n ? Math.floor(n / 60) + "h " + (n % 60) + "m" : "");
  const unique = (a) => Array.from(new Set(a));
  const codes = (str) =>
    unique(
      str
        .toUpperCase()
        .split(/[,\s]+/)
        .filter(Boolean),
    );
  const prefix = "flightbook.v3.";
  function read(k, d) {
    try {
      return JSON.parse(localStorage.getItem(prefix + k)) ?? d;
    } catch {
      return d;
    }
  }
  function warn(s) {
    $("notice").textContent = s;
  }
  function save(k, v) {
    try {
      localStorage.setItem(prefix + k, JSON.stringify(v));
    } catch {
      warn("Browser storage is unavailable. Your changes will only last for this visit.");
    }
  }
  const defaults = {
    homeLag: 1,
    blocked: [],
    favorites: [],
    buffer: 0,
    weights: [30, 25, 20, 15, 10],
    extra: [],
    budget: 0,
  };
  let prefs = { ...defaults, ...read("prefs", {}) },
    local = read("trips", []),
    owner = read("owner", null);
  let current = Object.hasOwn(pages, location.hash.slice(1)) ? location.hash.slice(1) : "discover";
  let vault = null,
    archive = [],
    index,
    live = [],
    selected = null;
  let filters = {},
    hist = {},
    count = 18,
    rowsCount = 15;
  function options() {
    return { ...prefs, holidays: unique([...DATA.holidays, ...prefs.extra]) };
  }
  function link(f, p) {
    return `<a class="btn" href="${esc(Planner.link(f, p))}" target="_blank" rel="noopener noreferrer">Check fare ↗</a>`;
  }
  function button(label, action, value = "", style = "alt") {
    return `<button class="${style}" data-action="${action}" data-value="${esc(value)}">${esc(label)}</button>`;
  }
  function heading(k, title, sub) {
    return `<div class="heading"><div class="eyebrow">${esc(k)}</div><h1>${esc(title)}</h1><p>${esc(sub)}</p></div>`;
  }
  function section(title, sub = "", right = "") {
    return `<div class="section"><div><h2>${esc(title)}</h2>${sub ? `<p>${esc(sub)}</p>` : ""}</div>${right}</div>`;
  }
  function empty(title, sub, action = "") {
    return `<div class="empty"><h3>${esc(title)}</h3><p>${esc(sub)}</p>${action}</div>`;
  }
  function field(name, label, value = "", type = "text", extra = "", wide = false) {
    return `<label class="${wide ? "wide" : ""}">${esc(label)}<input type="${type}" name="${name}" value="${esc(value)}" ${extra}></label>`;
  }
  function select(name, label, opts, v, wide = false) {
    return `<label class="${wide ? "wide" : ""}">${esc(label)}<select name="${name}">${opts.map(([id, l]) => `<option value="${esc(id)}" ${String(id) === String(v) ? "selected" : ""}>${esc(l)}</option>`).join("")}</select></label>`;
  }
  function check(name, label, v) {
    return `<label class="check wide"><input type="checkbox" name="${name}" ${v ? "checked" : ""}>${esc(label)}</label>`;
  }
  function identity(f) {
    return [f.dest, f.back, f.trip, f.party, f.bags || 0].join("|");
  }
  function exact(f) {
    return [identity(f), f.depart, f.ret].join("|");
  }
  function shareRoute(f) {
    return archive.filter((o) => identity(o) === identity(f));
  }
  function assess(f, t) {
    return Rank.assess(f, index, { ...options(), budget: t?.budget || prefs.budget });
  }
  function newest(a, b) {
    return Date.parse(b.at) - Date.parse(a.at);
  }
  function best(a, b) {
    return (b.r.score ?? -1) - (a.r.score ?? -1) || a.f.price - b.f.price;
  }
  function rate(fares, t) {
    return fares
      .map((f) => ({ f, r: assess(f, t) }))
      .filter((x) => !x.r.blocked)
      .sort(best);
  }
  function currentFares() {
    return [...DATA.fares, ...(vault?.fares || [])].filter(
      (f) => f.depart > today && Date.parse(f.at) >= now - DATA.days * DAY,
    );
  }
  const art = `<svg class="art" viewBox="0 0 475 270" preserveAspectRatio="xMaxYMax meet" aria-hidden="true">
<circle cx="313" cy="126" r="85" fill="#f8cb82"/><path d="M-5 235Q153 32 378 64" fill="none" stroke="#d8e7c4" stroke-width="1.6" stroke-dasharray="5 7"/>
<path d="m365 57 20-1-16-24 9 1 26 24 24 1q17 4 0 9h-24l-26 24-9 1 16-25-20-1-9 7-5-1 7-10-7-12 6 1Z" fill="#f5f8ee" transform="rotate(-12 395 60)"/>
<path d="m0 248 124-70 25 7 50-36 20 9 67-37 18 10 77-35 54 29 40-18v163H0" fill="#48847a"/>
<path d="m0 270 146-66 60-12 76 2 69-27 46-6 78-41v150" fill="#28665e"/>
<path fill="#174a49" d="M90 270v-28h22v-17h23v-28h13v-15h9v32h21v-45h17v-21h7v-9h3v-24h2v24h6v10h6v67h12v-40h17v-12h9v29h15v-66h6v-7h5V97h3v23h7v7h6v88h11v-28h13v-14h14v-28h2v28h10v13h15v-52l19-7v84h13v-27h16v9h11v-30h20v38h15v-24h27v93Z"/>
<path stroke="#76a590" stroke-width="2" stroke-dasharray="3 7" d="M282 139v59m8-59v59m-88-37v52m8-52v52m163-65v62m6-62v62"/>
<path fill="#103c40" d="M0 270q101-18 178-22 108-38 190-21 70 10 115-4v47Z"/><path fill="none" stroke="#8cb2a1" d="M325 270q62-34 150-23M197 270q144-31 278-13"/></svg>`;
  function hero(label, title, description, action = "") {
    return `<div class="hero">${art}<div class="eyebrow">${esc(label)}</div><h1>${esc(title)}</h1><p>${esc(description)}</p>${action}</div>`;
  }
  function health() {
    const h = DATA.health || {},
      late = !h.last_attempt || now - Date.parse(h.last_attempt) > 16 * 3600000;
    const why =
      {
        verification: "Google requested verification",
        rate_limit: "Source rate limit",
        consecutive_errors: "Repeated search errors",
        time_budget: "Scan time reached",
      }[h.stopped] || "";
    return `<div class="health ${h.status === "Healthy" && !late ? "" : "warn"}"><b>${esc(late ? "Scan overdue" : h.status || "Awaiting scan")}</b> <span>${esc(why || "Last scan")} · ${h.completed || 0}/${h.planned || 0} answered · ${stamp(h.last_attempt)}</span> <a href="#status" data-action="status">Scan details</a></div>`;
  }
  function modal(title, body) {
    const d = $("dialog");
    d.innerHTML = `<div class="row"><h2 id="modalTitle">${esc(title)}</h2><button class="ghost close" data-action="close" aria-label="Close">×</button></div>${body}`;
    if (!d.open) d.showModal();
    d.scrollTop = 0;
  }
  function backupStatus(b) {
    if (!b) return "";
    const count = (n, label) =>
      `${Number.isSafeInteger(n) && n >= 0 ? n : "–"} ${label}${n === 1 ? "" : "s"}`;
    return `<h3>WhentoFly backup</h3>
 <p>${count(b.requests, "request")} · ${count(b.fresh, "fresh offer")} · ${count(b.cached, "cached offer")} withheld · ${count(b.filtered, "offer")} filtered · ${count(b.errors, "error")}</p>
 <p>${b.limited === 1 ? "Backup stopped at a usage limit. " : ""}Telegram accepted ${count(b.sent, "backup alert")}. These results do not change Google coverage or scan health. Backup prices and booking links stay private.</p>`;
  }
  function status() {
    const h = DATA.health || {};
    modal(
      "Scan details",
      `<p>Last healthy scan · ${stamp(h.last_success)}<br>Last fare in a scheduled scan · ${stamp(h.last_fare)}</p>
 <p>${h.found || 0} priced · ${h.no_match || 0} unavailable · ${h.filtered || 0} filtered · ${h.errors || 0} failed · ${h.skipped || 0} skipped</p>
 <p>${esc(
   Object.entries(h.issues || {})
     .map(([name, n]) => name.replaceAll("_", " ") + " × " + n)
     .join(", "),
 )}</p>
 <p>Scans are scheduled for 00:17, 08:17 and 16:17 Singapore time. A verification challenge stops Google searches. Older quotes remain visible for up to ${DATA.days} days unless a newer check fails or withdraws them.</p>
 ${backupStatus(h.backup)}
 ${
   DATA.pending.length
     ? "<h3>Failed rechecks</h3>" +
       DATA.pending
         .slice(0, 10)
         .map((f) => `<div class="route"><div>${esc(city(f))}<p>${dates(f)}</p></div>${link(f)}</div>`)
         .join("")
     : ""
 }
 <p>Published ${stamp(DATA.built)} · <a href="https://github.com/nchh18/flight-tracker/actions" target="_blank" rel="noreferrer">Run history ↗</a></p>`,
    );
  }
  function card({ f, r }, t) {
    const prior = archive.find((o) => exact(o) === exact(f) && Date.parse(o.at) < Date.parse(f.at));
    const delta = prior ? f.price - prior.price : null;
    const reached = (t?.budget || prefs.budget || f.target) >= f.price;
    const id = live.indexOf(f);
    const score = r.score === null ? "Unranked" : r.score + "/100";
    return `<article class="card"><div class="row"><div class="title"><span class="code">${esc(route(f))} · ${kind(f)}</span><h3>${esc(city(f))}</h3></div><span class="pill ${r.percentile == null ? "neutral" : ""}">${score} fit</span></div>
 <div><b>${dates(f)}</b><p class="small">${esc(f.airlines)} · ${stop(f)}${f.duration ? " · " + time(f.duration) : ""}</p></div>
 <div class="facts">${r.leave != null ? `<span>${r.nights} nights</span><span>${r.leave} leave days</span>` : ""}${reached ? '<span class="accent">Within target</span>' : ""}${r.percentile != null ? `<span>${r.tier}</span>` : ""}</div>
 <div><div class="price-row"><div><div class="price">${cash(f.price)}</div><small>${f.party > 1 ? cash(f.total) + " for " + f.party : "1 adult"}</small></div>${prior ? `<b class="${delta < 0 ? "accent" : ""}">${delta === 0 ? "Unchanged" : (delta < 0 ? "↓ " : "↑ ") + cash(Math.abs(delta))}</b>` : ""}</div>
 <small>Seen ${stamp(f.at)}${prior && (prior.airlines !== f.airlines || prior.stops !== f.stops) ? " · Itinerary changed" : ""}</small></div>
 <div class="actions">${link(f, t)}${button("Details", "details", id)}${button("History", "plot", id, "ghost")}</div></article>`;
  }
  function cards(rows, t) {
    return `<div class="cards">${rows.map((x) => card(x, t)).join("")}</div>`;
  }
  function detail(f) {
    const r = assess(f),
      rows = shareRoute(f)
        .filter((x) => exact(f) === exact(x))
        .sort(newest);
    const previous = rows.find((o) => Date.parse(o.at) < Date.parse(f.at));
    modal(
      city(f),
      `<div class="eyebrow">${kind(f)} · ${esc(route(f))}</div>
 <p>${dates(f)} · ${esc(f.airlines)} · ${stop(f)}${f.via?.length ? " via " + esc(f.via.join(", ")) : ""}</p>
 <div class="price">${cash(f.price)} per adult</div>
 <p>${f.total ? cash(f.total) + " quoted for " + f.party + " adults. " : ""}Confirm the final total, baggage and return details on Google Flights. Airline and duration details cover the outbound only.</p>
 ${f.takeoff ? `<p>Local times · ${esc(f.takeoff.replace("T", " "))} → ${esc((f.landing || "").replace("T", " "))} · ${time(f.duration)}</p>` : ""}
 ${previous ? `<p>Previous quote for these dates · ${cash(previous.price)} on ${stamp(previous.at)} · ${esc(previous.airlines)}, ${stop(previous)}</p>` : ""}
 <h3>${r.score === null ? "No score" : r.score + "/100 fit"} · ${r.tier}</h3>
 <p>${r.percentile == null ? "Too little history to rate the price." : `Price percentile ${r.percentile} · typical ${cash(r.median)}. Lower percentiles indicate cheaper fares.`} ${r.n} comparable dates. ${esc(r.basis)}.</p>
 <div class="facts">${Object.entries(r.factors)
   .map(([k, v]) => `<span>${k} · ${v ?? "–"}</span>`)
   .join("")}</div>
 <p>Fit uses the available factors and your weights. Missing measures are left out. The score compares observed fares.</p>
 <div class="actions">${link(f)}${button("Save these dates", "pin", live.indexOf(f))}</div>`,
    );
  }
  function discover() {
    const rated = rate(live),
      seen = new Set(),
      top = rated
        .filter(({ f }) => {
          if (seen.has(f.dest)) return false;
          seen.add(f.dest);
          return true;
        })
        .slice(0, 6);
    const watchCount = (owner?.trips || []).length + local.length;
    return (
      hero(
        "SIN   /   Singapore Changi",
        "Where to next?",
        `${rated.length} recent fares across ${seen.size} destinations. Ranked for your budget, travel time and leave.`,
        button(watchCount ? "View my trips" : "Plan a trip", watchCount ? "trips" : "new", "", ""),
      ) +
      health() +
      section(
        "Top picks",
        "Prices per adult, including both flights for returns.",
        button("All fares →", "explore"),
      ) +
      (top.length
        ? cards(top)
        : empty(
            "No recent matches",
            "You can still compare dates and open a search for your trip.",
            button("Plan a trip", "new"),
          )) +
      `<details><summary>How the ranking works</summary><p>Fit weighs historical price, leave efficiency, budget, stops and duration, and preferred airports. A price rating needs 15 earlier comparable departure and return combinations. A high fit score alone does not mean a fare is unusually cheap. Edit your weights in Preferences.</p></details>`
    );
  }

  function tripList() {
    return [...(owner?.trips || []), ...local];
  }
  function tripView() {
    const all = tripList(),
      synced = owner?.trips.length || 0;
    if (!all.length)
      return (
        hero(
          "Personal watchlist",
          "My trips",
          "Save exact dates or search a flexible window from Singapore.",
          button("Add a trip", "new", "", ""),
        ) +
        health() +
        section("Plan your first trip") +
        empty(
          "Start with a destination",
          "Choose a date range, length, airports and target price. You can use a different airport on the way home.",
          button("Create trip", "new"),
        )
      );
    const i = Math.min(selected || 0, all.length - 1),
      t = all[i],
      isSynced = i < synced;
    const hits = rate(
      live.filter((f) => Planner.matches(f, t, options())),
      t,
    );
    const ideas = Planner.suggest(t, options(), today, 8),
      logs = (vault?.checks || []).filter((c) => c.watch === i && c.status !== "skipped");
    const focus = t.airports.slice(0, 5).map(code).join(" · ");
    const statusLine = logs.length
      ? `Last check · ${stamp(logs.at(-1).checked_at)} · ${logs.length} searches · ${logs.filter((c) => c.status === "priced").length} priced`
      : "Awaiting the first scheduled check";
    const long = t.end !== t.start,
      n = t.min === t.max ? t.min : t.min + "–" + t.max;
    const multi = t.openJaw && t.airports.length > 1;
    return (
      `<div class="row" style="margin-bottom:15px"><div class="actions">${all.map((o, j) => button(o.name, "trip", j, j === i ? "" : "alt")).join("")}</div>${button("+ Trip", "new", "", "ghost")}</div>` +
      hero(
        isSynced ? (vault ? "Private · Scheduled" : "Private · Saved") : "This browser · Saved trip",
        t.name,
        `Depart ${date(t.start, !long || t.start.slice(0, 4) !== t.end.slice(0, 4))}${long ? " – " + date(t.end, true) : ""} · ${t.type === "ow" ? "One way" : n + " nights"} · ${t.party} adult${t.party > 1 ? "s" : ""}`,
        button(isSynced ? "Customise a copy" : "Edit trip", "edit", i, ""),
      ) +
      health() +
      section(
        "Your watch",
        isSynced
          ? vault
            ? statusLine
            : "The private schedule could not be refreshed."
          : "Saved here. Use Schedule to enable background checks.",
        isSynced ? button("Disconnect", "unlink") : button("Remove", "remove", i),
      ) +
      `<div class="panel"><div class="row"><div><div class="eyebrow">${t.budget ? "Target · " + cash(t.budget) + " per adult" : "No price ceiling"}</div><div class="price">${t.budget ? cash(t.budget * t.party) + " total" : "Any fare"}</div></div><span class="pill">${multi ? "Return + open jaw" : t.type === "ow" ? "One way" : "Return"}</span></div>
 <p>${esc(focus)}${t.airports.length > 5 ? " + " + (t.airports.length - 5) + " more" : ""}</p>
 <details><summary>Airports and travel rules</summary><p>${esc(t.airports.map((a) => code(a) + " (" + a + ")").join(" · "))}</p>
 <p>${t.maxStops < 0 ? "Any stops" : t.maxStops === 0 ? "Nonstop" : "Up to " + t.maxStops + " stops"} · ${t.bags ? t.bags + " checked bags requested" : "No bag filter"} · ${esc(t.airline || "Eligible airlines")}${t.returnBy ? " · Home by " + date(t.returnBy, true) : ""}. Separate tickets are hidden. Verify the return carrier and baggage. Ground transfers between cities are extra.</p>
 ${isSynced ? "<p>Priority slots rotate through routes and dates. The return flight must be within 355 days. New lows and target hits can trigger a Telegram alert.</p>" : ""}
 </details></div>` +
      section(
        "Matching fares",
        `${hits.length} recent matches for ${t.party} adult${t.party > 1 ? "s" : ""}.`,
      ) +
      (hits.length
        ? cards(hits.slice(0, 9), t)
        : empty(
            "No confirmed fare yet",
            "The trip is still saved. Dates below can be checked directly as seats become available.",
          )) +
      section(
        "Dates to try",
        "Lowest estimated leave first, with a mix of gateways. These are searches without confirmed prices.",
      ) +
      `<div class="panel"><p class="small">${prefs.homeLag ? "Assumes arrival home the day after the return flight." : "Assumes arrival home on the return flight date."} Leave follows Monday to Friday and Singapore’s 2027 holidays. Add other days off in Preferences.</p>
 <div class="routes">${ideas.map((f) => `<div class="route"><div><b>${esc(city(f))}</b><p>${dates(f)}</p><p>${esc(route(f))} · ${f.ret ? f.nights + " nights · " + f.leave + " leave days" : "One way"}</p></div>${link(f, t)}</div>`).join("") || "<p>No available dates. Check the trip window and blocked dates.</p>"}</div></div>
 <div class="section"><p>Local edits stay on this browser until you update the private schedule.</p>${button("Schedule", "schedule")}</div>`
    );
  }
  function tripEditor(i, f) {
    const t = Number.isInteger(i)
      ? tripList()[i]
      : f
        ? {
            name: city(f),
            airports: unique([f.dest, f.back].filter(Boolean)),
            start: f.depart,
            end: f.depart,
            min: Math.max(1, (Date.parse(f.ret) - Date.parse(f.depart)) / DAY) || 1,
            max: (Date.parse(f.ret) - Date.parse(f.depart)) / DAY || 1,
            party: f.party,
            openJaw: f.trip === "multi",
            budget: Math.round(f.price),
            type: f.trip === "ow" ? "ow" : "rt",
          }
        : {};
    const editIndex = i - (owner?.trips.length || 0);
    modal(
      editIndex >= 0 ? "Edit saved trip" : "Save a trip",
      `<p>Enter airports in order of preference. For exact dates use the same first and last departure and a fixed number of nights.</p>
 <form id="tripForm" data-edit="${editIndex}" class="edit">
 ${field("name", "Trip name", t.name, "text", 'required maxlength="70" placeholder="My next trip"', true)}
 ${field("airports", "Airport codes, separated by commas", t.airports?.join(", "), "text", 'required maxlength="250" list="codes" placeholder="HND, NRT, KIX"', true)}
 <datalist id="codes">${Object.keys(DATA.names)
   .filter((a) => a !== "SIN")
   .map((a) => `<option value="${esc(a)}">${esc(code(a))}</option>`)
   .join("")}</datalist>
 ${select(
   "type",
   "Ticket",
   [
     ["rt", "Return"],
     ["ow", "One way"],
   ],
   t.type || "rt",
 )}
 ${field("party", "Adults", t.party || 1, "number", 'min="1" max="9" required')}
 ${field("start", "First departure", t.start, "date", "required")}
 ${field("end", "Last departure", t.end, "date", 'placeholder="Same date"')}
 ${field("min", "Min nights", t.min ?? 7, "number", 'min="1" max="120" required')}
 ${field("max", "Max nights", t.max ?? 10, "number", 'min="1" max="120" required')}
 ${field("returnBy", "Home by (optional)", t.returnBy, "date")}
 ${field("budget", "Target S$ per adult", t.budget, "number", 'min="0" max="100000"')}
 ${select(
   "maxStops",
   "Maximum stops",
   [
     [-1, "Any"],
     [0, "Nonstop"],
     [1, "1 stop"],
     [2, "2 stops"],
   ],
   t.maxStops ?? -1,
 )}
 ${field("bags", "Checked bags", t.bags || 0, "number", 'min="0" max="9" required')}
 ${field("airline", "Outbound airline (optional)", t.airline, "text", 'maxlength="80"', true)}
 ${check("openJaw", "Allow a different return airport", t.openJaw)}
 <p class="wide">This saves the trip on this device. For Telegram alerts use Schedule after saving. One-way watches are local only.</p>
 <div class="wide" role="alert"></div><button class="wide">Save trip</button></form>`,
    );
  }
  function prefEditor() {
    modal(
      "Your preferences",
      `<p>Changes affect your rankings and date suggestions on this browser.</p><form id="prefForm" class="edit">
 ${field("favorites", "Favourite airports", prefs.favorites.join(", "), "text", 'placeholder="ICN, KIX"', true)}
 ${field("budget", "Budget S$ per adult", prefs.budget || "", "number", 'min="0" placeholder="Route target"')}
 ${select(
   "homeLag",
   "Return arrival",
   [
     [0, "Same day"],
     [1, "Next day"],
   ],
   prefs.homeLag,
 )}
 ${field("extra", "Other days off, YYYY-MM-DD", prefs.extra.join(", "), "text", 'placeholder="Separate dates with commas"', true)}
 <label class="wide">Exams, projects and other blocked dates<textarea name="blocked" rows="3" placeholder="YYYY-MM-DD to YYYY-MM-DD, one range per line">${esc(prefs.blocked.map((b) => b.start + " to " + b.end).join("\n"))}</textarea></label>
 ${field("blockStart", "Block from", "", "date")}
 ${field("blockEnd", "Block until", "", "date")}
 <div class="wide actions">${button("Add blocked dates", "block")}</div>
 <p class="wide">Add exams and deadlines here. You can change or remove any line before saving.</p>
 ${field("buffer", "Study days before each block", prefs.buffer, "number", 'min="0" max="90"', true)}
 <h3 class="wide">Ranking weights</h3>
 ${["Price history", "Leave efficiency", "Budget", "Convenience", "Favourite airports"].map((l, i) => field("w" + i, l, prefs.weights[i], "number", 'min="0" max="100" required')).join("")}
 <p class="wide">Use 0 to ignore a factor. Available weights are rescaled to 100.</p>
 <div class="wide" role="alert"></div><button class="wide">Apply preferences</button></form>`,
    );
  }
  function validDay(s) {
    return /^\d{4}-\d{2}-\d{2}$/.test(s) && Number.isFinite(Date.parse(s)) && iso(Date.parse(s)) === s;
  }
  function schedule() {
    const config = owner || {
      key:
        read("newKey", "") ||
        btoa(String.fromCharCode(...crypto.getRandomValues(new Uint8Array(32))))
          .replaceAll("+", "-")
          .replaceAll("/", "_")
          .slice(0, 43),
    };
    const { homeLag, holidays, blocked, buffer, favorites, weights } = options();
    const choice = tripList()
      .filter((t) => t.type !== "ow")
      .map(({ type, ...t }) => t);
    modal(
      "Private schedule",
      `<p>Scheduled trips are checked by GitHub Actions. Local changes need to be saved to the repository’s private <b>TRACKER_TRIPS</b> Actions secret. Keep this value private. It includes your watch key.</p>
 <p>Include each return trip you want to track. Unchecked trips will be removed from future checks when the secret is updated. One-way trips stay local.</p>
 <form class="edit" id="scheduleForm">${choice.map((t, i) => check("t" + i, t.name, true)).join("")}</form>
 <div class="actions">${button("Copy secret value", "copy")}<a class="btn alt" rel="noreferrer" href="https://github.com/nchh18/flight-tracker/settings/secrets/actions" target="_blank">GitHub settings ↗</a></div>
 <p role="status" id="copyStatus"></p>`,
    );
    $("dialog").querySelector('[data-action="copy"]').onclick = async () => {
      try {
        const trips = choice.filter((_, i) => $("scheduleForm").elements["t" + i].checked);
        const updated = {
          key: config.key,
          trips,
          prefs: { homeLag, holidays, blocked, buffer, favorites, weights },
        };
        Vault.pack(updated);
        await navigator.clipboard.writeText(JSON.stringify(updated));
        save("newKey", updated.key);
        $("copyStatus").textContent =
          "Copied. Set TRACKER_TRIPS in GitHub, then refresh here after the next scan. Your saved settings are unchanged until that succeeds.";
      } catch {
        $("copyStatus").textContent = "Could not copy. Check the trip settings and clipboard access.";
      }
    };
  }
  function explore() {
    const opts = unique(live.map((f) => f.depart.slice(0, 7))).sort();
    const c = filters;
    const results = rate(
      live.filter(
        (f) =>
          (!c.search ||
            [city(f), route(f), f.airlines, DATA.regions[f.dest]]
              .join(" ")
              .toLowerCase()
              .includes(c.search.toLowerCase())) &&
          (!c.region || c.region === DATA.groups[f.dest]) &&
          (!c.trip || c.trip === f.trip) &&
          (!c.month || f.depart.startsWith(c.month)) &&
          (!c.price || f.price <= +c.price) &&
          (c.stops == null || c.stops === "" || f.stops <= +c.stops) &&
          (!c.hours || (f.duration && f.duration <= c.hours * 60)) &&
          (!c.min || (f.ret && (Date.parse(f.ret) - Date.parse(f.depart)) / DAY >= c.min)) &&
          (!c.max || (f.ret && (Date.parse(f.ret) - Date.parse(f.depart)) / DAY <= c.max)),
      ),
    ).filter(({ r }) => c.leave == null || c.leave === "" || (r.leave != null && r.leave <= +c.leave));
    if (c.sort === "price") results.sort((a, b) => a.f.price - b.f.price);
    if (c.sort === "recent") results.sort((a, b) => newest(a.f, b.f));
    if (c.sort === "leave") results.sort((a, b) => (a.r.leave ?? 999) - (b.r.leave ?? 999));
    const any = ["", "Any"];
    return (
      heading(
        "Browse · Singapore",
        "Explore fares",
        "Filter recent quotes or create a new trip to check other dates.",
      ) +
      `<form class="filters" id="filters">${field("search", "City, airport or airline", c.search)}
 ${select("region", "Region", [any, ["asia", "Asia-Pacific"], ["europe", "Europe"]], c.region)}
 ${select("trip", "Ticket", [any, ["rt", "Return"], ["multi", "Open jaw"], ["ow", "One way"]], c.trip)}
 ${select("month", "Departing", [any, ...opts.map((m) => [m, m])], c.month)}
 ${field("price", "Max S$ per adult", c.price, "number", 'min="1"')}
 ${select("stops", "Max stops", [any, [0, "Nonstop"], [1, "1 stop"], [2, "2 stops"]], c.stops)}
 ${field("hours", "Max hours outbound", c.hours, "number", 'min="1"')}
 ${field("leave", "Max leave days", c.leave, "number", 'min="0"')}
 ${field("min", "Min nights", c.min, "number", 'min="1"')}
 ${field("max", "Max nights", c.max, "number", 'min="1"')}
 ${select(
   "sort",
   "Sort by",
   [
     ["rank", "Best fit"],
     ["price", "Cheapest"],
     ["leave", "Least leave"],
     ["recent", "Latest"],
   ],
   c.sort,
 )}
 <button>Apply filters</button></form>` +
      section(
        results.length + " results",
        "Only unblocked dates are shown.",
        button("Clear filters", "reset"),
      ) +
      (results.length
        ? cards(results.slice(0, count))
        : empty(
            "No fares match",
            "Try a wider search or save your own dates.",
            button("Plan a trip", "new"),
          )) +
      (results.length > count ? button("More fares", "more") : "")
    );
  }

  function chart(rows) {
    const dates = new Map();
    for (const f of rows) {
      const d = iso(Date.parse(f.at) + 28800000);
      dates.set(d, Math.min(f.price, dates.get(d) ?? Infinity));
    }
    if (dates.size < 2)
      return "<p>A trend needs at least two days of observations. Individual quotes are listed below.</p>";
    const points = [...dates].reverse(),
      first = Date.parse(points[0][0]),
      last = Date.parse(points.at(-1)[0]);
    const values = points.map((x) => x[1]),
      low = Math.min(...values),
      high = Math.max(...values);
    const x = (d) => 83 + ((Date.parse(d) - first) / (last - first)) * 604;
    const y = (n) => 22 + ((high - n) / Math.max(high - low, 1)) * 145;
    const path = points.map(([d, v]) => x(d) + "," + y(v)).join(" ");
    return `<div class="chart"><svg viewBox="0 0 710 210" role="img" aria-label="Daily low from ${cash(values[0])} to ${cash(values.at(-1))}">
 ${unique([high, (high + low) / 2, low])
   .map(
     (n) =>
       `<path stroke="#d5e2da" stroke-dasharray="5 5" d="M83 ${y(n)}H688"/><text x="0" y="${y(n) + 4}">${cash(Math.round(n))}</text>`,
   )
   .join("")}
 <polygon points="83,171 ${path} 687,171" fill="#2c99821b"/><polyline points="${path}" fill="none" stroke="#0b7768" stroke-width="3" stroke-linejoin="round"/>
 ${points.map(([d, v]) => `<circle cx="${x(d)}" cy="${y(v)}" r="${dates.size < 60 ? 4 : 2}" fill="#0b7768"><title>${date(d, true)} · ${cash(v)}</title></circle>`).join("")}
 <text x="83" y="201">${date(points[0][0], true)}</text><text text-anchor="end" x="688" y="201">${date(points.at(-1)[0], true)}</text></svg></div>`;
  }
  function historyView() {
    const groups = new Map(archive.map((f) => [identity(f), f]));
    const head = heading(
      "Two-year archive",
      "Price history",
      "Each observation is a past quote. Prices are per adult. Excluded airlines stay out of comparisons.",
    );
    if (!groups.size) return head + empty("No history available", "Try reloading in a current browser.");
    const f = groups.get(hist.route) || groups.get(identity(live[0] || {})) || groups.values().next().value;
    const scope = shareRoute(f),
      pairs = new Map(scope.map((o) => [exact(o), dates(o)]));
    const rows = scope.filter(
      (o) =>
        (!hist.dates || hist.dates === exact(o)) &&
        (!hist.span || Date.parse(o.at) >= now - hist.span * DAY),
    );
    const form = `<form class="filters" id="historyForm">${select(
      "route",
      "Route and passengers",
      [...groups]
        .map(([k, v]) => [k, `${route(v)} · ${kind(v)} · ${v.party} pax${v.bags ? " + bags" : ""}`])
        .sort((a, b) => a[1].localeCompare(b[1])),
      identity(f),
    )}
 ${select("dates", "Travel dates", [["", "All travel dates"], ...[...pairs]], hist.dates)}
 ${select(
   "span",
   "Observed within",
   [
     ["", "Two years"],
     [365, "One year"],
     [90, "90 days"],
     [30, "30 days"],
     [7, "7 days"],
   ],
   hist.span,
 )}
 <button>Show history</button></form>`;
    if (!rows.length) return head + form + empty("No observations", "Try a wider window.");
    const sorted = rows.map((f) => f.price).sort((a, b) => a - b),
      mid = Math.floor(rows.length / 2);
    const median = (sorted[mid] + sorted[Math.floor((rows.length - 1) / 2)]) / 2;
    return (
      head +
      form +
      `<div class="panel"><h2>${esc(city(f))}</h2><p>Daily lowest observed price · ${hist.dates ? "Exact travel dates" : "Different departure dates may be included"}</p>
 <div class="metrics">${[
   ["Lowest", cash(sorted[0])],
   ["Median", cash(median)],
   ["Most recent", cash(rows[0].price)],
   ["Quotes", rows.length],
 ]
   .map(([l, v]) => `<small>${l}<b>${v}</b></small>`)
   .join("")}</div>
 ${chart(rows)}<p class="small">First record in view · ${stamp(rows.at(-1).at)}. Lines join available observations across gaps.</p>
 <div class="scroll"><table><thead><tr><th>Checked in Singapore</th><th>Travel dates</th><th>Per adult</th><th>Outbound airlines</th><th>Stops</th></tr></thead>
 <tbody>${rows
   .slice(0, rowsCount)
   .map(
     (o) =>
       `<tr><td>${stamp(o.at)}</td><td>${dates(o)}</td><td><b>${cash(o.price)}</b></td><td>${esc(o.airlines)}</td><td>${stop(o)}</td></tr>`,
   )
   .join("")}</tbody></table></div>${rows.length > rowsCount ? button("Show more", "older") : ""}</div>`
    );
  }
  function render() {
    $("nav").innerHTML = Object.entries(pages)
      .map(([k, l]) => `<a href="#${k}" ${current === k ? 'aria-current="page"' : ""}>${l}</a>`)
      .join("");
    $("view").innerHTML = { discover, trips: tripView, explore, history: historyView }[current]();
  }
  function navigate(page) {
    current = page;
    if (location.hash !== "#" + page) history.pushState(null, "", "#" + page);
    render();
    window.scrollTo(0, 0);
  }
  function saveDialog(form, data) {
    const fail = (s) => {
      form.querySelector('[role="alert"]').textContent = s;
    };
    if (form.id === "tripForm") {
      const t = {
        ...data,
        airports: codes(data.airports),
        name: data.name.trim(),
        end: data.end || data.start,
        openJaw: data.openJaw === "on",
      };
      for (const k of ["party", "maxStops", "budget", "min", "max", "bags"]) t[k] = +data[k];
      if (!t.name || !t.airports.length || t.airports.some((a) => !/^[A-Z]{3}$/.test(a) || a === "SIN"))
        return fail("Enter a name and valid three-letter airport codes outside Singapore.");
      if (t.type === "ow") {
        t.openJaw = false;
        t.returnBy = "";
        t.min = t.max = 1;
      }
      if (
        t.start > t.end ||
        t.end <= today ||
        Date.parse(t.end) - Date.parse(t.start) > DAY * 730 ||
        t.min > t.max
      )
        return fail(
          "Check the date range and trip length. The last departure must be in the future and within two years of the first.",
        );
      if (t.returnBy && Date.parse(t.returnBy) < Date.parse(t.start) + (t.min + prefs.homeLag) * DAY)
        return fail("The home deadline is too early.");
      const i = +form.dataset.edit;
      if (i >= 0) local[i] = t;
      else local.push(t);
      save("trips", local);
      selected = (owner?.trips.length || 0) + (i >= 0 ? i : local.length - 1);
      $("dialog").close();
      navigate("trips");
    } else if (form.id === "prefForm") {
      const blocked = data.blocked
        .split(/\n/)
        .map((x) => x.trim())
        .filter(Boolean)
        .map((x) => {
          const [start, end = start, ...rest] = x.split(/\s+to\s+/);
          return { start, end: rest.length ? "invalid" : end };
        });
      const extra = data.extra.split(/[,\s]+/).filter(Boolean),
        favorites = codes(data.favorites);
      if (
        blocked.some((b) => !validDay(b.start) || !validDay(b.end) || b.start > b.end) ||
        extra.some((d) => !validDay(d))
      )
        return fail("Use YYYY-MM-DD or YYYY-MM-DD to YYYY-MM-DD.");
      if (favorites.some((a) => !/^[A-Z]{3}$/.test(a) || a === "SIN"))
        return fail("Enter three-letter destination codes.");
      const weights = defaults.weights.map((_, i) => +data["w" + i]);
      if (!weights.some(Boolean)) return fail("At least one ranking weight must be positive.");
      prefs = {
        blocked,
        extra,
        favorites,
        weights,
        homeLag: +data.homeLag,
        buffer: +data.buffer,
        budget: +data.budget,
      };
      save("prefs", prefs);
      $("dialog").close();
      render();
    }
  }
  document.addEventListener("submit", (e) => {
    e.preventDefault();
    const form = e.target,
      data = Object.fromEntries(new FormData(form));
    if (form.id === "filters") {
      filters = data;
      count = 18;
      render();
    } else if (form.id === "historyForm") {
      hist = data;
      rowsCount = 15;
      render();
    } else saveDialog(form, data);
  });
  document.addEventListener("change", (e) => {
    if (e.target.form?.id === "historyForm" && e.target.name === "route") {
      hist = { route: e.target.value, span: e.target.form.elements.span.value };
      rowsCount = 15;
      render();
    }
  });
  $("settings").onclick = prefEditor;
  document.addEventListener("click", (e) => {
    const el = e.target.closest("[data-action]");
    if (!el) return;
    e.preventDefault();
    const action = el.dataset.action,
      i = +el.dataset.value,
      d = $("dialog");
    switch (action) {
      case "close":
        d.close();
        break;
      case "status":
        status();
        break;
      case "new":
        tripEditor();
        break;
      case "edit":
        tripEditor(i);
        break;
      case "pin":
        tripEditor(undefined, live[i]);
        break;
      case "trip":
        selected = i;
        render();
        break;
      case "trips":
      case "explore":
        navigate(action);
        break;
      case "more":
        count += 18;
        render();
        break;
      case "older":
        rowsCount += 50;
        render();
        break;
      case "reset":
        filters = {};
        render();
        break;
      case "block": {
        const {blocked, blockStart, blockEnd} = $("prefForm").elements;
        const start = blockStart.value, end = blockEnd.value || start;
        if (!start || end < start) {
          $("prefForm").querySelector('[role="alert"]').textContent = "Choose a valid block start and end.";
          break;
        }
        blocked.value = unique([...blocked.value.split("\n"), start + " to " + end].filter(Boolean)).join("\n");
        blockStart.value = blockEnd.value = "";
        $("prefForm").querySelector('[role="alert"]').textContent = "";
        break;
      }
      case "plot":
        hist = { route: identity(live[i]), dates: exact(live[i]) };
        rowsCount = 15;
        navigate("history");
        break;
      case "details":
        detail(live[i]);
        break;
      case "remove":
        modal(
          "Remove saved trip?",
          `<p>This removes the local copy from this browser.</p>${button("Remove", "delete", i)}`,
        );
        break;
      case "delete":
        local.splice(i - (owner?.trips.length || 0), 1);
        save("trips", local);
        d.close();
        selected = 0;
        render();
        break;
      case "unlink":
        modal(
          "Disconnect this device?",
          `<p>Your scheduled searches keep running. You’ll need the private link to reconnect.</p>${button("Disconnect device", "disconnect")}`,
        );
        break;
      case "disconnect":
        save("owner", null);
        save("newKey", null);
        save("prefs", defaults);
        location.reload();
        break;
      case "schedule":
        schedule();
        break;
    }
  });
  window.addEventListener("hashchange", () => {
    const page = location.hash.slice(1);
    if (page.startsWith("watch=") || page.startsWith("plan=")) {
      location.reload();
      return;
    }
    current = Object.hasOwn(pages, page) ? page : "discover";
    render();
    window.scrollTo(0, 0);
  });
  async function startup() {
    const token = location.hash.startsWith("#watch=") ? location.hash.slice(7) : "";
    const plan = location.hash.startsWith("#plan=") ? location.hash.slice(6) : "";
    if (token || plan) {
      current = "trips";
      history.replaceState(null, "", "#trips");
    }
    const key = token || read("newKey", "") || owner?.key;
    let offline = false;
    const fetchData = async () => {
      if (location.hostname !== "nchh18.github.io") return;
      try {
        const res = await fetch(
          "https://raw.githubusercontent.com/nchh18/flight-tracker/main/docs/current.json",
          {
            cache: "no-store",
            credentials: "omit",
            referrerPolicy: "no-referrer",
            signal: AbortSignal.timeout(6000),
          },
        );
        if (!res.ok) throw Error();
        const next = await res.json();
        if (Date.parse(next.built) > Date.parse(DATA.built)) DATA = next;
      } catch {
        offline = true;
      }
    };
    const open = async () => {
      if (!key) return;
      try {
        vault = await Vault.open(key, today, DATA.days);
        const first = owner?.key !== key;
        owner = { key, trips: vault.trips };
        save("owner", owner);
        save("newKey", null);
        if (first && !read("prefs", null)) {
          prefs = {
            ...defaults,
            ...vault.prefs,
            extra: (vault.prefs.holidays || []).filter((h) => !DATA.holidays.includes(h)),
          };
          save("prefs", prefs);
        }
      } catch {
        warn("Could not refresh private trips. Check the private link or try again later.");
      }
    };
    await Promise.all([fetchData(), open()]);
    if (plan) {
      try {
        const trip = Vault.unpackPlan(plan);
        const i = local.findIndex((t) => JSON.stringify(t) === JSON.stringify(trip));
        if (i < 0) {
          if (local.length >= 100) throw Error();
          local.push(trip);
          save("trips", local);
        }
        selected = (owner?.trips.length || 0) + (i < 0 ? local.length - 1 : i);
      } catch {
        warn("This trip link could not be imported. Existing watches are unchanged.");
      }
    }
    if (offline && !$("notice").textContent)
      warn("Using the published snapshot. Check the scan time before relying on a fare.");
    try {
      const arr = Uint8Array.from(atob(DATA.archive), (c) => c.charCodeAt(0));
      const bytes = new Blob([arr]).stream().pipeThrough(new DecompressionStream("gzip"));
      const past = await new Response(bytes).json();
      archive = past.map(([at, dest, depart, ret, price, airlines, stops]) => ({
        at,
        dest,
        depart,
        ret,
        price,
        airlines,
        stops,
        trip: ret ? "rt" : "ow",
        back: ret ? dest : "",
        party: 1,
      }));
    } catch {
      warn(
        "Price history requires a current browser with gzip support. Recent quotes are still available.",
      );
    }
    archive.push(...(vault?.history || []));
    archive.sort(newest);
    index = Rank.prepare(archive);
    live = currentFares();
    render();
  }
  startup().catch(() => {
    warn("Could not load the dashboard. Try reloading or use the classic view.");
    $("view").textContent = "";
  });
})();
