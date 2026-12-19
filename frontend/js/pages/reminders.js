import { apiRequest } from "../api.js";
import { clearNode, el, formatShopDateTime, friendlyError, showToast } from "../ui.js";

export async function renderRemindersPage(root, appState) {
  clearNode(root);
  const tz = (appState.shop && appState.shop.timezone) || "Asia/Kolkata";
  root.appendChild(el("h1", { className: "page-title", text: "Reminders" }));

  const channelSel = el("select", { className: "select" }, [
    el("option", { value: "WHATSAPP", text: "WhatsApp" }),
    el("option", { value: "SMS", text: "SMS" }),
  ]);
  const minBalIn = el("input", { type: "text", inputmode: "decimal", className: "input", placeholder: "0 (all with dues)" });
  const unpaidChk = el("input", { type: "checkbox", checked: true });

  const sendBulkBtn = el("button", {
    type: "button",
    className: "btn btn-primary btn-block",
    text: "Send Bulk Reminders",
    onClick: async () => {
      sendBulkBtn.disabled = true;
      try {
        const body = { channel: channelSel.value, unpaid_in_window: unpaidChk.checked };
        if (minBalIn.value.trim()) body.min_balance = minBalIn.value.trim();
        const res = await apiRequest("/reminders/bulk", { method: "POST", body });
        showToast(`Processed ${res.recipients_count} reminder(s)!`, "success");
        loadHistory();
      } catch (err) {
        showToast(friendlyError(err), "error");
      } finally {
        sendBulkBtn.disabled = false;
      }
    },
  });

  root.appendChild(
    el("div", { className: "card" }, [
      el("strong", { text: "Send Bulk Payment Reminders" }),
      el("div", { className: "field", style: "margin-top:0.6rem;" }, [el("label", { text: "Channel" }), channelSel]),
      el("div", { className: "field" }, [el("label", { text: "Minimum Balance (₹)" }), minBalIn]),
      el("label", { style: "display:flex; align-items:center; gap:0.5rem; min-height:44px;" }, [
        unpaidChk,
        el("span", { text: "Target long-overdue customers only (no payment in window)" }),
      ]),
      sendBulkBtn,
    ])
  );

  const historyWrap = el("div");
  root.appendChild(el("div", { className: "section-title", text: "Reminder History" }));
  root.appendChild(historyWrap);

  async function loadHistory() {
    clearNode(historyWrap);
    historyWrap.appendChild(el("div", { className: "card muted", text: "Loading reminder log..." }));
    try {
      const res = await apiRequest("/reminders");
      clearNode(historyWrap);
      if (!res.results || res.results.length === 0) {
        historyWrap.appendChild(el("div", { className: "card muted", text: "No reminders sent yet." }));
        return;
      }
      for (const r of res.results) {
        historyWrap.appendChild(
          el("div", { className: "card" }, [
            el("div", { style: "display:flex; justify-content:space-between; align-items:center;" }, [
              el("strong", { text: r.customer_name }),
              el("span", { className: "badge badge-neutral", text: `${r.channel} • ${r.status}` }),
            ]),
            el("div", { className: "muted", style: "margin:0.25rem 0;", text: formatShopDateTime(r.created_at, tz) }),
            el("div", { style: "font-size:0.88rem;", text: r.message }),
          ])
        );
      }
    } catch (err) {
      clearNode(historyWrap);
      historyWrap.appendChild(el("div", { className: "badge badge-danger", text: friendlyError(err) }));
    }
  }

  loadHistory();
}
