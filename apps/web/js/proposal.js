// A paper order that the evidence would support, as the assistant and the council show it. Only a person can place it.
import { ticket } from "./ticket.js";
import { amount, button, facts, h, money, notice, price, put } from "./ui.js";

const list = (items) => h("ul", { class: "plain" }, items.map((x) => h("li", null, x)));

export function proposalView(proposal, ctx) {
  if (!proposal) return null;
  if (proposal.action === "consider_closing") return notice("", "You hold this instrument", [proposal.reason, " ", h("a", { href: "#/trade" }, "Open the trading page"), "."]);
  if (proposal.action !== "consider_paper_order") return notice("", "No order suggested", proposal.reason);
  const { order } = proposal;
  const form = h("div");
  return h("div", { class: "stack" },
    h("h3", null, "A paper order to consider"),
    facts([
      ["Order", `${order.side === "BUY" ? "Buy" : "Sell"} ${amount(order.quantity_lots)} ${order.instrument} at the market price`],
      ["Estimated price", price(proposal.estimated_fill_price)],
      ["Stop loss", price(order.stop_loss)],
      ["Take profit", price(order.take_profit)],
      ["Charges", proposal.charges === null || proposal.charges === undefined ? "–" : money(proposal.charges, ctx.currency)],
    ]),
    proposal.proven === false ? notice("warn", "No proof behind it", "None of the tests found a signal that predicts this market better than chance. Use the order to practise, not because it is likely to win.") : null,
    proposal.risk_allows ? notice("good", "The risk check allows it", proposal.note) : notice("warn", "The risk check refuses it", [list(proposal.risk_reasons || []), proposal.note]),
    ctx.can("demo") ? h("div", null, button("Open in an order form", () => {
      const made = ticket(ctx, { symbol: order.instrument, side: order.side, onPlaced: () => ctx.refreshCounts() });
      made.fill?.({ quantity: order.quantity_lots, stop: order.stop_loss, target: order.take_profit });
      put(form, made);
    })) : null,
    form);
}
