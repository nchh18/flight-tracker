/* Reads private_trips.py archives in memory. A backup includes the key.
   Base64url only encodes it for transport and does not provide secrecy. */
(() => {
  "use strict";
  const DAY = 86400000, SGT = 8 * 3600000;
  const invalid = () => { throw new Error("Invalid private watch settings."); };
  function check(value) { if (!value) invalid(); }
  function fields(value, allowed) {
    check(value && Object.getPrototypeOf(value) === Object.prototype &&
      Object.keys(value).every(key => allowed.includes(key)));
  }
  function list(items, max, test) {
    check(Array.isArray(items) && items.length <= max);
    for (const item of items) test(item);
  }
  const whole = (n, lo, hi) => check(Number.isInteger(n) && n >= lo && n <= hi);
  const code = s => check(typeof s === "string" && /^[A-Z]{3}$/.test(s) && s !== "SIN");
  function day(s) {
    check(typeof s === "string" && /^\d{4}-\d{2}-\d{2}$/.test(s) && !s.startsWith("0000"));
    const ms = Date.parse(s + "T00:00:00Z");
    check(Number.isFinite(ms) && new Date(ms).toISOString().slice(0, 10) === s);
    return ms / DAY;
  }
  function validateTrip(t) {
    fields(t, ["name", "airports", "start", "end", "min", "max", "returnBy", "party",
      "maxStops", "bags", "openJaw", "budget", "airline"]);
    for (const k of ["name", "airline"]) {
      if (k in t) check(typeof t[k] === "string" && t[k].length <= 200);
    }
    list(t.airports, 100, code);
    check(t.airports.length > 0);
    whole(day(t.end) - day(t.start), 0, 3650);
    whole(t.min, 1, 365);
    whole(t.max, t.min, 365);
    if ("returnBy" in t && t.returnBy !== "") check(day(t.returnBy) >= day(t.start) + t.min);
    if ("party" in t) whole(t.party, 1, 9);
    if ("maxStops" in t) whole(t.maxStops, -1, 127);
    if ("bags" in t) whole(t.bags, 0, 127);
    if ("budget" in t) whole(t.budget, 0, 1e8);
    if ("openJaw" in t) check(typeof t.openJaw === "boolean");
  }
  function validate(config) {
    fields(config, ["key", "trips", "prefs"]);
    keyBytes(config.key);
    list(config.trips, 100, validateTrip);
    const p = config.prefs;
    fields(p, ["homeLag", "holidays", "favorites", "blocked", "buffer", "weights"]);
    if ("homeLag" in p) whole(p.homeLag, 0, 7);
    if ("buffer" in p) whole(p.buffer, 0, 365);
    if ("holidays" in p) list(p.holidays, 1000, day);
    if ("favorites" in p) list(p.favorites, 100, code);
    if ("blocked" in p) list(p.blocked, 365, b => {
      fields(b, ["start", "end"]);
      const first = day(b.start);
      if ("end" in b && b.end !== "") check(day(b.end) >= first);
    });
    if ("weights" in p) {
      list(p.weights, 5, n => whole(n, 0, 100));
      check(p.weights.length === 5);
    }
    return config;
  }

  function encode(bytes) {
    let binary = "";
    for (const b of bytes) binary += String.fromCharCode(b);
    return btoa(binary).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
  }
  function decode(s) {
    check(typeof s === "string" && s.length <= 500000 && /^[\w-]+$/.test(s));
    const bytes = Uint8Array.from(atob(s.replace(/-/g, "+").replace(/_/g, "/")), c => c.charCodeAt(0));
    check(encode(bytes) === s);
    return bytes;
  }
  function keyBytes(s) {
    check(typeof s === "string" && s.length === 43);
    return decode(s);
  }
  const parse = bytes => JSON.parse(new TextDecoder("utf-8", {fatal: true}).decode(bytes));
  function pack(config) {
    const token = encode(new TextEncoder().encode(JSON.stringify(validate(config))));
    check(token.length <= 500000);
    return token;
  }
  function unpack(token) {
    // Never let a JSON parsing error echo fragments of a private backup.
    try { return validate(parse(decode(token))); } catch { invalid(); }
  }

  function route(row) {
    // History and checks use AAA-BBB. Research can store AAA with return_from BBB.
    const [dest, second] = row.dest.split("-");
    const ret = row.return || row.ret || "";
    const back = ret ? second || row.return_from || dest : "";
    const trip = !back ? "ow" : back === dest ? "rt" : "multi";
    const key = [row.watch, dest, back, row.depart, ret].join("|");
    return {key, dest, back, ret, trip};
  }
  function details(record, party) {
    const chosen = record?.options[0], parts = chosen?.segments || [];
    const via = [];
    for (let i = 1; i < parts.length; i++) {
      const stop = parts[i - 1].to;
      if (stop) via.push(stop);
      if (parts[i].from && parts[i].from !== stop) via.push(parts[i].from);
    }
    return {
      duration: chosen?.duration ?? null, via, takeoff: parts[0]?.departure ?? null,
      landing: parts[parts.length - 1]?.arrival ?? null,
      nonstop_min: record?.nonstop_min > 0 ? record.nonstop_min / party : null
    };
  }
  function read(state, today, days) {
    const {trips, prefs, updated_at, checks} = state;
    const samples = new Map(), latest = new Map(), history = [];
    for (const r of state.research || []) {
      const price = r.options?.[0]?.price;
      if (price > 0) samples.set([route(r).key, Date.parse(r.observed_at), price].join("|"), r);
    }
    for (const row of state.history) {
      const {key, dest, back, ret, trip} = route(row);
      const {checked_at: at, depart, watch, airlines, stops, price: total} = row;
      const t = trips[watch], party = row.party ?? t.party ?? 1;
      const ms = Date.parse(at);
      check(Number.isFinite(ms) && Number.isInteger(total) && total > 0);
      whole(party, 1, 9);
      const sample = samples.get([key, ms, total].join("|"));
      const fare = {
        at, dest, back, trip, depart, ret, watch, party, airlines, stops, total,
        price: total / party, bags: row.bags ?? t.bags ?? 0,
        maxStops: t.maxStops ?? -1, target: t.budget ?? 0, ...details(sample, party)
      };
      history.push(fare);
      const age = today - Math.floor((ms + SGT) / DAY);
      if (age >= 0 && age <= days && day(depart) > today &&
          (!latest.has(key) || ms >= latest.get(key).ms)) latest.set(key, {ms, fare});
    }
    for (const c of checks) {
      if (c.status === "skipped" || c.status === "priced") continue;
      const key = route(c).key;
      if (latest.has(key) && Date.parse(c.checked_at) > latest.get(key).ms) latest.delete(key);
    }
    const fares = Array.from(latest.values(), row => row.fare);
    return {trips, prefs, history, fares, updated_at, checks};
  }
  async function archive() {
    const options = {
      cache: "no-store", credentials: "omit", referrerPolicy: "no-referrer", redirect: "error",
      signal: AbortSignal.timeout(10000)
    };
    // Bot commits may update main without triggering a GitHub Pages rebuild.
    // Only this deployment reads main directly. Never send configuration.
    if (globalThis.location?.hostname === "nchh18.github.io") {
      const raw = "https://raw.githubusercontent.com/nchh18/flight-tracker/main/docs/watches.bin";
      try {
        const response = await fetch(raw, options);
        if (response.ok) return await response.arrayBuffer();
      } catch { /* Network failure. Try the deployed archive. */ }
    }
    const response = await fetch("./watches.bin", options);
    if (!response.ok) throw new Error();
    return response.arrayBuffer();
  }
  async function open(keyBase64url, todayISO, days = 7) {
    const today = day(todayISO);
    whole(days, 0, 3660);
    const bytes = keyBytes(keyBase64url);
    try {
      const key = await crypto.subtle.importKey("raw", bytes, "AES-GCM", false, ["decrypt"]);
      const data = new Uint8Array(await archive());
      check(data.length > 28);
      const clear = await crypto.subtle.decrypt({name: "AES-GCM", iv: data.subarray(0, 12)},
        key, data.subarray(12));
      const state = parse(clear);
      validate({key: keyBase64url, trips: state.trips, prefs: state.prefs});
      return read(state, today, days);
    } catch {
      throw new Error("Private watch archive unavailable or could not be opened.");
    }
  }
  // A local plan is a date-search preset, never a key or a scheduled watch.
  function unpackPlan(token) {
    try {
      check(typeof token === "string" && token.length < 8192);
      const trip = parse(decode(token));
      validateTrip(trip);
      check(trip.name?.trim() && trip.party && trip.airports.length <= 50);
      check(day(trip.end) - day(trip.start) <= 730 && trip.max <= 120);
      return {maxStops: -1, bags: 0, budget: 0, airline: "", ...trip, type: "rt"};
    } catch { invalid(); }
  }
  globalThis.Vault = Object.freeze({open, pack, unpack, unpackPlan});
})();
