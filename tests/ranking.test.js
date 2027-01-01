'use strict';
const {test} = require('node:test');
const assert = require('node:assert/strict');
require('../web/ranking.js');
const {assess, prepare, leave, conflict} = globalThis.Rank;

const fare = {dest: 'ICN', back: 'ICN', trip: 'rt', depart: '2027-07-01',
  ret: '2027-07-08', at: '2027-03-01T12:00:00Z', price: 480, airlines: 'Example',
  stops: 1, party: 1, target: 600};
const shift = (date, offset) => new Date(Date.parse(date) + 86400000 * offset).toISOString().slice(0, 10);
function sample(n, patch = {}) {
  return Array.from({length: n}, (_, i) => ({...fare, depart: shift(fare.depart, i + 1),
    ret: shift(fare.ret, i + 1), price: 410 + i * 10, at: '2027-02-28T12:00:00Z', ...patch}));
}

test('leave uses SG weekdays inclusive, distinct observed holidays and overnight arrival', () => {
  const prefs = {holidays: ['2027-01-01', '2027-01-01', '2027-01-02']};
  assert.equal(leave('2027-01-01', '2027-01-03', prefs), 0);
  assert.equal(leave('2027-01-01', '2027-01-03', {...prefs, homeLag: 1}), 1);
  assert.equal(leave('2027-01-01', '2027-01-14', prefs), 9);
  assert.equal(leave('2027-01-04', '2027-01-04'), 1);
  assert.equal(leave('2027-02-29', '2027-03-03'), null);
  assert.equal(leave('2027-01-04', '2027-01-03'), null);
  assert.equal(leave('2027-01-04', ''), null);
});

test('hard blocks include last day, study buffer before, and return landing day', () => {
  const prefs = {blocked: [{start: '2027-07-10', end: '2027-07-15'}], buffer: 1};
  assert.equal(conflict(fare.depart, fare.ret, prefs), false);
  assert.equal(conflict(fare.depart, fare.ret, {...prefs, homeLag: 1}), true);
  assert.equal(conflict('2027-07-15', '2027-07-17', prefs), true);
  assert.equal(conflict('2027-07-16', '2027-07-17', prefs), false);
  assert.equal(conflict('2027-07-09', '', prefs), true);
  assert.equal(conflict('2027-07-08', '', {...prefs, homeLag: 1}), false);
  assert.equal(assess(fare, [], {...prefs, homeLag: 1}).score, null);
});

test('midrank percentiles use distinct earlier trips and carry the sample size and median', () => {
  const trips = sample(15);
  const history = [...trips, ...trips, ...sample(20, {at: fare.at}),
    {...fare, at: '2027-02-25T01:00:00Z'}, {...trips[0], price: 5000, at: '2027-02-24T01:00:00Z'}];
  const result = assess(fare, history);
  assert.deepEqual(result, assess(fare, prepare(history)));
  assert.equal(result.n, 15);
  assert.equal(result.median, 480);
  assert.equal(result.percentile, 50);
  assert.equal(result.tier, 'Typical');
  assert.equal(assess(fare, sample(16)).median, 485);
  assert.equal(assess(fare, sample(15, {price: fare.price})).percentile, 50);
  assert.equal(assess({...fare, price: 300}, history).percentile, 0);
  assert.equal(assess({...fare, price: 700}, history).percentile, 100);
});

test('unrelated fares and small samples yield no history score', () => {
  const history = sample(14);
  for (const patch of [{stops: 0}, {party: 2}, {back: 'PUS'}, {dest: 'PUS'}, {currency: 'USD'},
    {cabin: 'business'}, {trip: 'multi'}, {trip: 'ow', ret: ''}, {origin: 'KUL'},
    {at: '2027-03-02T12:00:00Z'}, {at: '2026-11-12T12:00:00Z'}, {price: 0},
    {ret: '2027-07-31'}, {depart: '2027-09-01', ret: '2027-09-08', at: '2027-02-28T18:00:00Z'}])
    history.push(...sample(15, patch));
  const result = assess(fare, history);
  assert.equal(result.n, 14);
  assert.equal(result.median, null);
  assert.equal(result.percentile, null);
  assert.equal(result.factors.history, null);
});

test('one-way and open-jaw comparisons are specific to the itinerary type and endpoints', () => {
  const ow = {trip: 'ow', ret: '', back: ''};
  const multi = {trip: 'multi', back: 'MUC'};
  const history = prepare([...sample(20), ...sample(15, ow), ...sample(17, multi)]);
  const one = assess({...fare, ...ow}, history);
  assert.equal(one.leave, null);
  assert.equal(one.nights, null);
  assert.equal(one.n, 15);
  assert.equal(assess({...fare, ...multi}, history).n, 17);
  assert.equal(assess({...fare, ...multi, back: 'FRA'}, history).n, 0);
});

test('season wraps through New Year and broader lead and length bands are disclosed', () => {
  const winter = {...fare, depart: '2027-12-31', ret: '2028-01-07', at: '2027-11-05T00:00:00Z'};
  const history = sample(15).map((f, i) => ({...f, depart: shift('2027-01-01', i),
    ret: shift('2027-01-10', i), at: '2026-10-05T00:00:00Z'}));
  const result = assess(winter, history);
  assert.equal(result.n, 15);
  assert.match(result.basis, /60 days/);
});

test('weighted scoring redistributes missing weights, respects budget and favorites', () => {
  const prefs = {weights: [80, 0, 10, 10, 0]};
  const result = assess(fare, [], prefs);
  assert.equal(result.nights, 7);
  assert.equal(result.leave, 6);
  assert.equal(result.factors.leave, 25);
  assert.equal(result.factors.affordability, 70);
  assert.equal(result.factors.convenience, 75);
  assert.equal(result.score, 73);
  assert.equal(assess(fare, [], {weights: [1, 0, 0, 0, 0]}).score, null);
  assert.equal(assess(fare, [], {weights: [0, 0, 1, 0, 0], budget: 480}).score, 50);
  assert.equal(assess(fare, [], {weights: [0, 0, 0, 0, 1], favorites: ['ICN']}).score, 100);
  assert.equal(assess({...fare, price: null}).score, null);
});
