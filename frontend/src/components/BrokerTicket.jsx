import { useState } from "react";
import { toast } from "sonner";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { Button } from "@/components/ui/button";
import { Field } from "@/components/Bits";
import { money, num, stamp } from "@/lib/api";
import { buildBrokerTicket } from "@/lib/brokerTicket";

export const BrokerTicket = ({ result, method, onClose }) => {
  const [f, setF] = useState({ entry: "", quantity: "", stop: "", target: "", reason: "", fees: String(result.inputs.fees_per_side) });
  const set = (key) => (e) => setF({ ...f, [key]: e.target.value });
  let ticket = null, error = null;
  try { ticket = buildBrokerTicket({ ticker: result.ticker, market: result.market, currency: result.currency,
    limitPrice: num(f.entry), quantity: num(f.quantity), stop: num(f.stop), target: num(f.target), fees: num(f.fees),
    reason: f.reason, strategy: method.name, quote: result.quote }); }
  catch (e) { error = e.message; }
  const copy = async () => {
    try { await navigator.clipboard.writeText(ticket.text); toast.success("Trade plan copied. Review it in your broker before placing an order."); }
    catch { toast.error("Clipboard unavailable. Use Download plan instead."); }
  };
  const download = () => {
    const url = URL.createObjectURL(new Blob([ticket.text], { type: "text/plain;charset=utf-8" }));
    const link = document.createElement("a"); link.href = url; link.download = `TradeWise-${result.ticker}-trade-plan.txt`;
    document.body.appendChild(link); link.click(); link.remove(); setTimeout(() => URL.revokeObjectURL(url), 1000);
  };
  return <Dialog open onOpenChange={(open) => !open && onClose()}>
    <DialogContent className="max-h-[90vh] overflow-y-auto sm:max-w-xl" data-testid="broker-ticket">
      <DialogHeader><DialogTitle className="font-heading">Prepare broker details</DialogTitle>
        <DialogDescription>Write a current plan for {result.ticker} on {result.market}. Copy or download the details, then review and enter them yourself at your broker.</DialogDescription></DialogHeader>
      <p className="text-sm text-muted-foreground">Method studied: {method.name}. Latest delayed quote: {money(result.quote?.price, result.currency)} · {stamp(result.quote?.as_of)}. Enter your own current limit; past simulation prices are not carried over.</p>
      <div className="grid grid-cols-2 gap-3">
        <Field label={`Buy limit (${result.currency})`}><Input aria-label="Buy limit" type="number" min="0" step="any" value={f.entry} onChange={set("entry")} /></Field>
        <Field label="Whole shares"><Input aria-label="Whole shares" type="number" min="1" step="1" value={f.quantity} onChange={set("quantity")} /></Field>
        <Field label="Planned stop (optional)"><Input aria-label="Planned stop" type="number" min="0" step="any" value={f.stop} onChange={set("stop")} /></Field>
        <Field label="Planned target (optional)"><Input aria-label="Planned target" type="number" min="0" step="any" value={f.target} onChange={set("target")} /></Field>
        <Field label={`Assumed fee per side (${result.currency})`}><Input aria-label="Assumed fee per side" type="number" min="0" step="any" value={f.fees} onChange={set("fees")} /></Field>
        <p className="self-end pb-2 text-xs text-muted-foreground">Buy · Limit · Day<br />Confirm availability and order rules with your broker.</p>
      </div>
      <Field label="My reason for considering this trade"><Textarea aria-label="My trade reasoning" value={f.reason} onChange={set("reason")} rows={3} /></Field>
      {ticket ? <div className="rounded-lg bg-secondary p-3 text-sm space-y-2" role="status">
        <p>Estimated entry cash: <strong>{money(ticket.entryCash, result.currency)}</strong></p>
        <p>Loss at planned stop, including assumed round-trip fees: <strong>{money(ticket.risk, result.currency)}</strong></p>
        <p className="text-xs text-muted-foreground">This estimate excludes gaps, slippage, FX, taxes and other charges. A stop can fill at a worse price.</p>
      </div> : <p className="text-sm text-muted-foreground" role="status">{error}</p>}
      <div className="flex gap-3"><Button disabled={!ticket} onClick={copy}>Copy plan</Button><Button variant="outline" disabled={!ticket} onClick={download}>Download plan</Button></div>
      <p className="text-xs text-muted-foreground">No broker connection or order submission. Confirm the exchange, live bid/ask, price, quantity and charges at the broker.</p>
    </DialogContent>
  </Dialog>;
};
