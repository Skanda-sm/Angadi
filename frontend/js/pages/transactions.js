import { apiRequest, downloadWithAuth } from "../api.js";
import { clearNode, el, formatINR, formatShopDateTime, friendlyError, showToast } from "../ui.js";

export async function renderTransactionsPage(root, appState) {
  clearNode(root);
  const tz = (appState.shop && appState.shop.timezone) || "Asia/Kolkata";
  root.appendChild(el("h1", { className: "page-title", text: "All Transactions" }));

  const typeSel = el("select", { className: "select" }, [
    el("option", { value: "", text: "All types" }),
    el("option", { value: "CREDIT", text: "Credit" }),
    el("option", { value: "PAYMENT", text: "Payment" }),
    el("option", { value: "ADJUSTMENT", text: "Adjustment" }),
    el("option", { value: "REVERSAL", text: "Reversal" }),
  ]);
  const modeSel = el("select", { className: "select" }, [
    el("option", { value: "", text: "All modes" }),
    el("option", { value: "CASH", text: "Cash" }),
    el("option", { value: "UPI", text: "UPI" }),
    el("option", { value: "CARD", text: "Card" }),
    el("option", { value: "BANK", text: "Bank" }),
  ]);
  const fromIn = el("input", { type: "date", className: "input", "aria-label": "From date" });
  const toIn = el("input", { type: "date", className: "input", "aria-label": "To date" });

  const filterBtn = el("button", {
    type: "button",
    className: "btn btn-primary btn-block",
    text: "Filter Transactions",
    onClick: () => loadTxns(),
  });

  root.appendChild(
    el("div", { className: "card" }, [
      el("div", { className: "kpi-grid", style: "margin-bottom:0.5rem;" }, [
        el("div", { className: "field", style: "margin:0;" }, [el("label", { text: "Type" }), typeSel]),
        el("div", { className: "field", style: "margin:0;" }, [el("label", { text: "Mode" }), modeSel]),
        el("div", { className: "field", style: "margin:0;" }, [el("label", { text: "From" }), fromIn]),
        el("div", { className: "field", style: "margin:0;" }, [el("label", { text: "To" }), toIn]),
      ]),
      filterBtn,
    ])
  );

  const listWrap = el("div");
  root.appendChild(listWrap);

  async function loadTxns() {
    clearNode(listWrap);
    listWrap.appendChild(el("div", { className: "card muted", text: "Loading transactions..." }));
    const params = new URLSearchParams({ limit: "60" });
    if (typeSel.value) params.set("type", typeSel.value);
    if (modeSel.value) params.set("mode", modeSel.value);
    if (fromIn.value) params.set("from", fromIn.value);
    if (toIn.value) params.set("to", toIn.value);

    try {
      const res = await apiRequest(`/transactions?${params.toString()}`);
      clearNode(listWrap);
      if (!res.results || res.results.length === 0) {
        listWrap.appendChild(el("div", { className: "card muted", text: "No matching transactions." }));
        return;
      }
      for (const t of res.results) {
        const isCr = t.effect === 1;
        listWrap.appendChild(
          el("div", { className: `ledger-entry-card ${isCr ? "credit" : "payment"}` }, [
            el("div", {}, [
              el("strong", {
                text: t.customer_name,
                style: "cursor:pointer; text-decoration:underline;",
                onClick: () => { window.location.hash = `#/customers/${t.customer_id}`; },
              }),
              el("div", { className: "muted", text: `${t.type} ${t.payment_mode ? "• " + t.payment_mode : ""} • #${t.entry_no}` }),
              el("div", { className: "muted", text: formatShopDateTime(t.txn_at, tz) }),
              t.description ? el("div", { style: "font-size:0.88rem;", text: t.description }) : null,
            ]),
            el("div", { style: "text-align:right; flex-shrink:0;" }, [
              el("div", {
                className: `num ${isCr ? "text-credit" : "text-payment"}`,
                style: "font-weight:800;",
                text: `${isCr ? "+" : "-"}${formatINR(t.amount)}`,
              }),
              el("button", {
                type: "button",
                className: "btn btn-outline btn-sm",
                style: "margin-top:0.35rem; min-height:36px; font-size:0.76rem;",
                text: "🧾 Receipt",
                onClick: () =>
                  downloadWithAuth(`/transactions/${t.id}/receipt?format=pdf`, `receipt-${t.entry_no}.pdf`).catch((e) =>
                    showToast(friendlyError(e), "error")
                  ),
              }),
            ]),
          ])
        );
      }
    } catch (err) {
      clearNode(listWrap);
      listWrap.appendChild(el("div", { className: "badge badge-danger", text: friendlyError(err) }));
    }
  }

  loadTxns();
}
