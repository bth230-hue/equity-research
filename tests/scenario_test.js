// Checks of the scenario math in site/scenario.js. Run: node tests/scenario_test.js
// (tests/test_scenario.py runs it as part of the unittest suite).
"use strict";
const assert = require("assert");
const path = require("path");
const S = require(path.join(__dirname, "..", "site", "scenario.js"));

const close = (a, b, msg) => assert.ok(Math.abs(a - b) <= 1e-6 * Math.max(1, Math.abs(b)), `${msg}: ${a} != ${b}`);
const row = (end, m) => ({end, metrics: Object.fromEntries(Object.entries(m).map(([k, v]) => [k, {v}]))});
const company = {
  annual: [
    row("2022-12-31", {revenue: 900, total_debt: 400}),
    row("2023-12-31", {revenue: 1000, revenue_growth: 0.10, operating_margin: 0.18, d_and_a: 50, capex_to_revenue: 0.06, tax_rate: 0.20, total_debt: 400, interest_expense: 20}),
    row("2024-12-31", {revenue: 1100, revenue_growth: 0.10, operating_margin: 0.20, d_and_a: 55, capex_to_revenue: 0.05, tax_rate: 0.25, total_debt: 500, interest_expense: 27}),
    row("2025-12-31", {revenue: 1250, revenue_growth: 0.13, operating_margin: 0.22, d_and_a: 62.5, capex_to_revenue: 0.04, tax_rate: 0.30, total_debt: 700,
      interest_expense: 36, operating_income: 275, cash: 100, net_debt: 600, ebitda: 337.5, capex: 50, fcf: 200}),
  ],
  ttm: [row("2026-09-30", {revenue: 1300, operating_income: 290, cash: 120, net_debt: 580, d_and_a: 65})],
};
const tests = [];
const test = (name, fn) => tests.push([name, fn]);

test("base inputs are three-year averages", () => {
  const b = S.baseInputs(company);
  close(b.g.v, 0.11, "growth"); close(b.m.v, 0.20, "margin");
  close(b.da.v, 0.05, "D&A % of revenue"); close(b.cx.v, 0.05, "capex"); close(b.tx.v, 0.25, "tax");
  close(b.dd.v, 100, "debt change per year over three years");
  // Rates: 20/400, 27/450, 36/600
  close(b.r.v, (0.05 + 0.06 + 0.06) / 3, "interest rate");
});

test("missing history falls back and says so", () => {
  const b = S.baseInputs({annual: [row("2025-12-31", {revenue: 10, operating_margin: 0.1})]});
  assert.strictEqual(b.tx.v, 0.21); assert.ok(b.tx.note.includes("statutory"));
  assert.strictEqual(b.r.v, 0.05); assert.strictEqual(b.dd.v, 0); assert.strictEqual(b.g.v, 0);
});

test("one projected year, line by line", () => {
  const s = S.start(company, "annual");
  assert.strictEqual(s.debt, 700); assert.deepStrictEqual(s.missing, []);
  const [y] = S.project(s, {g: 0.10, m: 0.20, da: 0.05, cx: 0.04, tx: 0.25, dd: 100, r: 0.05}, 1);
  close(y.revenue, 1375, "revenue"); close(y.operating_income, 275, "operating income");
  close(y.ebitda, 343.75, "EBITDA"); close(y.debt, 800, "debt");
  close(y.interest, 37.5, "interest on average debt"); close(y.tax, (275 - 37.5) * 0.25, "tax");
  close(y.fcf, 343.75 - 37.5 - 59.375 - 55, "free cash flow");
  close(y.net_debt, 700, "net debt rises by the new borrowing");
  close(y.net_debt_to_ebitda, 700 / 343.75, "leverage"); close(y.interest_coverage, 275 / 37.5, "coverage");
  assert.deepStrictEqual(y.watch, []);
});

test("years compound and debt never goes below zero", () => {
  const s = S.start(company, "annual");
  const ys = S.project(s, {g: 0.10, m: 0.20, da: 0, cx: 0, tx: 0, dd: -500, r: 0.05}, 3);
  close(ys[2].revenue, 1250 * 1.1 ** 3, "three years of growth");
  close(ys[0].debt, 200, "year 1 debt"); close(ys[1].debt, 0, "repayment stops at zero");
  close(ys[1].net_debt, -100, "net debt falls only by what was repaid");
  close(ys[1].interest, 0.05 * 100, "interest on the average of 200 and 0");
  assert.strictEqual(ys[2].interest_coverage, null, "no interest: coverage not meaningful");
});

test("levels lenders watch", () => {
  const s = S.start(company, "annual");
  const [y] = S.project(s, {g: -0.5, m: 0.05, da: 0.02, cx: 0, tx: 0.2, dd: 0, r: 0.08}, 1);
  // revenue 625, OI 31.25, EBITDA 43.75, net debt 600 -> 13.7x; coverage 31.25/56 < 3
  assert.deepStrictEqual(y.watch, ["leverage", "coverage"]);
  const [z] = S.project(s, {g: 0, m: -0.1, da: 0.02, cx: 0, tx: 0, dd: 0, r: 0.05}, 1);
  assert.strictEqual(z.net_debt_to_ebitda, null); assert.ok(z.watch.includes("leverage"), "negative EBITDA with net debt");
});

test("TTM start and presets", () => {
  const s = S.start(company, "ttm");
  assert.strictEqual(s.end, "2026-09-30"); assert.strictEqual(s.debt, 700);
  const p = S.presets(S.baseInputs(company));
  assert.deepStrictEqual(Object.keys(p), ["base", "down", "long", "up"]);
  close(p.down.inputs.y1, -0.10, "downside year 1 cut"); close(p.down.inputs.g, 0.11, "downside keeps base growth after year 1");
  close(p.down.inputs.m, 0.17, "downside margin");
  close(p.long.inputs.g, 0.01, "prolonged downturn growth"); close(p.long.inputs.m, 0.17, "prolonged downturn margin");
  assert.strictEqual(p.long.inputs.y1, null);
  close(p.up.inputs.g, 0.21, "upside growth"); close(p.up.inputs.m, 0.22, "upside margin");
  close(p.up.inputs.tx, p.base.inputs.tx, "other inputs unchanged");
  for (const x of Object.values(p)) assert.ok(x.what.length > 10 && !x.what.includes("\n"), "one-line description");
});

test("downside: one-time 10% cut, then base growth; prolonged: lower growth every year", () => {
  const s = S.start(company, "annual");
  const p = S.presets(S.baseInputs(company));
  const down = S.project(s, p.down.inputs, 3), long = S.project(s, p.long.inputs, 3);
  close(down[0].revenue, 1250 * 0.9, "year 1 is 10% below the latest actual");
  close(down[1].revenue, 1250 * 0.9 * 1.11, "year 2 at base growth"); close(down[2].revenue, 1250 * 0.9 * 1.11 ** 2, "year 3 at base growth");
  close(long[2].revenue, 1250 * 1.01 ** 3, "prolonged: base growth less 10 points each year");
  close(down[2].operating_income, down[2].revenue * 0.17, "margin 3 points below base in year 3");
});

test("link encoding round-trips", () => {
  const inp = {g: 0.125, m: 0.2, da: 0.05, cx: 0.04, tx: 0.21, dd: -250e6, r: 0.0475};
  const text = S.encode(inp);
  assert.strictEqual(text, "g:12.5,m:20,da:5,cx:4,tx:21,dd:-250,r:4.75");
  const back = S.decode(text, {});
  for (const k of Object.keys(inp)) close(back[k], inp[k], k);
  assert.strictEqual(S.decode("g:abc,zz:5", {g: 0.1}).g, 0.1, "bad values keep the fallback");
  assert.strictEqual(S.encode({...inp, y1: -0.1}), "g:12.5,y1:-10,m:20,da:5,cx:4,tx:21,dd:-250,r:4.75");
  close(S.decode("g:12.5,y1:-10", {}).y1, -0.1, "year 1 cut from a link");
  assert.strictEqual(S.decode("g:12.5", {y1: -0.1}).y1, null, "a link without y1 follows growth");
});

test("reverse stress test: margin, revenue and borrowing at the levels lenders watch", () => {
  const s = S.start(company, "annual");  // revenue 1250, net debt 600, debt 700
  const inp = {g: 0, y1: -0.10, m: 0.20, da: 0.05, cx: 0.04, tx: 0.25, dd: 100, r: 0.05};
  const [r1, r2] = S.reverse(s, inp, 2);
  // Year 1: revenue 1125, net debt 700, EBITDA 1125 x 25% = 281.25
  close(r1.margin_for_leverage, 700 / (4 * 1125) - 0.05, "margin at 4x");
  const at = S.project(s, {...inp, m: r1.margin_for_leverage}, 1)[0];
  close(at.net_debt_to_ebitda, 4, "projecting at that margin gives exactly 4x");
  close(r1.margin_for_coverage, 3 * 0.05 * 750 / 1125, "margin at 3x coverage");
  close(S.project(s, {...inp, m: r1.margin_for_coverage}, 1)[0].interest_coverage, 3, "projecting at that margin gives exactly 3x");
  close(r1.revenue_for_leverage, 700 / (4 * 0.25), "revenue at 4x"); close(r1.revenue_change_for_leverage, 700 / 1250 - 1, "as a change");
  close(r1.max_borrowing, 4 * 281.25 - 600, "largest year 1 borrowing");
  close(S.project(s, {...inp, dd: r1.max_borrowing}, 1)[0].net_debt_to_ebitda, 4, "borrowing that much gives exactly 4x");
  close(S.project(s, {...inp, dd: r2.max_borrowing}, 2)[1].net_debt_to_ebitda, 4, "year 2 at constant borrowing gives exactly 4x");
  const cash = S.reverse({...s, net_debt: -50, debt: 50}, {...inp, dd: 0}, 1)[0];
  assert.strictEqual(cash.margin_for_leverage, null, "net cash: no margin reaches 4x");
});

test("sensitivity grid matches single projections", () => {
  const s = S.start(company, "annual");
  const inp = {g: 0.05, y1: null, m: 0.20, da: 0.05, cx: 0.04, tx: 0.25, dd: 0, r: 0.05};
  const g = S.grid(s, inp, "y1", [-0.1, 0], "m", [0.1, 0.2, 0.3], 1, "net_debt_to_ebitda");
  assert.strictEqual(g.length, 2); assert.strictEqual(g[0].length, 3);
  close(g[0][1], 600 / (1125 * 0.25), "y1 -10%, margin 20%");
  close(g[1][2], 600 / (1250 * 0.35), "y1 0%, margin 30%");
  const two = S.grid(s, inp, "g", [0.1], "dd", [50], 2, "net_debt");
  close(two[0][0], 700, "year 2 net debt after two years of 50");
});

test("implied rest of the fiscal year after reported quarters", () => {
  const q = (end, rev) => row(end, {revenue: rev});
  const c = {...company, quarterly: [q("2025-03-31", 300), q("2025-06-30", 310), q("2025-09-30", 320), q("2025-12-31", 320),
    q("2026-03-31", 330), q("2026-06-30", 340), q("2026-09-30", 350)]};
  const s = S.start(c, "annual");
  const r = S.impliedRest(c, s, 1125);
  assert.strictEqual(r.quarters, 3); close(r.ytd, 1020, "reported so far"); close(r.rest, 105, "left for Q4");
  close(r.restBefore, 1250 - 930, "same quarter a year earlier"); close(r.change, 105 / 320 - 1, "implied change");
  assert.strictEqual(S.impliedRest(c, S.start(c, "ttm"), 1125), null, "TTM start: nothing to check");
});

test("which inputs can move an output", () => {
  const s = S.start(company, "annual");
  const inp = {g: 0.05, y1: -0.10, m: 0.20, da: 0.05, cx: 0.04, tx: 0.25, dd: 100, r: 0.05};
  assert.strictEqual(S.affects(s, inp, "g", 1, "net_debt_to_ebitda", 0.05), false, "growth cannot move year 1 under a year 1 override");
  assert.strictEqual(S.affects(s, inp, "g", 2, "net_debt_to_ebitda", 0.05), true, "but moves year 2");
  assert.strictEqual(S.affects(s, inp, "tx", 1, "net_debt_to_ebitda", 0.02), false, "tax does not enter leverage");
  assert.strictEqual(S.affects(s, inp, "cx", 1, "interest_coverage", 0.01), false, "capex does not enter coverage");
  assert.strictEqual(S.affects(s, inp, "r", 1, "interest_coverage", 0.01), true);
  assert.strictEqual(S.affects(s, inp, "tx", 1, "fcf", 0.02), true);
  assert.strictEqual(S.affects(s, {...inp, y1: null}, "y1", 1, "net_debt_to_ebitda", 0.05), true, "y1 unset centres on growth");
});

test("valuation: market cap, EV, multiples and implied prices", () => {
  const f = {shares: 100, net_debt: 500, ebitda: 250, revenue: 1000, net_income: 120, fcf: 90, eps_fy: 1.1};
  const v = S.valuation(f, 20, {ev_ebitda: 12, pe: 20});
  close(v.market_cap, 2000, "market cap"); close(v.ev, 2500, "EV"); close(v.ev_ebitda, 10, "EV/EBITDA");
  close(v.ev_revenue, 2.5, "EV/revenue"); close(v.pe, 2000 / 120, "P/E on net income"); close(v.pe_fy_eps, 20 / 1.1, "P/E on FY EPS");
  close(v.fcf_yield, 0.045, "FCF yield");
  close(v.price_at_ev_ebitda, (12 * 250 - 500) / 100, "price at target EV/EBITDA"); close(v.price_at_ev_ebitda_vs_price, 25 / 20 - 1, "vs price");
  close(v.price_at_pe, 24, "price at target P/E");
  close(S.valuation(f, v.price_at_ev_ebitda, {}).ev_ebitda, 12, "the implied price gives back the target multiple");
  const loss = S.valuation({...f, net_income: -5, ebitda: -1}, 20, {pe: 15, ev_ebitda: 8});
  assert.strictEqual(loss.pe, null); assert.strictEqual(loss.price_at_pe, null); assert.strictEqual(loss.ev_ebitda, null);
  assert.strictEqual(S.valuation(f, null, {}).market_cap, null, "no price, no market cap");
});

test("TTM flows with the latest reported net debt when only TTM net debt is missing", () => {
  const c = {...company, ttm: [row("2026-06-30", {revenue: 1290, operating_income: 280, cash: 110, net_debt: 590}),
                               row("2026-09-30", {revenue: 1300, operating_income: 290, cash: 120, d_and_a: 65})]};
  const s = S.startWithLatestBalance(c, "ttm");
  assert.deepStrictEqual(s.missing, []); assert.strictEqual(s.revenue, 1300, "TTM flows");
  assert.strictEqual(s.net_debt, 590); assert.strictEqual(s.cash, 110); assert.strictEqual(s.debt, 700); assert.strictEqual(s.balance_end, "2026-06-30");
  const noRev = {...c, ttm: [row("2026-09-30", {operating_income: 290, cash: 120})]};
  assert.ok(S.startWithLatestBalance(noRev, "ttm").missing.includes("revenue"), "missing revenue still falls back to the fiscal year");
});

let failed = 0;
for (const [name, fn] of tests) {
  try { fn(); console.log("ok   " + name); }
  catch (e) { failed++; console.log("FAIL " + name + "\n     " + e.message); }
}
console.log(`${tests.length - failed}/${tests.length} scenario tests passed`);
process.exit(failed ? 1 : 0);
