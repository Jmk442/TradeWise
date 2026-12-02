import { useEffect, useRef, useState } from "react";
import { ResponsiveContainer, LineChart, Line, XAxis, YAxis, Tooltip, Legend } from "recharts";
import { Input } from "@/components/ui/input";
import { Button } from "@/components/ui/button";
import { Field, ErrorNote, Loading } from "@/components/Bits";
import { BrokerTicket } from "@/components/BrokerTicket";
import { useApp } from "@/context/AppContext";
import { api, errMsg, money, num, pct, signedMoney, stamp, tone } from "@/lib/api";

const colors = { breakout: "hsl(var(--primary))", crossover: "#e9ad54", hold: "#8f9bff", cash: "#a0a8b6" };
const initial = (market) => {
  const end = new Intl.DateTimeFormat("sv-SE", { timeZone: market === "ASX" ? "Australia/Sydney" : "America/New_York", year: "numeric", month: "2-digit", day: "2-digit" }).format(new Date());
  const start = new Date(`${end}T12:00:00Z`); start.setUTCDate(start.getUTCDate() - 180);
  return { start_date: start.toISOString().slice(0, 10), end_date: end, capital: "5000", fees_per_side: "0", slippage_pct: "0.05", stop_pct: "5", target_pct: "10" };
};
const Metric = ({ label, children }) => <div><dt className="text-xs text-muted-foreground">{label}</dt><dd className="num mt-1 font-semibold">{children}</dd></div>;

export const StrategyCompare = ({ initialTicker = "" }) => {
  const { market } = useApp();
  const [ticker, setTicker] = useState(initialTicker);
  const [f, setF] = useState(() => initial(market));
  const [result, setResult] = useState(null);
  const [error, setError] = useState(null);
  const [busy, setBusy] = useState(false);
  const [ticket, setTicket] = useState(null);
  const request = useRef(null);
  useEffect(() => {
    request.current?.abort(); setBusy(false); setResult(null); setTicket(null); setError(null);
    const dates = initial(market); setF((old) => ({ ...old, start_date: dates.start_date, end_date: dates.end_date }));
    return () => request.current?.abort();
  }, [market]);
  const set = (key) => (e) => setF({ ...f, [key]: e.target.value });
  const run = async (event) => {
    event.preventDefault(); setBusy(true); setError(null); setTicket(null); setResult(null);
    request.current?.abort(); const controller = new AbortController(); request.current = controller;
    try {
      const body = { ticker, market, ...f };
      for (const k of ["capital", "fees_per_side", "slippage_pct", "stop_pct", "target_pct"]) body[k] = num(f[k]);
      const response = await api.post("/strategies/compare", body, { signal: controller.signal });
      if (!controller.signal.aborted) setResult(response.data);
    } catch (e) { if (!controller.signal.aborted) setError(errMsg(e)); }
    finally { if (request.current === controller) setBusy(false); }
  };
  const series = result?.candles.map((c, i) => ({ date: c.date, ...Object.fromEntries(result.strategies.map((s) => [s.id, s.equity[i].return_pct])) }));
  return <div className="space-y-6" data-testid="strategy-compare">
    <div className="tw-card space-y-3">
      <div className="tw-eyebrow">Real prices. Explainable decisions.</div>
      <h2 className="font-heading text-2xl font-semibold">Same stock. Four ways to approach it.</h2>
      <p className="max-w-3xl text-sm text-muted-foreground">Compare two bullish trading methods with holding the stock and waiting in cash. See what each rule would have done, what it cost, and how much the account fell along the way. These daily strategies are swing-trading examples, not an intraday replay.</p>
      <p className="text-xs text-muted-foreground">The Bull's analyst opinions remain attributed in Follow. These tests use fixed TradeWise rules, with no invented trades or tuned winning settings.</p>
    </div>
    <form onSubmit={run} className="tw-card space-y-4">
      <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
        <Field label={`Ticker (${market})`}><Input aria-label="Comparison ticker" value={ticker} onChange={(e) => setTicker(e.target.value)} placeholder={market === "ASX" ? "BHP" : "AAPL"} className="h-11 uppercase" required /></Field>
        <Field label="Start date"><Input aria-label="Start date" type="date" value={f.start_date} onChange={set("start_date")} required /></Field>
        <Field label="End date"><Input aria-label="End date" type="date" value={f.end_date} onChange={set("end_date")} required /></Field>
        <Field label={`Starting cash (${market === "ASX" ? "AUD" : "USD"})`}><Input aria-label="Starting cash" type="number" min="1" step="any" value={f.capital} onChange={set("capital")} required /></Field>
      </div>
      <details><summary className="cursor-pointer text-sm text-primary">Costs and exit rules · change these to match your assumptions</summary>
        <div className="mt-3 grid grid-cols-2 gap-3 md:grid-cols-4">
          <Field label="Fee per side ($)"><Input aria-label="Comparison fee per side" type="number" min="0" step="any" value={f.fees_per_side} onChange={set("fees_per_side")} required /></Field>
          <Field label="Slippage per side (%)"><Input aria-label="Slippage per side" type="number" min="0" max="5" step="any" value={f.slippage_pct} onChange={set("slippage_pct")} required /></Field>
          <Field label="Stop below entry (%)"><Input aria-label="Stop below entry" type="number" min="0.01" max="99" step="any" value={f.stop_pct} onChange={set("stop_pct")} required /></Field>
          <Field label="Target above entry (%)"><Input aria-label="Target above entry" type="number" min="0.01" max="1000" step="any" value={f.target_pct} onChange={set("target_pct")} required /></Field>
        </div>
      </details>
      <p className="text-xs text-muted-foreground">Defaults are editable practice assumptions. Enter your broker's fee; zero does not mean your broker is free. Dividends, taxes, interest and FX are excluded.</p>
      <Button type="submit" className="h-11" disabled={busy || !ticker.trim()}>{busy ? "Comparing real prices…" : "Compare strategies"}</Button>
    </form>
    {busy && <Loading text="Fetching completed daily prices and applying each rule to the same window…" />}
    {error && <ErrorNote text={error} />}
    {result && <div className="space-y-5" data-testid="comparison-results">
      <div className="flex flex-wrap justify-between gap-3 text-sm">
        <p><strong>{result.symbol} · {result.currency}</strong> · {result.actual_start} to {result.actual_end} · {result.sessions} completed sessions</p>
        <p className="text-xs text-muted-foreground">{result.source} · retrieved {stamp(result.fetched_at)}</p>
      </div>
      <p className="text-xs text-muted-foreground">This result uses the settings submitted above: {money(result.inputs.capital, result.currency)} starting cash, {money(result.inputs.fees_per_side, result.currency)} per side, {result.inputs.slippage_pct}% slippage, {result.inputs.stop_pct}% stop and {result.inputs.target_pct}% target. Historical results describe this sample, not the next trade.</p>
      <div className="tw-card">
        <h3 className="mb-4 font-heading font-semibold">Account change after modeled costs</h3>
        <div className="h-64" role="img" aria-label="Strategy account returns over the selected historical dates">
          <ResponsiveContainer><LineChart data={series} margin={{ top: 5, right: 12, bottom: 0, left: 0 }}>
            <XAxis dataKey="date" minTickGap={65} tick={{ fontSize: 11 }} tickFormatter={(d) => d.slice(5)} />
            <YAxis tick={{ fontSize: 11 }} tickFormatter={(v) => `${v}%`} />
            <Tooltip formatter={(v, name) => [`${Number(v).toFixed(2)}%`, name]} contentStyle={{ background: "hsl(var(--popover))", border: "1px solid hsl(var(--border))", borderRadius: 8 }} />
            <Legend />{result.strategies.map((s) => <Line key={s.id} type="linear" dataKey={s.id} name={s.name} stroke={colors[s.id]} dot={false} strokeWidth={2} isAnimationActive={false} />)}
          </LineChart></ResponsiveContainer>
        </div>
      </div>
      <div className="grid gap-4 md:grid-cols-2">
        {result.strategies.map((s) => <article key={s.id} className="tw-card space-y-4" data-testid={`strategy-${s.id}`}>
          <div className="flex items-center gap-2"><span className="h-2.5 w-2.5 rounded-full" style={{ background: colors[s.id] }} /><h3 className="font-heading text-lg font-semibold">{s.name}</h3></div>
          <p className="text-sm text-muted-foreground">{s.rule}</p>
          <dl className="grid grid-cols-2 gap-4">
            <Metric label="Net change"><span className={tone(s.net_pnl)}>{signedMoney(s.net_pnl, result.currency)} · {pct(s.return_pct)}</span></Metric>
            <Metric label="Ending cash">{money(s.ending_cash, result.currency)}</Metric>
            <Metric label="Largest fall from a closing peak">{s.max_drawdown_pct.toFixed(2)}%</Metric>
            <Metric label="Completed trades">{s.trade_count} · {s.winning_trades} profitable</Metric>
            <Metric label="Fees + modeled slippage">{money(s.fees + s.slippage, result.currency)}</Metric>
            <Metric label="Difference from holding">{s.vs_hold_pct_points > 0 ? "+" : ""}{s.vs_hold_pct_points.toFixed(2)} percentage points</Metric>
          </dl>
          <p className="border-t pt-3 text-sm">{s.lesson}</p>
          <p className="text-sm text-muted-foreground">{s.review}</p>
          {s.id !== "cash" && !s.trade_count && <p className="text-xs text-muted-foreground">No funded trade met this rule in the selected window. No entry has been invented.</p>}
          {!!s.ambiguous_bars && <p className="text-xs text-warn">{s.ambiguous_bars} bar(s) touched both exit levels; the stop was assumed first.</p>}
          {!!s.trades.length && <details><summary className="cursor-pointer text-sm text-primary">Inspect every simulated trade</summary>
            <div className="mt-3 space-y-3">{s.trades.map((t, i) => <div key={`${t.entry_date}-${i}`} className="rounded-lg bg-secondary p-3 text-xs space-y-1">
              <p>{t.signal_date ? `Signal close ${t.signal_date} → ` : "Benchmark → "}Entry {t.entry_date} · {t.quantity} shares at {money(t.entry_price, result.currency)}</p>
              <p>Exit {t.exit_date} at {money(t.exit_price, result.currency)} · {t.exit_reason}</p>
              <p className={tone(t.net_pnl)}>After costs: {signedMoney(t.net_pnl, result.currency)}</p>
            </div>)}</div>
          </details>}
          {s.id !== "cash" && <Button variant="outline" onClick={() => setTicket(s)}>Prepare broker details</Button>}
        </article>)}
      </div>
      <details className="tw-card"><summary className="cursor-pointer font-heading font-semibold">How this comparison was calculated</summary>
        <ul className="mt-4 list-disc space-y-2 pl-5 text-sm text-muted-foreground">{result.assumptions.map((a) => <li key={a}>{a}</li>)}</ul>
        <div className="mt-4 space-y-2 text-sm">{result.references.map((r) => <p key={r.url}><a href={r.url} target="_blank" rel="noreferrer" className="text-primary underline">{r.title}</a></p>)}</div>
      </details>
    </div>}
    {ticket && <BrokerTicket result={result} method={ticket} onClose={() => setTicket(null)} />}
  </div>;
};
