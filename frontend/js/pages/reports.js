import { apiRequest } from "../api.js";
import { clearNode, el, formatINR, formatShopDateTime, friendlyError, showToast } from "../ui.js";

export async function renderReportsPage(root, appState, initialTab = "daily") {
  clearNode(root);
  const isOwner = appState.user && appState.user.role === "OWNER";
  const tz = (appState.shop && appState.shop.timezone) || "Asia/Kolkata";

  root.appendChild(el("h1", { className: "page-title", text: appState.t("nav_reports") }));

  let currentTab = initialTab;
  const tabs = [
    { id: "daily", label: "Daily Closing" },
    { id: "outstanding", label: "Outstanding" },
    ...(isOwner
      ? [
          { id: "long_overdue", label: "Long-Overdue (3m+)" },
          { id: "ageing", label: "Ageing" },
          { id: "collections", label: "Collections" },
          { id: "exports", label: "Excel / CSV Export" },
        ]
      : []),
    { id: "transactions", label: "All Transactions" },
  ];

  const chipRow = el("div", { className: "chip-row" });
  const contentBox = el("div");

  function renderTabs() {
    clearNode(chipRow);
    for (const tab of tabs) {
      chipRow.appendChild(
        el("button", {
          type: "button",
          className: `chip ${currentTab === tab.id ? "active" : ""}`,
          text: tab.label,
          onClick: () => {
            currentTab = tab.id;
            renderTabs();
            loadTab();
          },
        })
      );
    }
  }

  root.appendChild(chipRow);
  root.appendChild(contentBox);
  renderTabs();

  async function loadTab() {
    clearNode(contentBox);
    contentBox.appendChild(el("div", { className: "card muted", text: "Loading report..." }));
    try {
      if (currentTab === "daily") {
        const d = await apiRequest("/reports/daily");
        clearNode(contentBox);
        contentBox.appendChild(
          el("div", { className: "kpi-grid" }, [
            el("div", { className: "kpi-card" }, [el("div", { className: "kpi-label", text: "Date" }), el("div", { className: "kpi-value", text: d.date })]),
            el("div", { className: "kpi-card" }, [el("div", { className: "kpi-label", text: "Credit Given" }), el("div", { className: "kpi-value text-credit", text: formatINR(d.credit_given) })]),
            el("div", { className: "kpi-card" }, [el("div", { className: "kpi-label", text: "Collected" }), el("div", { className: "kpi-value text-payment", text: formatINR(d.collected) })]),
            el("div", { className: "kpi-card" }, [el("div", { className: "kpi-label", text: "Entries Today" }), el("div", { className: "kpi-value", text: String(d.count) })]),
          ])
        );
        const modeEntries = Object.entries(d.by_mode || {});
        if (modeEntries.length > 0) {
          contentBox.appendChild(
            el("div", { className: "card" }, [
              el("div", { className: "section-title", style: "margin-top:0;", text: "Collections by Payment Mode" }),
              ...modeEntries.map(([mode, val]) =>
                el("div", { style: "display:flex; justify-content:space-between; padding:0.35rem 0;" }, [
                  el("span", { text: mode }),
                  el("strong", { className: "num text-payment", text: formatINR(val) }),
                ])
              ),
            ])
          );
        }
      } else if (currentTab === "outstanding") {
        const d = await apiRequest("/reports/outstanding");
        clearNode(contentBox);
        contentBox.appendChild(
          el("div", { className: "card" }, [
            el("div", { className: "muted", text: `Total Outstanding (${d.count} customers)` }),
            el("div", { className: "kpi-value text-credit", text: formatINR(d.total_outstanding) }),
          ])
        );
        for (const r of d.results || []) {
          contentBox.appendChild(
            el("button", {
              type: "button",
              className: "customer-card",
              onClick: () => { window.location.hash = `#/customers/${r.customer_id}`; },
            }, [
              el("div", {}, [
                el("div", { className: "customer-name", text: r.name }),
                el("div", { className: "muted", text: r.phone || "No phone" }),
              ]),
              el("div", { className: "num text-credit", style: "font-weight:800;", text: formatINR(r.current_balance) }),
            ])
          );
        }
      } else if (currentTab === "long_overdue") {
        const d = await apiRequest("/reports/long-overdue");
        clearNode(contentBox);
        contentBox.appendChild(
          el("div", { className: "card muted", text: `No payment inside ${d.window_months}-month window • Source: ${d.as_of}` })
        );
        if (!d.results || d.results.length === 0) {
          contentBox.appendChild(el("div", { className: "card muted", text: "Great! No long-overdue customers right now." }));
        } else {
          for (const r of d.results) {
            contentBox.appendChild(
              el("div", { className: "card" }, [
                el("div", { style: "display:flex; justify-content:space-between; align-items:flex-start; gap:0.5rem;" }, [
                  el("div", {}, [
                    el("div", { className: "customer-name", text: r.name }),
                    el("span", { className: "badge badge-danger", text: "No payment in window" }),
                    el("div", { className: "muted", style: "margin-top:0.25rem;", text: `Older debt: ${formatINR(r.previous_balance)}` }),
                  ]),
                  el("div", { className: "num text-credit", style: "font-weight:800;", text: formatINR(r.current_balance) }),
                ]),
                el("div", { className: "btn-row", style: "margin-top:0.65rem;" }, [
                  el("button", {
                    type: "button",
                    className: "btn btn-outline btn-sm",
                    text: "Open Ledger",
                    onClick: () => { window.location.hash = `#/customers/${r.customer_id}`; },
                  }),
                  el("button", {
                    type: "button",
                    className: "btn btn-primary btn-sm",
                    text: "💬 Send Reminder",
                    onClick: async () => {
                      try {
                        const rem = await apiRequest(`/customers/${r.customer_id}/reminders`, {
                          method: "POST",
                          body: { channel: "WHATSAPP" },
                        });
                        showToast("Reminder prepared!", "success");
                        window.open(`https://wa.me/?text=${encodeURIComponent(rem.message)}`, "_blank", "noopener,noreferrer");
                      } catch (err) {
                        showToast(friendlyError(err), "error");
                      }
                    },
                  }),
                ]),
              ])
            );
          }
        }
      } else if (currentTab === "ageing") {
        const d = await apiRequest("/reports/ageing");
        clearNode(contentBox);
        if (!d.results || d.results.length === 0) {
          contentBox.appendChild(el("div", { className: "card muted", text: "No unpaid dues to age." }));
        } else {
          for (const r of d.results) {
            contentBox.appendChild(
              el("div", { className: "card" }, [
                el("div", { style: "display:flex; justify-content:space-between;" }, [
                  el("strong", { text: r.name }),
                  el("strong", { className: "num text-credit", text: formatINR(r.current_balance) }),
                ]),
                el("div", { className: "muted", style: "margin-top:0.35rem; font-size:0.82rem;" }, [
                  `0–30d: ${formatINR(r.b0_30)}  |  31–60d: ${formatINR(r.b31_60)}  |  61–90d: ${formatINR(r.b61_90)}  |  90+d: ${formatINR(r.b90_plus)}`,
                ]),
              ])
            );
          }
        }
      } else if (currentTab === "collections") {
        const d = await apiRequest("/reports/collections?group_by=day");
        clearNode(contentBox);
        contentBox.appendChild(
          el("div", { className: "card muted", text: `Collections & credit trend (${d.from} to ${d.to})` })
        );
        for (const s of d.series || []) {
          contentBox.appendChild(
            el("div", { className: "card", style: "display:flex; justify-content:space-between; align-items:center;" }, [
              el("div", {}, [el("strong", { text: s.period }), el("div", { className: "muted", text: `${s.count} entries` })]),
              el("div", { style: "text-align:right;" }, [
                el("div", { className: "num text-credit", text: `+${formatINR(s.credit)}` }),
                el("div", { className: "num text-payment", text: `-${formatINR(s.collected)}` }),
              ]),
            ])
          );
        }
      } else if (currentTab === "exports") {
        clearNode(contentBox);
        const repSel = el("select", { className: "select" }, [
          el("option", { value: "outstanding", text: "Outstanding Dues" }),
          el("option", { value: "long_overdue", text: "Long-Overdue (3m+)" }),
          el("option", { value: "ageing", text: "FIFO Ageing" }),
          el("option", { value: "transactions", text: "All Transactions" }),
        ]);
        const fmtSel = el("select", { className: "select" }, [
          el("option", { value: "xlsx", text: "Excel (.xlsx)" }),
          el("option", { value: "csv", text: "CSV (.csv)" }),
        ]);
        const expOut = el("div", { style: "margin-top:0.75rem;" });
        const expBtn = el("button", {
          type: "button",
          className: "btn btn-primary btn-block",
          text: "Generate & Download Export",
          onClick: async () => {
            expBtn.disabled = true;
            try {
              const res = await apiRequest("/reports/exports", {
                method: "POST",
                body: { report: repSel.value, format: fmtSel.value },
              });
              clearNode(expOut);
              expOut.appendChild(
                el("a", {
                  href: res.url,
                  className: "btn btn-payment btn-block",
                  text: "⬇ Download Export File",
                  target: "_blank",
                  rel: "noopener",
                })
              );
              showToast("Export ready!", "success");
            } catch (err) {
              showToast(friendlyError(err), "error");
            } finally {
              expBtn.disabled = false;
            }
          },
        });
        contentBox.appendChild(
          el("div", { className: "card" }, [
            el("strong", { text: "Export Shop Reports" }),
            el("div", { className: "field", style: "margin-top:0.65rem;" }, [el("label", { text: "Report" }), repSel]),
            el("div", { className: "field" }, [el("label", { text: "Format" }), fmtSel]),
            expBtn,
            expOut,
          ])
        );
      } else if (currentTab === "transactions") {
        const d = await apiRequest("/transactions?limit=50");
        clearNode(contentBox);
        for (const t of d.results || []) {
          const isCr = t.effect === 1;
          contentBox.appendChild(
            el("div", { className: `ledger-entry-card ${isCr ? "credit" : "payment"}` }, [
              el("div", {}, [
                el("strong", { text: t.customer_name }),
                el("div", { className: "muted", text: `${t.type} • ${formatShopDateTime(t.txn_at, tz)}` }),
                t.description ? el("div", { className: "muted", text: t.description }) : null,
              ]),
              el("div", {
                className: `num ${isCr ? "text-credit" : "text-payment"}`,
                style: "font-weight:800;",
                text: `${isCr ? "+" : "-"}${formatINR(t.amount)}`,
              }),
            ])
          );
        }
      }
    } catch (err) {
      clearNode(contentBox);
      contentBox.appendChild(el("div", { className: "badge badge-danger", text: friendlyError(err) }));
    }
  }

  loadTab();
}
