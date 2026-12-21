// Scenario math for the company page: an illustrative 1-3 year projection from the latest
// fiscal year or trailing twelve months. Pure functions, shared by the page and the tests
// (tests/scenario_test.js runs them under Node).
//
// Each projected year:
//   revenue          = prior revenue x (1 + growth); year 1 uses the year 1 revenue change when set
//   operating income = revenue x operating margin
//   D&A, capex       = revenue x their % of revenue
//   EBITDA           = operating income + D&A
//   debt             = prior debt + change in debt (never below zero)
//   interest         = rate x average of opening and closing debt
//   tax              = tax rate x (operating income - interest), nothing when that is negative
//   free cash flow   = EBITDA - interest - tax - capex (no working capital change)
//   net debt         = prior net debt + the change in debt (cash held at its starting level)
//   net debt/EBITDA  = net debt / EBITDA (not meaningful when EBITDA is zero or negative)
//   coverage         = operating income / interest (not meaningful when there is no interest)
(function (root) {
  "use strict";

  // Percent inputs are stored as fractions; slider ranges are in percent.
  const INPUTS = [
    {key: "g", label: "Revenue growth", unit: "pct", min: -30, max: 40, step: 0.5, per: "per year"},
    // Optional: year 1's revenue change when it differs from the growth rate (the Downside's cut).
    {key: "y1", label: "Year 1 revenue change", unit: "pct", min: -30, max: 40, step: 0.5, optional: true},
    {key: "m", label: "Operating margin", unit: "pct", min: -20, max: 60, step: 0.5},
    {key: "da", label: "D&A % of revenue", unit: "pct", min: 0, max: 30, step: 0.5},
    {key: "cx", label: "Capex % of revenue", unit: "pct", min: 0, max: 40, step: 0.5},
    {key: "tx", label: "Tax rate", unit: "pct", min: 0, max: 40, step: 0.5},
    {key: "dd", label: "Change in debt", unit: "usd", per: "per year"},
    {key: "r", label: "Interest rate on debt", unit: "pct", min: 0, max: 15, step: 0.25},
  ];
  const WATCH = {leverage: 4, coverage: 3};
  const STATUTORY_TAX = 0.21;
  const DEFAULT_RATE = 0.05;

  const val = (row, key) => row && row.metrics && row.metrics[key] ? row.metrics[key].v : null;
  const num = v => typeof v === "number" && isFinite(v);
  const mean = xs => xs.reduce((a, b) => a + b, 0) / xs.length;

  // The starting point: the latest fiscal year ("annual") or trailing twelve months ("ttm").
  function start(company, basis) {
    const rows = company[basis] || [];
    const row = rows[rows.length - 1];
    if (!row) return null;
    const revenue = val(row, "revenue");
    let oi = val(row, "operating_income");
    if (oi === null && num(revenue) && num(val(row, "operating_margin"))) oi = revenue * val(row, "operating_margin");
    const cash = val(row, "cash"), netDebt = val(row, "net_debt");
    const s = {
      basis, end: row.end, revenue, operating_income: oi, d_and_a: val(row, "d_and_a"), ebitda: val(row, "ebitda"),
      capex: val(row, "capex"), fcf: val(row, "fcf"), cash, net_debt: netDebt, interest: val(row, "interest_expense"),
      net_debt_to_ebitda: val(row, "net_debt_to_ebitda"), interest_coverage: val(row, "interest_coverage"),
      // Debt that carries the interest: net debt plus cash, so finance-arm debt stays out as it does in net debt.
      debt: num(netDebt) && num(cash) ? netDebt + cash : null,
    };
    s.missing = ["revenue", "operating_income", "net_debt"].filter(k => !num(s[k]));
    return s;
  }

  // TTM flows with the latest reported net debt, when TTM lacks only net debt: the balance
  // sheet at an earlier date (`balance_end`, at most 400 days before), from the latest TTM or
  // fiscal-year row that has it.
  function startWithLatestBalance(company, basis) {
    const s = start(company, basis);
    if (!s || s.missing.length !== 1 || s.missing[0] !== "net_debt") return s;
    const rows = [...(company.ttm || []), ...(company.annual || [])].filter(r => num(val(r, "net_debt")) && num(val(r, "cash")))
      .sort((a, b) => a.end < b.end ? 1 : -1);
    const r = rows[0];
    // Only a balance sheet from the last 400 days; an older one would misstate leverage.
    if (!r || (Date.parse(s.end) - Date.parse(r.end)) / 864e5 > 400) return s;
    const cash = val(r, "cash"), nd = val(r, "net_debt");
    Object.assign(s, {net_debt: nd, cash, debt: nd + cash, balance_end: r.end, missing: []});
    s.net_debt_to_ebitda = num(s.ebitda) && s.ebitda > 0 ? nd / s.ebitda : null;
    return s;
  }

  // Base inputs: each the average of the last three fiscal years that report it.
  function baseInputs(company) {
    const rows = (company.annual || []).slice(-4);
    const last3 = rows.slice(-3);
    const avg = (fn, fallback, why) => {
      const xs = last3.map(fn).filter(num);
      return xs.length ? {v: mean(xs), years: xs.length} : {v: fallback, years: 0, note: why};
    };
    const ratio = (a, b) => r => num(val(r, a)) && num(val(r, b)) && val(r, b) !== 0 ? val(r, a) / val(r, b) : null;
    const out = {
      g: avg(r => val(r, "revenue_growth"), 0, "no growth history; set to 0%"),
      m: avg(r => val(r, "operating_margin"), null, "no operating margin reported"),
      da: avg(ratio("d_and_a", "revenue"), 0, "no D&A reported; set to 0%"),
      cx: avg(r => val(r, "capex_to_revenue"), 0, "no capex reported; set to 0%"),
      tx: avg(r => val(r, "tax_rate"), STATUTORY_TAX, "no usable effective rate; 21% US statutory rate"),
    };
    // Change in debt: average yearly change in debt over up to three years.
    // Debt as the projection carries it: net debt plus cash, so a finance arm's debt (left out of
    // net debt) stays out of the borrowing trend and the interest rate too.
    const debtOf = r => num(val(r, "net_debt")) && num(val(r, "cash")) ? val(r, "net_debt") + val(r, "cash") : val(r, "total_debt");
    const debts = rows.map(r => ({end: r.end, v: debtOf(r)})).filter(d => num(d.v));
    if (debts.length >= 2) {
      const first = debts[0], last = debts[debts.length - 1];
      const years = Math.max(1, Math.round((Date.parse(last.end) - Date.parse(first.end)) / 3.156e10));
      out.dd = {v: (last.v - first.v) / years, years};
    } else out.dd = {v: 0, years: 0, note: "no debt history; set to no change"};
    // Interest rate: interest expense over average debt for the year.
    const rates = [];
    for (let i = Math.max(1, rows.length - 3); i < rows.length; i++) {
      const d0 = debtOf(rows[i - 1]), d1 = debtOf(rows[i]), it = val(rows[i], "interest_expense");
      if (num(d0) && num(d1) && num(it) && d0 + d1 > 0) rates.push(it / ((d0 + d1) / 2));
    }
    const sane = rates.filter(x => x >= 0 && x <= 0.2);
    out.r = sane.length ? {v: mean(sane), years: sane.length} : {v: DEFAULT_RATE, years: 0, note: "no usable history; 5% placeholder"};
    return out;
  }

  function presets(base) {
    const b = {...Object.fromEntries(Object.entries(base).map(([k, x]) => [k, x.v])), y1: null};
    return {
      base: {label: "Base", what: "Each input at its 3-year average.", inputs: b},
      down: {label: "Downside", what: "Revenue cut 10% in year 1 from the latest actuals, then base growth; operating margin 3 points below base in every year.",
             inputs: {...b, y1: -0.10, m: b.m - 0.03}},
      long: {label: "Prolonged downturn", what: "Revenue growth 10 points below base in every year; operating margin 3 points below base.",
             inputs: {...b, g: b.g - 0.10, m: b.m - 0.03}},
      up: {label: "Upside", what: "Revenue growth 10 points above base in every year; operating margin 2 points above base.",
           inputs: {...b, g: b.g + 0.10, m: b.m + 0.02}},
    };
  }

  function project(s, inp, years) {
    const out = [];
    let rev = s.revenue, debt = num(s.debt) ? s.debt : 0, nd = s.net_debt;
    for (let y = 1; y <= years; y++) {
      rev = rev * (1 + (y === 1 && num(inp.y1) ? inp.y1 : inp.g));
      const oi = rev * inp.m, da = rev * inp.da, capex = rev * inp.cx, ebitda = oi + da;
      const newDebt = Math.max(0, debt + inp.dd);
      const interest = inp.r * (debt + newDebt) / 2;
      const tax = Math.max(0, oi - interest) * inp.tx;
      nd = nd + (newDebt - debt);
      debt = newDebt;
      const row = {
        year: y, revenue: rev, operating_income: oi, d_and_a: da, ebitda, capex, interest, tax,
        fcf: ebitda - interest - tax - capex, debt, net_debt: nd,
        net_debt_to_ebitda: ebitda > 0 ? nd / ebitda : null,
        interest_coverage: interest > 0 ? oi / interest : null,
      };
      row.watch = watch(row);
      out.push(row);
    }
    return out;
  }

  // Levels lenders watch: net debt above 4x EBITDA, or operating income under 3x interest.
  function watch(row) {
    const w = [];
    if (row.net_debt_to_ebitda !== null && row.net_debt_to_ebitda > WATCH.leverage) w.push("leverage");
    if (row.ebitda <= 0 && row.net_debt > 0) w.push("leverage");
    if (row.interest_coverage !== null && row.interest_coverage < WATCH.coverage) w.push("coverage");
    return w;
  }


  // Reverse stress test: for each projected year, holding the other inputs, the operating margin,
  // revenue and constant yearly borrowing at which net debt / EBITDA reaches 4x, and the margin at
  // which coverage falls to 3x. Net debt does not depend on revenue or margin (cash is held flat),
  // and interest does not depend on margin, so each answer is exact.
  function reverse(s, inp, years) {
    return project(s, inp, years).map(y => {
      const nd = y.net_debt, L = WATCH.leverage, unit = inp.m + inp.da;
      const out = {year: y.year, net_debt: y.net_debt, revenue: y.revenue};
      out.margin_for_leverage = nd > 0 && y.revenue > 0 ? nd / (L * y.revenue) - inp.da : null;
      out.margin_for_coverage = y.interest > 0 && y.revenue > 0 ? WATCH.coverage * y.interest / y.revenue : null;
      out.revenue_for_leverage = nd > 0 && unit > 0 ? nd / (L * unit) : null;
      out.revenue_change_for_leverage = out.revenue_for_leverage !== null ? out.revenue_for_leverage / s.revenue - 1 : null;
      // Constant borrowing d each year: net debt in year y = start net debt + y x d (debt cannot go
      // below zero, which only binds when repaying, below this answer), so d <= (4 x EBITDA - start net debt) / y.
      out.max_borrowing = y.ebitda > 0 ? (L * y.ebitda - s.net_debt) / y.year : null;
      return out;
    });
  }

  // Sensitivity grid: `metric` in `year` for every pair of row and column input values.
  function grid(s, inp, rowKey, rowVals, colKey, colVals, year, metric) {
    return rowVals.map(rv => colVals.map(cv => {
      const ys = project(s, {...inp, [rowKey]: rv, [colKey]: cv}, year);
      return ys[year - 1][metric];
    }));
  }

  // What year 1 implies for the rest of the fiscal year already partly reported, when the start
  // is a fiscal year and 10-Qs after it exist: year 1 revenue less revenue reported so far,
  // against the same quarters a year earlier.
  function impliedRest(company, s, year1Revenue) {
    if (s.basis !== "annual") return null;
    const q = (company.quarterly || []).filter(r => num(val(r, "revenue")));
    const fyEnd = Date.parse(s.end), day = 864e5;
    const after = q.filter(r => Date.parse(r.end) > fyEnd && Date.parse(r.end) < fyEnd + 380 * day);
    if (!after.length || after.length >= 4) return null;
    const before = after.map(r => q.find(p => Math.abs(Date.parse(r.end) - 365.25 * day - Date.parse(p.end)) <= 20 * day));
    if (before.some(p => !p)) return null;
    const ytd = after.reduce((a, r) => a + val(r, "revenue"), 0);
    const ytdBefore = before.reduce((a, r) => a + val(r, "revenue"), 0);
    const rest = year1Revenue - ytd, restBefore = s.revenue - ytdBefore;
    return {through: after[after.length - 1].end, quarters: after.length, ytd, rest, restBefore,
            change: restBefore > 0 ? rest / restBefore - 1 : null};
  }


  // Whether changing input `key` moves `metric` in `year`, holding the rest (for the sensitivity grid).
  function affects(s, inp, key, year, metric, step) {
    const at = v => { const ys = project(s, {...inp, [key]: v}, year); return ys[year - 1][metric]; };
    const v0 = key === "y1" && !num(inp.y1) ? inp.g : inp[key];
    const a = at(v0 - step), b = at(v0 + step);
    if (a === null && b === null) return false;
    return a === null || b === null || Math.abs(a - b) > 1e-9 * Math.max(1, Math.abs(a));
  }

  // Valuation from a share price the user enters: market cap on diluted shares, enterprise value
  // with net debt, multiples on the figures given, and the price implied by target multiples.
  function valuation(f, price, targets) {
    const t = targets || {};
    const out = {};
    out.market_cap = num(price) && num(f.shares) && f.shares > 0 ? price * f.shares : null;
    out.ev = num(out.market_cap) && num(f.net_debt) ? out.market_cap + f.net_debt : null;
    const per = (a, b) => num(a) && num(b) && b > 0 ? a / b : null;
    out.ev_ebitda = per(out.ev, f.ebitda);
    out.ev_revenue = per(out.ev, f.revenue);
    out.pe = per(out.market_cap, f.net_income);
    out.pe_fy_eps = per(price, f.eps_fy);
    out.fcf_yield = num(out.market_cap) && out.market_cap > 0 && num(f.fcf) ? f.fcf / out.market_cap : null;
    out.price_at_ev_ebitda = num(t.ev_ebitda) && num(f.ebitda) && f.ebitda > 0 && num(f.net_debt) && f.shares > 0
      ? (t.ev_ebitda * f.ebitda - f.net_debt) / f.shares : null;
    out.price_at_pe = num(t.pe) && num(f.net_income) && f.net_income > 0 && f.shares > 0 ? t.pe * f.net_income / f.shares : null;
    for (const k of ["price_at_ev_ebitda", "price_at_pe"])
      out[k + "_vs_price"] = num(out[k]) && num(price) && price > 0 ? out[k] / price - 1 : null;
    return out;
  }

  // Link encoding: percent inputs in percent with up to 2 decimals, debt change in $ millions.
  function encode(inp) {
    return INPUTS.filter(d => !d.optional || num(inp[d.key])).map(d => `${d.key}:${+(d.unit === "usd" ? inp[d.key] / 1e6 : inp[d.key] * 100).toFixed(2)}`).join(",");
  }
  function decode(text, fallback) {
    const out = {...fallback};
    // A link without an optional input leaves it unset.
    if (String(text || "")) INPUTS.filter(d => d.optional).forEach(d => { out[d.key] = null; });
    for (const part of String(text || "").split(",")) {
      const [k, raw] = part.split(":");
      const d = INPUTS.find(x => x.key === k);
      const v = parseFloat(raw);
      if (d && isFinite(v)) out[k] = d.unit === "usd" ? v * 1e6 : v / 100;
    }
    return out;
  }

  const api = {INPUTS, WATCH, STATUTORY_TAX, DEFAULT_RATE, start, startWithLatestBalance, baseInputs, presets, project, watch, reverse, grid, impliedRest, affects, valuation, encode, decode};
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.Scenario = api;
})(typeof window !== "undefined" ? window : globalThis);
