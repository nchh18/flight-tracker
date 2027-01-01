/* Flight tracker v3. All date-only arithmetic uses civil days, independent of
   the phone's time zone. Only quote timestamps need converting to Singapore. */
(() => {
  'use strict';
  const DAY = 86400000, SGT = 8 * 3600000, MIN_SAMPLE = 15;
  const defaults = [30, 25, 20, 15, 10];
  const bound = x => Math.max(0, Math.min(100, x));
  const validNumber = x => x !== null && x !== '' && Number.isFinite(Number(x));
  const round = x => Math.round(10 * x) / 10;

  function day(iso) {
    if (typeof iso !== 'string' || !/^\d{4}-\d{2}-\d{2}$/.test(iso)) return null;
    const ms = Date.parse(iso + 'T00:00:00Z');
    return Number.isFinite(ms) && new Date(ms).toISOString().slice(0, 10) === iso ? ms / DAY : null;
  }
  const weekday = d => (d + 4) % 7; // 1970-01-01 was Thursday
  const working = d => weekday(d) > 0 && weekday(d) < 6;
  const lag = prefs => Number(prefs.homeLag) === 1 ? 1 : 0;

  // Singapore weekdays, minus supplied public and observed holidays. A return
  // flight date refers to takeoff abroad, so an overnight flight may cost a day.
  function leave(depart, ret, prefs = {}) {
    const first = day(depart), last = day(ret);
    if (first === null || last === null || last < first) return null;
    const end = last + lag(prefs);
    const weeks = Math.floor((end - first + 1) / 7);
    let days = 5 * weeks;
    for (let d = first + 7 * weeks; d <= end; d++) if (working(d)) days++;
    for (const h of new Set(prefs.holidays || [])) {
      if (typeof h !== 'string' || h < depart || (h > ret && !lag(prefs))) continue;
      const d = day(h);
      if (d !== null && d >= first && d <= end && working(d)) days--;
    }
    return days;
  }

  function conflict(depart, ret, prefs = {}) {
    const first = day(depart), last = day(ret || depart);
    if (first === null || last === null || last < first) return false;
    const end = last + (ret ? lag(prefs) : 0);
    const buffer = Math.max(0, Math.floor(Number(prefs.buffer) || 0));
    return (prefs.blocked || []).some(range => {
      const start = day(range.start), finish = day(range.end || range.start);
      return start !== null && finish !== null && finish >= start &&
        end >= start - buffer && first <= finish;
    });
  }

  // Use a leap-year calendar to line up the same month and day across years.
  function observation(f) {
    const dep = day(f.depart), ret = day(f.ret), ow = f.trip === 'ow';
    const at = Date.parse(f.at);
    if (dep === null || !Number.isFinite(at) || !f.dest || !f.trip ||
        !validNumber(f.price) || Number(f.price) <= 0 ||
        !validNumber(f.stops) || !Number.isInteger(+f.stops) || +f.stops < 0 ||
        (!ow && (ret === null || ret < dep)) || (ow && f.ret) ||
        (f.trip === 'multi' && !f.back)) return null;
    const lead = dep - Math.floor((at + SGT) / DAY);
    if (lead < 0) return null;
    const route = [f.origin || 'SIN', f.dest, f.trip, ow ? '' : f.back || f.dest,
      +f.party || 1, f.cabin || 'economy', f.currency || 'SGD', +f.stops].join('|');
    const season = day('2000-' + f.depart.slice(5));
    return {route, at, lead, season, nights: ow ? 0 : ret - dep, dates: dep + '/' + ret,
      price: +f.price, carrier: String(f.airlines || '').trim().toLowerCase()};
  }

  function prepare(history = []) {
    if (history && history.groups instanceof Map) return history;
    const groups = new Map();
    for (const fare of history || []) {
      const o = observation(fare);
      if (!o) continue;
      if (!groups.has(o.route)) groups.set(o.route, []);
      groups.get(o.route).push(o);
    }
    return {groups};
  }

  function benchmark(fare, history) {
    const insufficient = {median: null, percentile: null, n: 0, tier: 'Insufficient history',
      basis: 'Need 15 other travel dates with comparable quotes'};
    const current = observation(fare);
    if (!current) return insufficient;
    const pool = prepare(history).groups.get(current.route) || [];
    const exact = new Map(), close = new Map(), nearby = new Map();
    function include(group, o) {
      const previous = group.get(o.dates);
      if (!previous || o.at > previous.at) group.set(o.dates, o);
    }
    for (const other of pool) {
      // No future observations, no copies of the same trip and no extra
      // influence from dates rechecked more often by the discovery process.
      if (other.at >= current.at || other.dates === current.dates) continue;
      const diff = Math.abs(other.season - current.season);
      const season = Math.min(diff, 366 - diff);
      const lead = Math.abs(other.lead - current.lead);
      const length = Math.abs(other.nights - current.nights);
      if (season > 45 || lead > 60 || length > 2) continue;
      include(nearby, other);
      if (season > 30 || lead > 30 || length > 1) continue;
      include(close, other);
      if (current.carrier && current.carrier === other.carrier && length === 0) include(exact, other);
    }
    const sample = exact.size >= MIN_SAMPLE ? exact : close.size >= MIN_SAMPLE ? close : nearby;
    const n = sample.size;
    const basis = 'Same route and stops · ' + (sample === exact
      ? 'same carrier and trip length · season and booking lead ±30 days'
      : sample === close ? 'season and booking lead ±30 days · length ±1 night'
        : 'season ±45 days · booking lead ±60 days · length ±2 nights');
    if (n < MIN_SAMPLE) return {...insufficient, n, basis: basis + ' · minimum 15 other dates'};
    const prices = Array.from(sample.values(), o => o.price).sort((a, b) => a - b);
    const median = (prices[Math.floor((n - 1) / 2)] + prices[Math.floor(n / 2)]) / 2;
    // Midrank avoids calling a fare exceptional when every quote is identical.
    let below = 0, ties = 0;
    for (const p of prices) {
      if (p < current.price) below++;
      else if (p === current.price) ties++;
    }
    const percentile = round(100 * (below + ties / 2) / n);
    const tier = percentile <= 5 ? 'Exceptional' : percentile <= 15 ? 'Very good' :
      percentile <= 30 ? 'Good' : percentile <= 70 ? 'Typical' : 'Expensive';
    return {median, percentile, n, tier, basis};
  }

  function assess(fare, history = [], prefs = {}) {
    const stats = benchmark(fare, history);
    const dep = day(fare.depart), end = day(fare.ret);
    const nights = dep !== null && end !== null && end >= dep ? end - dep : null;
    const days = leave(fare.depart, fare.ret, prefs);
    const blocked = conflict(fare.depart, fare.ret, prefs);
    const target = +prefs.budget > 0 ? +prefs.budget : +fare.target;
    const hasPrice = validNumber(fare.price) && +fare.price > 0;
    const favorites = prefs.favorites || [];
    // A direct flight scores 100 before duration adjustment. Each stop costs
    // 25 points. With known elapsed time, duration supplies 30% of convenience.
    let convenience = null;
    if (validNumber(fare.stops) && +fare.stops >= 0) {
      convenience = bound(100 - 25 * +fare.stops);
      if (validNumber(fare.duration) && +fare.duration > 0) {
        const speed = bound(100 - 4 * Math.max(0, +fare.duration / 60 - 8));
        convenience = round(0.7 * convenience + 0.3 * speed);
      }
    }
    const factors = {
      history: stats.percentile === null ? null : round(100 - stats.percentile),
      leave: days === null ? null : round(100 * (1 - days / (nights + 1 + lag(prefs)))),
      // 50 at budget, 100 at half budget and 0 at 1.5 times budget.
      affordability: hasPrice && target > 0 ? round(bound(150 - 100 * +fare.price / target)) : null,
      convenience,
      preference: favorites.length ? (favorites.includes(fare.dest) || favorites.includes(fare.back) ? 100 : 0) : null
    };
    let total = 0, weight = 0;
    Object.values(factors).forEach((value, index) => {
      const supplied = prefs.weights?.[index];
      const w = validNumber(supplied) ? Math.max(0, Number(supplied)) : defaults[index];
      if (value === null || w === 0) return;
      total += value * w;
      weight += w;
    });
    const invalid = dep === null || (fare.trip !== 'ow' && nights === null) || (fare.trip === 'ow' && fare.ret);
    const score = weight && !invalid && !blocked && hasPrice ? Math.round(total / weight) : null;
    return {...stats, score, factors, weight, leave: days, nights, blocked};
  }

  globalThis.Rank = Object.freeze({assess, prepare, leave, conflict, minSample: MIN_SAMPLE});
})();
