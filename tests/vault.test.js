"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const {randomBytes, createCipheriv} = require("node:crypto");
require("../web/vault.js");

const key = randomBytes(32).toString("base64url");
const trip = {
  name: "示例 ✈️", airports: ["AAA", "BBB"], start: "2031-03-10", end: "2031-04-10",
  min: 5, max: 10, openJaw: true, party: 2, budget: 300, maxStops: 1, bags: 1,
  airline: "", returnBy: "2031-04-25"
};
const config = {key, trips: [trip], prefs: {
  homeLag: 1, favorites: ["AAA"], holidays: ["2031-04-02"],
  blocked: [{start: "2031-04-03", end: "2031-04-04"}], buffer: 0
}};
test("local travel links are validated independently and cannot inject owner credentials", () => {
  const encode = t => Buffer.from(JSON.stringify(t)).toString("base64url");
  assert.deepEqual(Vault.unpackPlan(encode(trip)), {...trip,type:"rt"});
  for (const invalid of [{...trip, key}, {...trip, airports:["SIN"]}, {...trip, min:40},
                         {...trip, party:0}, {...trip, name:""}, {...trip, end:"2040-03-01"}]) {
    assert.throws(() => Vault.unpackPlan(encode(invalid)));
  }
});
const today = "2031-03-15", at = "2031-03-13T21:00:00+00:00";
const later = "2031-03-14T00:00:00+00:00";
const row = {watch: 0, dest: "AAA-BBB", trip: "rt", checked_at: at, depart: "2031-03-20",
  return: "2031-03-27", airlines: "Demo", stops: 1, price: 555, party: 2, bags: 1};
const check = {watch: 0, dest: row.dest, trip: row.trip, checked_at: later, depart: row.depart,
  ret: row.return, status: "error"};
const sample = {watch: 0, dest: "AAA", return_from: "BBB", trip: "rt", observed_at: at,
  depart: row.depart, return: row.return, nonstop_min: 800, options: [{price: row.price,
    duration: 300, segments: [
      {from: "SIN", to: "XXX", departure: "2031-03-20T09:10"},
      {from: "YYY", to: "AAA", arrival: "2031-03-20T14:10"}
    ]}]};

// Match Python AESGCM.encrypt(nonce, json, None), including the appended tag.
function seal(extra = {}) {
  const state = {trips: config.trips, prefs: config.prefs, history: [row], checks: [],
    research: [sample], updated_at: later, ...extra};
  const iv = randomBytes(12);
  const cipher = createCipheriv("aes-256-gcm", Buffer.from(key, "base64url"), iv);
  return Buffer.concat([iv, cipher.update(JSON.stringify(state), "utf8"), cipher.final(), cipher.getAuthTag()]);
}

test("UTF-8 backup is a single unpadded base64url component", () => {
  const token = Vault.pack(config);
  assert.match(token, /^[A-Za-z0-9_-]+$/);
  assert.deepEqual(Vault.unpack(token), config);
  assert.equal(Buffer.from(token, "base64url").toString(), JSON.stringify(config));
});

test("strict import rejects malformed dates, bounds, types and extra fields", () => {
  for (const bad of [{airports: []}, {airports: ["SIN"]}, {airports: ["AAA!"]}, {airports: "AAA"},
    {openJaw: 1}, {party: "2"}, {party: 10}, {budget: -1}, {budget: 1.5}, {maxStops: -2},
    {bags: null}, {start: "2031-02-29"}, {max: 4}, {returnBy: "invalid"}, {unknown: 0}]) {
    const input = {...config, trips: [{...trip, ...bad}]};
    assert.throws(() => Vault.pack(input));
    assert.throws(() => Vault.unpack(Buffer.from(JSON.stringify(input)).toString("base64url")));
  }
  for (const bad of [{key: key + "="}, {key: null}, {extra: "x"}, {prefs: {buffer: "0"}},
    {prefs: {blocked: [{start: "2031-02-01", name: "x"}]}}, {prefs: {bad: true}}]) {
    assert.throws(() => Vault.pack({...config, ...bad}));
  }
  assert.throws(() => Vault.unpack(Buffer.from("private example").toString("base64url")),
    error => !error.message.includes("example"));
});

test("decrypts watch data, normalizes per-adult prices and exact matching outbound details", async t => {
  const call = t.mock.method(globalThis, "fetch", async () => new Response(seal()));
  const data = await Vault.open(key, today);
  const [url, {signal, ...options}] = call.mock.calls[0].arguments;
  assert.ok(signal instanceof AbortSignal);
  assert.deepEqual([url, options], ["./watches.bin",
    {cache: "no-store", credentials: "omit", referrerPolicy: "no-referrer", redirect: "error"}]);
  assert.deepEqual(data.trips, config.trips);
  assert.deepEqual(data.prefs, config.prefs);
  assert.equal(data.updated_at, later);
  assert.equal(data.fares.length, 1);
  assert.deepEqual(data.fares, data.history);
  assert.deepEqual(data.fares[0], {watch: 0, party: 2, at, trip: "multi", dest: "AAA", back: "BBB",
    depart: row.depart, ret: row.return, airlines: row.airlines, stops: 1, bags: 1, maxStops: 1,
    price: 277.5, total: 555, target: 300, duration: 300, via: ["XXX", "YYY"], nonstop_min: 400,
    takeoff: "2031-03-20T09:10", landing: "2031-03-20T14:10"});
});

test("does not attach samples for a different watch, route, price, date or timestamp", async t => {
  const research = [{watch: 1}, {return_from: "AAA"}, {options: [{...sample.options[0], price: 444}]},
    {depart: "2031-03-21"}, {observed_at: later}].map(x => ({...sample, ...x}));
  t.mock.method(globalThis, "fetch", async () => new Response(seal({research})));
  const [f] = (await Vault.open(key, today)).fares;
  assert.equal(f.duration, null);
  assert.equal(f.takeoff, null);
  assert.deepEqual(f.via, []);
});

test("hides all unsuccessful rechecks, keeps skipped and restored quotes by watch and date", async t => {
  const state = {trips: [trip, {...trip, name: "B"}], history: [row, {...row, watch: 1}]};
  t.mock.method(globalThis, "fetch", async () => new Response(seal(state)));
  for (const status of ["no_match", "filtered", "error", "unexpected"]) {
    state.checks = [{...check, status}, {...check, status: "skipped"}];
    const data = await Vault.open(key, today);
    assert.deepEqual(data.fares.map(f => f.watch), [1]);
    assert.equal(data.history.length, 2);
    assert.deepEqual(data.checks, state.checks);
  }
  state.checks = [{...check, status: "skipped"}, {...check, dest: "AAA"}];
  assert.equal((await Vault.open(key, today)).fares.length, 2);
  state.checks = [check];
  state.history.unshift({...row, price: 444, checked_at: "2031-03-14T01:00:00Z"});
  const recovered = await Vault.open(key, today);
  assert.equal(recovered.fares.length, 2);
  assert.equal(recovered.fares.find(f => f.watch === 0).price, 222);
});

test("freshness uses Singapore dates and excludes departures today or earlier", async t => {
  const history = [
    {...row, checked_at: "2031-03-07T16:00:00Z", dest: "AAA"},
    {...row, checked_at: "2031-03-07T15:59:59Z"},
    {...row, depart: today}, {...row, depart: "2031-03-14"}
  ];
  t.mock.method(globalThis, "fetch", async () => new Response(seal({history})));
  const data = await Vault.open(key, today);
  assert.equal(data.history.length, 4);
  assert.deepEqual(data.fares.map(f => f.trip), ["rt"]);
  assert.equal((await Vault.open(key, today, 6)).fares.length, 0);
});

test("production reads raw main first, falls back on HTTP failure, and never sends the key", async t => {
  globalThis.location = {hostname: "nchh18.github.io"};
  t.after(() => { delete globalThis.location; });
  const paths = [];
  t.mock.method(globalThis, "fetch", async (url, options) => {
    paths.push(url);
    assert.equal(options.credentials, "omit");
    assert.equal(options.referrerPolicy, "no-referrer");
    assert.ok(!JSON.stringify([url, options]).includes(key));
    return paths.length === 1 ? new Response(null, {status: 404}) : new Response(seal());
  });
  await Vault.open(key, today);
  await Vault.open(key, today);
  const raw = "https://raw.githubusercontent.com/nchh18/flight-tracker/main/docs/watches.bin";
  assert.deepEqual(paths, [raw, "./watches.bin", raw]);
});

test("invalid key, truncated response and unavailable file produce safe errors", async t => {
  const data = seal();
  const responses = [new Response(data), new Response(data.subarray(0, 14)), new Response(null, {status: 404})];
  t.mock.method(globalThis, "fetch", async () => responses.shift());
  const noLeak = err => !err.message.includes(key) && !err.message.includes(trip.name);
  await assert.rejects(Vault.open(randomBytes(32).toString("base64url"), today), noLeak);
  await assert.rejects(Vault.open(key, today), noLeak);
  await assert.rejects(Vault.open(key, today), noLeak);
});
