import { apiRequest } from "../api.js";
import { clearNode, el, formatINR, friendlyError, showToast } from "../ui.js";
import { openVoiceCommandSheet } from "../voice.js";

export async function renderHomePage(root, appState) {
  clearNode(root);
  const t = appState.t;

  const voiceHero = el("button", {
    type: "button",
    className: "voice-hero-card",
    onClick: () => openVoiceCommandSheet(appState, () => renderHomePage(root, appState)),
  }, [
    el("div", {}, [
      el("div", { className: "voice-hero-title", text: "Voice Command Ledger" }),
      el("div", { className: "voice-hero-sub", text: t("voice_cta") }),
    ]),
    el("div", { className: "voice-mic-circle", text: "🎙️" }),
  ]);
  root.appendChild(voiceHero);

  const kpiWrap = el("div", { className: "kpi-grid" }, [
    el("div", { className: "kpi-card" }, [el("div", { className: "kpi-label", text: t("total_outstanding") }), el("div", { className: "kpi-value", text: "..." })]),
    el("div", { className: "kpi-card" }, [el("div", { className: "kpi-label", text: t("today_credit") }), el("div", { className: "kpi-value", text: "..." })]),
    el("div", { className: "kpi-card" }, [el("div", { className: "kpi-label", text: t("today_collected") }), el("div", { className: "kpi-value", text: "..." })]),
    el("div", { className: "kpi-card" }, [el("div", { className: "kpi-label", text: t("long_overdue") }), el("div", { className: "kpi-value", text: "..." })]),
  ]);
  root.appendChild(kpiWrap);

  const quickActions = el("div", { className: "btn-row", style: "margin-bottom:0.85rem;" }, [
    el("button", {
      type: "button",
      className: "btn btn-primary",
      text: "👥 All Customers",
      onClick: () => { window.location.hash = "#/customers"; },
    }),
    el("button", {
      type: "button",
      className: "btn btn-outline",
      text: "🏪 Manage / Switch Shops",
      onClick: () => { window.location.hash = "#/shops"; },
    }),
  ]);
  root.appendChild(quickActions);

  const topCard = el("div", { className: "card" }, [el("div", { className: "muted", text: "Loading shop summary..." })]);
  root.appendChild(topCard);

  try {
    const [dash, top] = await Promise.all([
      apiRequest("/reports/dashboard"),
      apiRequest("/reports/top-debtors?limit=5"),
    ]);

    clearNode(kpiWrap);
    kpiWrap.appendChild(
      el("div", { className: "kpi-card" }, [
        el("div", { className: "kpi-label", text: t("total_outstanding") }),
        el("div", { className: "kpi-value text-credit", text: formatINR(dash.total_outstanding) }),
        el("div", { className: "muted", text: `${dash.customers_with_dues} customers owe` }),
      ])
    );
    kpiWrap.appendChild(
      el("div", { className: "kpi-card" }, [
        el("div", { className: "kpi-label", text: t("today_credit") }),
        el("div", { className: "kpi-value text-credit", text: formatINR(dash.today_credit) }),
      ])
    );
    kpiWrap.appendChild(
      el("div", { className: "kpi-card" }, [
        el("div", { className: "kpi-label", text: t("today_collected") }),
        el("div", { className: "kpi-value text-payment", text: formatINR(dash.today_collected) }),
      ])
    );
    kpiWrap.appendChild(
      el("div", {
        className: "kpi-card",
        style: "cursor:pointer;",
        onClick: () => { window.location.hash = "#/reports/long-overdue"; },
      }, [
        el("div", { className: "kpi-label", text: t("long_overdue") }),
        el("div", { className: "kpi-value text-credit", text: String(dash.long_overdue_count) }),
        el("div", { className: "muted", text: "Tap to review →" }),
      ])
    );

    clearNode(topCard);
    topCard.appendChild(el("div", { className: "section-title", style: "margin-top:0;", text: "Top Pending Dues" }));
    if (!top.results || top.results.length === 0) {
      topCard.appendChild(el("div", { className: "muted", text: "No pending dues in this shop." }));
    } else {
      for (const c of top.results) {
        topCard.appendChild(
          el("button", {
            type: "button",
            className: "customer-card",
            onClick: () => { window.location.hash = `#/customers/${c.customer_id}`; },
          }, [
            el("div", {}, [
              el("div", { className: "customer-name", text: c.name }),
              el("div", { className: "muted", text: c.phone || "No phone" }),
            ]),
            el("div", { className: "num text-credit", style: "font-weight:800;", text: formatINR(c.current_balance) }),
          ])
        );
      }
    }
  } catch (err) {
    clearNode(topCard);
    topCard.appendChild(el("div", { className: "badge badge-danger", text: friendlyError(err) }));
    showToast(friendlyError(err), "error");
  }
}
