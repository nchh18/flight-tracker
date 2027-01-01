'use strict';
const {readFileSync} = require('node:fs');
require('./web/ranking.js');

// Keep airport-specific benchmarks, then give the weekly shortlist one
// slot per city even when we searched more than one of its airports.
const cities = new Map([
  ['HND', 'TYO'], ['NRT', 'TYO'], ['DMK', 'BKK'], ['GMP', 'ICN'],
  ['ORY', 'CDG'], ['LGW', 'LHR'], ['LIN', 'MXP'], ['SHA', 'PVG'], ['PKX', 'PEK']
]);

function weeklyTop({fares, history, prefs = {}}) {
  if (!Array.isArray(fares) || !Array.isArray(history)) throw new TypeError('Expected fares and history arrays');
  const prepared = globalThis.Rank.prepare(history);
  const ranked = [];
  fares.forEach((fare, index) => {
    if (fare.trip !== 'rt' || !(fare.ret > fare.depart) || (fare.back && fare.back !== fare.dest)) return;
    const {score, percentile, leave} = globalThis.Rank.assess(fare, prepared, prefs);
    if (score !== null && percentile !== null && leave !== null) ranked.push({index, score, percentile, leave});
  });
  ranked.sort((a, b) => b.score - a.score || a.percentile - b.percentile || a.leave - b.leave ||
    fares[a.index].price - fares[b.index].price || a.index - b.index);
  const chosen = new Map();
  for (const row of ranked) {
    const {dest} = fares[row.index];
    const city = cities.get(dest) || dest;
    if (!chosen.has(city)) chosen.set(city, row);
    if (chosen.size === 5) break;
  }
  return [...chosen.values()];
}

if (require.main === module) {
  // Never echo the input or parser's error snippet into workflow logs.
  try {
    const payload = JSON.parse(readFileSync(0, 'utf8'));
    process.stdout.write(JSON.stringify(weeklyTop(payload)) + '\n');
  } catch {
    process.stderr.write('Could not rank the weekly flight shortlist.\n');
    process.exitCode = 1;
  }
}
module.exports = weeklyTop;
