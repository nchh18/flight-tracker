"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
require("../web/planner.js");
const {link, matches, suggest} = globalThis.Planner;

const trip = {
  airports: ["KIX", "HND", "TPE"], start: "2030-02-01", end: "2030-02-20",
  min: 8, max: 10, openJaw: true, party: 2, maxStops: 1, bags: 1
};
const fare = {
  dest: "KIX", back: "KIX", trip: "rt", depart: "2030-02-02", ret: "2030-02-11",
  party: 2, airlines: "Demo Air", stops: 0, bags: 1
};
globalThis.Rank = {
  conflict: (dep, ret, prefs) => dep === prefs.block || ret === prefs.block,
  leave: (dep, ret, prefs) => dep === prefs.holiday ? 3 : 5
};

test("Google Flights query equals pinned fast_flights.create_query for each trip type", () => {
  // Fixture queries include hide_separate_and_self_transfer=True, economy, SIN.
  const fixtures = [
    [{...fare, trip: "ow", back: "", ret: "", party: 1}, {maxStops: -1, bags: 0},
      "GhoSCjIwMzAtMDItMDJqBRIDU0lOcgUSA0tJWEIBAUgBiAEBmAEC"],
    [fare, {maxStops: 0, bags: 1},
      "GhwSCjIwMzAtMDItMDIoAGoFEgNTSU5yBRIDS0lYGhwSCjIwMzAtMDItMTEoAGoFEgNLSVhyBRIDU0lOQgIBAUgBagQQABgBiAEBmAEB"],
    [{...fare, trip: "multi", back: "HND", party: 3}, {maxStops: 1, bags: 0},
      "GhwSCjIwMzAtMDItMDIoAWoFEgNTSU5yBRIDS0lYGhwSCjIwMzAtMDItMTEoAWoFEgNITkRyBRIDU0lOQgMBAQFIAYgBAZgBAw=="]
  ];
  for (const [f, settings, tfs] of fixtures) {
    const url = new URL(link(f, settings));
    assert.equal(url.origin + url.pathname, "https://www.google.com/travel/flights/search");
    assert.deepEqual(Object.fromEntries(url.searchParams), {tfs, hl: "en", tfu: "EgQIABABIgA", curr: "SGD"});
  }
});

test("invalid dates, airports and passenger counts cannot produce links", () => {
  for (const invalid of [{depart: "2030-02-29"}, {ret: ""}, {dest: "SIN"}, {back: "XXX?"},
    {trip: "multi", back: ""}, {party: 0}, {party: 10}, {party: 1.5}]) {
    assert.equal(link({...fare, ...invalid}), "");
  }
});

test("match airport pairs, dates, length, adults, stops, bags and airline", () => {
  assert.ok(matches(fare, {...trip, airline: "o aiR"}));
  const multi = {...fare, trip: "multi", back: "TPE"};
  assert.ok(matches(multi, trip));
  assert.ok(!matches(multi, {...trip, openJaw: false}));
  assert.ok(!matches(fare, {...trip, airline: "Other"}));
  assert.ok(!matches(fare, {...trip, returnBy: fare.ret}, {homeLag: 1}));
  assert.ok(matches(fare, {...trip, returnBy: fare.ret}, {homeLag: 0}));
  for (const invalid of [{party: 1}, {stops: 2}, {stops: null}, {bags: 0}, {back: "BKK"},
    {dest: "BKK"}, {trip: "ow"}, {depart: "2030-01-31"}, {ret: "2030-02-13"}]) {
    assert.ok(!matches({...fare, ...invalid}, trip));
  }
});

test("diverse unpriced suggestions honour holidays, blackout, today's date and arrival limit", () => {
  const prefs = {holiday: "2030-02-06", block: "2030-02-05", homeLag: 1};
  const choices = suggest({...trip, returnBy: "2030-02-20"}, prefs, "2030-02-04");
  assert.equal(choices.length, 8);
  assert.equal(choices[0].depart, prefs.holiday);
  assert.equal(choices[0].leave, 3);
  assert.ok(new Set(choices.map(f => f.depart)).size >= 3);
  assert.deepEqual(choices.slice(0, 2).map(f => [f.dest, f.back]), [["KIX", "KIX"], ["KIX", "HND"]]);
  assert.deepEqual(new Set(choices.map(f => f.trip)), new Set(["rt", "multi"]));
  assert.deepEqual(new Set(choices.flatMap(f => [f.dest, f.back])), new Set(trip.airports));
  assert.equal(new Set(choices.map(f => link(f))).size, 8);
  for (const f of choices) {
    assert.ok(f.depart >= "2030-02-04" && f.depart !== prefs.block && f.ret < "2030-02-20");
    assert.ok(f.nights >= 8 && f.nights <= 10);
    assert.ok(!("price" in f));
    assert.equal(f.party, 2);
  }
});

test("malformed saved settings cannot generate invalid or unbounded suggestions", () => {
  for (const invalid of [{airports: "KIX"}, {max: 1e9}, {min: -1}, {party: 0}, {maxStops: -2}]) {
    assert.deepEqual(suggest({...trip, ...invalid}, {}, trip.start), []);
  }
});

test("single-window leap day and year rollover use calendar nights", () => {
  const fixed = {...trip, airports: ["kix", "KIX", "?", "SIN"], min: 1, max: 1};
  for (const [start, ret] of [["2032-02-28", "2032-02-29"], ["2030-12-31", "2031-01-01"]]) {
    const exact = {...fixed, start, end: start, returnBy: ret};
    const picks = suggest(exact, {}, start);
    assert.equal(picks.length, 1);
    assert.equal(picks[0].ret, ret);
    assert.deepEqual(suggest(exact, {homeLag: 1}, start), []);
    assert.deepEqual(suggest(exact, {}, ret), []);
  }
});

test("OW searches have no return or leave estimate and no duplicate routes", () => {
  const ow = {...trip, trip: "ow", end: trip.start};
  const picks = suggest(ow, {}, trip.start);
  assert.equal(picks.length, trip.airports.length);
  for (const f of picks) {
    assert.equal(f.back + f.ret, "");
    assert.equal(f.leave, null);
    assert.ok(matches({...f, stops: 1}, ow));
  }
});
