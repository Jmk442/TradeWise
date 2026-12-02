// A human-readable plan. This format is deliberately separate from broker order APIs.
export const buildBrokerTicket = ({ ticker, market, currency, limitPrice, quantity, stop, target, fees = 0, reason = "", strategy = "Own plan", quote }) => {
  if (typeof ticker !== "string" || !/^[A-Z0-9][A-Z0-9.-]{0,9}$/.test(ticker)
      || !["ASX", "US"].includes(market) || currency !== (market === "ASX" ? "AUD" : "USD")) throw new Error("A confirmed ticker, market and matching currency are required.");
  if (!Number.isFinite(limitPrice) || limitPrice <= 0 || !Number.isSafeInteger(quantity) || quantity < 1
      || !Number.isFinite(fees) || fees < 0 || !Number.isFinite(limitPrice * quantity)) throw new Error("Enter a positive limit price, whole-share quantity and valid fee.");
  if (stop != null && (!Number.isFinite(stop) || stop <= 0 || stop >= limitPrice)) throw new Error("For this long plan, the stop must be below the entry.");
  if (target != null && (!Number.isFinite(target) || target <= limitPrice)) throw new Error("For this long plan, the target must be above the entry.");
  const notional = limitPrice * quantity;
  const risk = stop == null ? null : (limitPrice - stop) * quantity + fees * 2;
  const created = new Date().toISOString();
  const text = ["TRADEWISE — PLAN FOR MANUAL BROKER REVIEW", "No order has been submitted.",
    `Prepared: ${created}`, `Market: ${market} | Currency: ${currency}`, `Ticker: ${ticker}`,
    "Planned action: Buy | Order type: Limit | Duration: Day (confirm broker support)",
    `Quantity: ${quantity} whole shares`, `Limit price: ${limitPrice} ${currency}`,
    `Share value: ${notional.toFixed(2)} ${currency}`, `Assumed entry fee: ${fees.toFixed(2)} ${currency}`,
    `Estimated entry cash: ${(notional + fees).toFixed(2)} ${currency}`,
    `Planned stop: ${stop ?? "Not entered"}`, `Planned target: ${target ?? "Not entered"}`,
    `Loss at planned stop, including assumed round-trip fees: ${risk == null ? "Not calculated" : risk.toFixed(2) + " " + currency}`,
    "This loss estimate excludes gaps, slippage, FX, taxes and other broker charges. A stop can fill at a worse price.",
    `Method studied: ${strategy}`, `My reasoning: ${reason.trim() || "Not entered"}`,
    `Reference delayed quote: ${quote?.price ?? "Unavailable"} ${currency} | as of ${quote?.as_of ?? "Unknown"}`,
    "Historical backtest entries are not current order prices. Confirm the ticker, exchange, live bid/ask, size, fees and order rules with the broker before submitting anything.",
  ].join("\n");
  return { text, notional, entryCash: notional + fees, risk };
};
