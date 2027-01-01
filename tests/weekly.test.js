'use strict';
const {test} = require('node:test');
const assert = require('node:assert/strict');
const {spawnSync} = require('node:child_process');
const weeklyTop = require('../weekly_top.js');

const quote = (dest, price = 450) => ({dest, price, depart: '2027-01-01', ret: '2027-01-03',
  trip: 'rt', at: '2026-09-02T12:00:00Z', stops: 1, party: 1, target: 500});
const january = d => '2027-01-' + String(d).padStart(2, '0');
const historyFor = f => Array.from({length: 15}, (_, i) => ({
  ...f, depart: january(i + 2), ret: f.ret ? january(i + 4) : '', price: 400 + 10 * i,
  at: '2026-09-01T12:00:00Z'
}));
const invoke = input => spawnSync(process.execPath, [require.resolve('../weekly_top.js')], {input, encoding: 'utf8'});

test('CLI ranks five distinct cities with original input indices and Singapore holiday settings', () => {
  const fares = ['NRT', 'HND', 'MUC', 'FRA', 'AMS', 'VIE', 'CDG'].map((dest, i) => quote(dest, 470 - i * 10));
  fares.push(quote('NRT', 385), quote('ICN', 290));
  const history = fares.slice(0, 7).flatMap(historyFor);
  const prefs = {holidays: ['2027-01-01'], homeLag: 1};
  const run = invoke(JSON.stringify({fares, history, prefs}));
  assert.equal(run.status, 0, run.stderr);
  const results = JSON.parse(run.stdout);
  assert.deepEqual(results.map(r => r.index), [7, 6, 5, 4, 3]);
  const {score} = globalThis.Rank.assess(fares[7], history, prefs);
  assert.deepEqual(results[0], {index: 7, score, percentile: 0, leave: 1});
  // A second Tokyo airport must not use a second slot.
  assert.equal(weeklyTop({fares: fares.slice(0, 2), history}).length, 1);
});

test('shortlist excludes one-way, open-jaw, blocked and unscored dates and never pads thin history', () => {
  const fare = quote('FRA');
  const fares = [{...fare, trip: 'ow', ret: ''}, {...fare, trip: 'multi', back: 'MUC'}, fare];
  const history = fares.flatMap(historyFor);
  assert.deepEqual(weeklyTop({fares, history}).map(r => r.index), [2]);
  assert.deepEqual(weeklyTop({fares, history, prefs: {blocked: [{start: '2027-01-02'}]}}), []);
  assert.deepEqual(weeklyTop({fares, history, prefs: {weights: [0, 0, 0, 0, 0]}}), []);
  assert.deepEqual(weeklyTop({fares, history: history.slice(0, -1)}), []);
});

test('private open-jaw comparisons keep separate parties and return airports', () => {
  const fare = {...quote('FRA'), trip: 'multi', back: 'MUC', party: 2};
  const others = [...historyFor({...fare, party: 1}), ...historyFor({...fare, back: 'AMS'})];
  assert.equal(globalThis.Rank.assess(fare, others).n, 0);
  const result = globalThis.Rank.assess(fare, [...others, ...historyFor(fare)]);
  assert.equal(result.n, 15);
  assert.equal(result.median, 470);
  assert.equal(result.percentile, 36.7);
});

test('invalid input fails without dumping the submitted data', () => {
  const run = invoke('invalid-private-content');
  assert.equal(run.status, 1);
  assert.equal(run.stdout, '');
  assert.doesNotMatch(run.stderr, /private-content/);
});
