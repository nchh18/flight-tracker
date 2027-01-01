/* Flight searches from Singapore. All calendar arithmetic is date-only. */
(() => {
  "use strict";
  const DAY = 86400000;
  function day(value) {
    if (!/^\d{4}-\d{2}-\d{2}$/.test(value)) return NaN;
    const stamp = Date.parse(value + "T00:00:00Z");
    return Number.isFinite(stamp) && iso(stamp / DAY) === value ? stamp / DAY : NaN;
  }
  function iso(serial) {
    return new Date(serial * DAY).toISOString().slice(0, 10);
  }
  function code(value) {
    const airport = String(value || "").trim().toUpperCase();
    return /^[A-Z]{3}$/.test(airport) && airport !== "SIN" ? airport : "";
  }
  function airports(trip) {
    return Array.isArray(trip.airports) ? [...new Set(trip.airports.map(code).filter(Boolean))] : [];
  }
  function integer(value, fallback) {
    return value == null || value === "" ? fallback : Number(value);
  }
  const oneWay = trip => (trip.type || trip.trip) === "ow";
  const validParty = n => Number.isInteger(n) && n >= 1 && n <= 9;
  const validFilters = (stops, bags) => Number.isInteger(stops) && stops >= -1 && stops <= 127 &&
    Number.isInteger(bags) && bags >= 0 && bags <= 127;

  // Match the pinned fast_flights/pb/flights.proto wire format. All variable
  // fields here are short ASCII dates, IATA codes or bounded single-byte ints.
  function link(fare, prefs = {}) {
    const dest = code(fare.dest), back = fare.back ? code(fare.back) : dest;
    const ow = fare.trip === "ow" || (!fare.trip && !fare.ret);
    const party = integer(fare.party, 1);
    const stops = integer(prefs.maxStops ?? fare.maxStops, -1);
    const bags = integer(prefs.bags ?? fare.bags, 0);
    if (!dest || !Number.isFinite(day(fare.depart)) ||
        (!ow && (!back || !(day(fare.ret) > day(fare.depart)))) ||
        (fare.trip === "multi" && dest === back) ||
        !validParty(party) || !validFilters(stops, bags)) return "";
    const bytes = text => Array.from(text, c => c.charCodeAt(0));
    const field = (tag, data) => [tag, data.length, ...data];
    const airport = name => field(18, bytes(name));
    const leg = (from, to, date) => field(26, [
      ...field(18, bytes(date)), ...(stops < 0 ? [] : [40, stops]),
      ...field(106, airport(from)), ...field(114, airport(to))
    ]);
    const info = [
      ...leg("SIN", dest, fare.depart), ...(ow ? [] : leg(back, "SIN", fare.ret)),
      ...field(66, Array(party).fill(1)), 72, 1, // Adults, economy
      ...(bags ? field(106, [16, 0, 24, bags]) : []),
      136, 1, 1, // Hide separate tickets and self-transfers
      152, 1, ow ? 2 : back === dest ? 1 : 3
    ];
    const params = new URLSearchParams({
      tfs: btoa(String.fromCharCode(...info)), hl: "en", tfu: "EgQIABABIgA", curr: "SGD"
    });
    return "https://www.google.com/travel/flights/search?" + params;
  }

  // Keep above-target quotes for history. A price target is an alert rule.
  function matches(fare, trip, prefs = {}) {
    const allowed = airports(trip), dest = code(fare.dest);
    const back = fare.back ? code(fare.back) : dest;
    const dep = day(fare.depart), ret = day(fare.ret);
    const ow = fare.trip === "ow";
    if (oneWay(trip) !== ow || (ow && fare.ret) || !allowed.includes(dest) ||
        !(dep >= day(trip.start) && dep <= day(trip.end || trip.start)) ||
        integer(fare.party, 1) !== integer(trip.party, 1)) return false;
    if (!ow) {
      const nights = ret - dep, lag = integer(prefs.homeLag ?? trip.homeLag, 0);
      if (!allowed.includes(back) || (back !== dest && !trip.openJaw) ||
          (fare.trip === "multi" && dest === back) ||
          !(nights > 0 && nights >= integer(trip.min, 1) && nights <= integer(trip.max, Infinity)) ||
          (trip.returnBy && !(ret + lag <= day(trip.returnBy)))) return false;
    }
    const max = integer(trip.maxStops, -1);
    if (max >= 0 && !(integer(fare.stops, NaN) >= 0 && Number(fare.stops) <= max)) return false;
    if (integer(trip.bags, 0) > integer(fare.bags, 0)) return false;
    const carrier = String(trip.airline || "").trim().toLowerCase();
    return !carrier || String(fare.airlines || "").toLowerCase().includes(carrier);
  }

  function suggest(trip, prefs = {}, todayISO, limit = 8) {
    const codes = airports(trip), ow = oneWay(trip);
    const first = Math.max(day(trip.start), day(todayISO)), last = day(trip.end || trip.start);
    const min = ow ? 0 : integer(trip.min, 1), max = ow ? 0 : integer(trip.max, min);
    const lag = integer(prefs.homeLag ?? trip.homeLag, 0);
    const deadline = !ow && trip.returnBy ? day(trip.returnBy) - lag : Infinity;
    const party = integer(trip.party, 1), maxStops = integer(trip.maxStops, -1), bags = integer(trip.bags, 0);
    if (!codes.length || !(first <= last) || !(first + min <= deadline) ||
        !validParty(party) || !validFilters(maxStops, bags) ||
        !Number.isInteger(min) || !Number.isInteger(max) || (!ow && min < 1) ||
        max < min || !Number.isInteger(limit) || limit < 1) return [];
    // Corrupt stored form values must not cause runaway calendar/pair enumeration.
    const end = Math.min(last, deadline - min);
    if (end + max > day("9999-12-31") || (end - first + 1) * (max - min + 1) > 200000 ||
        (!ow && trip.openJaw && codes.length ** 2 > 200000)) return [];

    // Only evaluate a date pair once even for many possible airport pairs.
    const windows = [];
    for (let d = first; d <= end; d++) {
      const depart = iso(d);
      for (let n = min; n <= Math.min(max, deadline - d); n++) {
        const ret = ow ? "" : iso(d + n);
        if (globalThis.Rank.conflict(depart, ret, prefs)) continue;
        const leave = ow ? null : globalThis.Rank.leave(depart, ret, prefs);
        // Rank efficient holidays. If two choices need the same leave,
        // favour the one that gives a longer break.
        const cost = ow ? 0 : leave / (n + 1) + leave * 0.01;
        windows.push({depart, ret, leave, nights: n, d, cost, repeats: 0});
      }
    }
    if (!windows.length) return [];

    // The first airport anchors the first round trip and first open jaw.
    // Then favour untried airports in priority order, avoiding duplicate
    // date/route pairs even if only one window works.
    const routes = codes.map(dest => ({dest, back: ow ? "" : dest, trip: ow ? "ow" : "rt"}));
    if (!ow && trip.openJaw) {
      for (const dest of codes) for (const back of codes) {
        if (dest !== back) routes.push({dest, back, trip: "multi"});
      }
    }
    const picks = [], visits = new Map(), assigned = new Map();
    const uses = c => visits.get(c) || 0;
    while (picks.length < limit) {
      const preferMulti = picks.length % 2 === 1;
      let bestRoute = null, bestCost = Infinity;
      for (const route of routes) {
        const count = assigned.get(route)?.size || 0;
        if (count === windows.length) continue;
        const multi = route.trip === "multi";
        const anchor = multi && picks.length === 1 && route.dest === codes[0];
        const cost = (preferMulti === multi ? 0 : 1000) + count * 4 +
          (uses(route.dest) + uses(route.back || route.dest)) / 2 - (anchor ? 1 : 0);
        if (cost < bestCost) { bestRoute = route; bestCost = cost; }
      }
      if (!bestRoute) break;
      const used = assigned.get(bestRoute) || new Set();
      let best = null, score = Infinity;
      for (const window of windows) {
        if (used.has(window)) continue;
        let distance = 7;
        for (const pick of picks) distance = Math.min(distance, Math.abs(pick.d - window.d));
        const cost = window.cost + window.repeats + (7 - distance) * 0.025;
        if (cost < score) { best = window; score = cost; }
      }
      if (!best) break;
      best.repeats++;
      used.add(best);
      assigned.set(bestRoute, used);
      for (const c of new Set([bestRoute.dest, bestRoute.back])) {
        if (c) visits.set(c, uses(c) + 1);
      }
      const {depart, ret, leave, nights, d} = best;
      picks.push({...bestRoute, depart, ret, leave, nights, d, party, maxStops, bags});
    }
    return picks.map(({d, ...fare}) => fare);
  }

  globalThis.Planner = {link, suggest, matches};
})();
