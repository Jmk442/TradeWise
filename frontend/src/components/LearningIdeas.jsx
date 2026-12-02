import { useCallback, useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { Button } from "@/components/ui/button";
import { Section, Loading, ErrorNote, Empty } from "@/components/Bits";
import { TradeDialog } from "@/components/TradeDialog";
import { api, errMsg, money, pct, stamp } from "@/lib/api";

export const LearningIdeas = ({ market }) => {
  const [data, setData] = useState(null);
  const [error, setError] = useState(null);
  const [busy, setBusy] = useState(false);
  const [practice, setPractice] = useState(null);
  const [limit, setLimit] = useState(3);
  const load = useCallback(async (signal) => {
    try {
      const result = await api.get("/learning/ideas", { params: { market, limit }, signal });
      setData(result.data);
      setError(null);
    } catch (e) { if (!signal?.aborted) setError(errMsg(e)); }
  }, [market, limit]);

  useEffect(() => {
    const controller = new AbortController();
    setData(null);
    const refresh = () => load(controller.signal);
    refresh();
    const interval = setInterval(refresh, 120000);
    return () => { controller.abort(); clearInterval(interval); };
  }, [load]);

  const sync = async () => {
    setBusy(true);
    try { await api.post("/learning/sync"); await load(); }
    catch (e) { setError(errMsg(e)); }
    finally { setBusy(false); }
  };

  const startPractice = (idea) => {
    const time = new Intl.DateTimeFormat("sv-SE", {
      timeZone: market === "ASX" ? "Australia/Sydney" : "America/New_York",
      year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit",
    }).format(new Date()).replace(" ", "T");
    setPractice({ kind: "simulated", learning_id: idea.id, ticker: idea.ticker, market: idea.market,
      direction: "long", entry_price: "", quantity: "", entry_time: time,
      notes: `Learning from ${idea.source_name}. Published view: ${idea.stance}. ${idea.source_url}` });
  };

  return (
    <Section title="Learn from written stock ideas" testid="learning-ideas"
      action={<Button variant="outline" disabled={busy} onClick={sync} className="h-11">{busy ? "Checking sources…" : "Check sources"}</Button>}>
      <p className="mb-4 max-w-3xl text-sm text-muted-foreground">
        Start with a few recent ideas and the market checks beside them. Sources are checked every 10 minutes and delayed prices every 2 minutes while TradeWise is running. Read the evidence, explain your own view,
        then try a practice decision. Open <Link to="/trades" className="text-primary underline">My Trades</Link> to review its progress.
      </p>
      {error && <ErrorNote text={error} />}
      {data?.sources.filter((s) => s.region === (market === "ASX" ? "AU" : "US")).map((source) => (
        <div key={source.name} className="mb-3 text-xs text-muted-foreground" role="status">
          {source.name} · {source.sync?.succeeded_at ? `Last imported ${stamp(source.sync.succeeded_at)}` : "Waiting for the first import"}
          {source.sync?.error && <ErrorNote text={source.sync.error} />}
        </div>
      ))}
      {!data && !error && <Loading text="Loading written ideas…" />}
      {data && !data.items.length && <Empty>Written ideas will appear after a successful import. Keep a text source followed and use Check sources to check its connection.</Empty>}
      <div className="space-y-4">
        {data?.items.map((idea) => (
          <article key={idea.id} className="tw-card space-y-3" data-testid="learning-idea">
            <div className="flex flex-wrap items-baseline justify-between gap-2">
              <h3 className="font-heading text-lg font-semibold">{idea.ticker} <span className="text-sm font-normal text-muted-foreground">{idea.company || idea.market}</span></h3>
              <span className="text-xs text-muted-foreground">{idea.source_kind} · {idea.historical ? "Older example" : "For review"}</span>
            </div>
            <p className="text-sm">{idea.headline}</p>
            <p className="text-xs text-muted-foreground">
              {idea.source_name}{idea.analyst ? ` · ${idea.analyst}` : ""} · {stamp(idea.published_at)}
              {idea.stance !== "watch" && <span> · Published opinion <strong className="capitalize">{idea.stance}</strong></span>}
            </p>
            {idea.excerpt && <p className="text-sm text-muted-foreground">{idea.excerpt}</p>}
            <p className="text-sm"><strong>Why it appeared.</strong> {idea.lesson.why}</p>
            <p className="text-xs text-muted-foreground">{idea.lesson.source_context}</p>
            {idea.review && <div className="space-y-3 border-t pt-3">
              <p className="text-sm font-medium">{idea.review.status === "ready" ? "Market checks completed" : "Market checks need more data"} · <span className="text-xs font-normal text-muted-foreground">{stamp(idea.review.checked_at)}</span></p>
              {idea.review.observations.map((check) => <div key={check.observation} className="text-sm">
                <p>{check.observation}</p><p className="mt-1 text-muted-foreground">{check.meaning}</p>
              </div>)}
              {idea.review.missing.map((item) => <p key={item} className="text-sm text-warn">{item}</p>)}
              <p className="text-sm">{idea.review.conclusion}</p>
            </div>}
            <div className="flex flex-wrap gap-x-6 gap-y-2 text-xs">
              <span>First observed {money(idea.baseline?.price, idea.currency)} · {stamp(idea.baseline?.as_of)}</span>
              <span>Latest delayed {money(idea.latest_price, idea.currency)} · {stamp(idea.latest_price_at)}</span>
              {idea.feedback.change_pct != null && <span>Price change {pct(idea.feedback.change_pct)}</span>}
            </div>
            <details className="text-sm">
              <summary className="cursor-pointer text-primary">What to look for and what happened</summary>
              <ol className="mt-3 list-decimal space-y-2 pl-5">
                {idea.lesson.look_for.map((step) => <li key={step}>{step}</li>)}
              </ol>
              <p className="mt-4">{idea.feedback.message}</p>
              <p className="mt-2 text-muted-foreground">{idea.lesson.next_step}</p>
            </details>
            <div className="flex flex-wrap items-center gap-4 border-t pt-3">
              <a href={idea.source_url} target="_blank" rel="noreferrer" className="text-sm text-primary underline">Read the original</a>
              <Link to={`/analyse?ticker=${encodeURIComponent(idea.ticker)}`} className="text-sm text-primary underline">Explore the full analysis</Link>
              <Link to={`/analyse?mode=compare&ticker=${encodeURIComponent(idea.ticker)}`} className="text-sm text-primary underline">Compare strategies</Link>
              <Button variant="secondary" disabled={idea.review?.status === "needs_data"} onClick={() => startPractice(idea)} className="h-11">Make a practice decision</Button>
            </div>
          </article>
        ))}
      </div>
      {data?.items.length >= limit && limit < 30 && <Button variant="outline" onClick={() => setLimit((value) => value + 3)} className="mt-4 h-11">Study three more ideas</Button>}
      <TradeDialog open={!!practice} onOpenChange={(open) => !open && setPractice(null)} prefill={practice} />
    </Section>
  );
};
