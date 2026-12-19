import { apiRequest, downloadWithAuth, newIdempotencyKey } from "../api.js";
import {
  clearNode,
  el,
  formatINR,
  formatShopDateTime,
  friendlyError,
  openSheet,
  showToast,
} from "../ui.js";

export async function renderCustomerLedgerPage(root, appState, customerId) {
  clearNode(root);
  const t = appState.t;
  const tz = (appState.shop && appState.shop.timezone) || "Asia/Kolkata";

  const container = el("div", {}, [el("div", { className: "card muted", text: "Loading 3-month ledger..." })]);
  root.appendChild(container);

  let selectedWindow = appState.shop ? appState.shop.ledger_window_months : 3;

  async function loadLedger(winMonths = selectedWindow) {
    try {
      const data = await apiRequest(`/customers/${customerId}/ledger?window_months=${winMonths}`);
      renderView(data);
    } catch (err) {
      clearNode(container);
      container.appendChild(el("div", { className: "badge badge-danger", text: friendlyError(err) }));
    }
  }

  function renderView(data) {
    clearNode(container);
    const cust = data.customer;
    const balNum = Number(data.closing_balance || 0);

    // Top Summary Card
    const headerCard = el("div", { className: "card" });
    const topRow = el("div", { style: "display:flex; justify-content:space-between; align-items:flex-start; gap:0.5rem;" }, [
      el("div", {}, [
        el("h1", { className: "page-title", style: "margin:0;", text: cust.name }),
        el("div", { className: "muted", text: cust.phone || "No phone on file" }),
      ]),
      el("div", { style: "text-align:right;" }, [
        el("div", { className: "muted", text: "Current Balance" }),
        el("div", {
          className: `kpi-value num ${balNum > 0 ? "text-credit" : "text-payment"}`,
          text: formatINR(data.closing_balance),
        }),
      ]),
    ]);
    headerCard.appendChild(topRow);

    if (data.unpaid_in_window) {
      headerCard.appendChild(
        el("div", { style: "margin-top:0.55rem; display:flex; flex-wrap:wrap; gap:0.45rem; align-items:center;" }, [
          el("span", { className: "badge badge-danger", text: t("no_payment_badge") }),
          el("span", {
            className: "muted",
            text: `Older debt: ${formatINR(data.carried_forward.amount)}`,
          }),
        ])
      );
    }

    // Action utilities: Call, WhatsApp share, Statement PDF/CSV
    const utilRow = el("div", { className: "btn-row", style: "margin-top:0.75rem;" });
    if (cust.phone) {
      utilRow.appendChild(
        el("a", {
          href: `tel:${cust.phone}`,
          className: "btn btn-outline btn-sm",
          text: "📞 Call",
        })
      );
    }
    utilRow.appendChild(
      el("button", {
        type: "button",
        className: "btn btn-outline btn-sm",
        text: "💬 Share Summary",
        onClick: async () => {
          const msg = `${appState.shop.name}\nCustomer: ${cust.name}\nPending Balance: ${formatINR(data.closing_balance)}\n(${data.window.months}-month view: ${data.window.from_date} to ${data.window.to_date})`;
          if (navigator.share) {
            try {
              await navigator.share({ title: `${cust.name} Ledger`, text: msg });
              return;
            } catch {
              // Fall back to WhatsApp link
            }
          }
          const waUrl = `https://wa.me/?text=${encodeURIComponent(msg)}`;
          window.open(waUrl, "_blank", "noopener,noreferrer");
        },
      })
    );
    utilRow.appendChild(
      el("button", {
        type: "button",
        className: "btn btn-outline btn-sm",
        text: "📄 PDF",
        onClick: () => downloadWithAuth(`/customers/${cust.id}/statement?format=pdf`, `statement-${cust.name}.pdf`).catch((e) => showToast(friendlyError(e), "error")),
      })
    );
    utilRow.appendChild(
      el("button", {
        type: "button",
        className: "btn btn-outline btn-sm",
        text: "📊 CSV",
        onClick: () => downloadWithAuth(`/customers/${cust.id}/statement?format=csv`, `statement-${cust.name}.csv`).catch((e) => showToast(friendlyError(e), "error")),
      })
    );
    if (appState.user && appState.user.role === "OWNER") {
      utilRow.appendChild(
        el("button", {
          type: "button",
          className: "btn btn-outline btn-sm",
          text: "⚖️ Adjust",
          onClick: () => openAdjustmentSheet(cust, () => loadLedger(selectedWindow)),
        })
      );
      utilRow.appendChild(
        el("button", {
          type: "button",
          className: "btn btn-outline btn-sm",
          text: "📦 Export Data",
          onClick: () => downloadWithAuth(`/customers/${cust.id}/export`, `customer-export-${cust.name}.json`).catch((e) => showToast(friendlyError(e), "error")),
        })
      );
    }
    headerCard.appendChild(utilRow);

    // Window breakdown bar
    const windowSelect = el("select", {
      className: "select",
      style: "max-width:160px; min-height:40px; font-size:0.875rem;",
      "aria-label": "Ledger window months",
    }, [1, 2, 3, 6, 12].map((m) =>
      el("option", { value: String(m), text: `Last ${m} month${m > 1 ? "s" : ""}`, selected: m === data.window.months })
    ));
    windowSelect.addEventListener("change", () => {
      selectedWindow = Number(windowSelect.value);
      loadLedger(selectedWindow);
    });

    headerCard.appendChild(
      el("div", {
        style: "margin-top:0.75rem; padding-top:0.65rem; border-top:1px solid var(--border-light); display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:0.5rem;",
      }, [
        el("div", { className: "muted", text: `Window (${data.window.from_date} → ${data.window.to_date})` }),
        windowSelect,
      ])
    );
    headerCard.appendChild(
      el("div", { style: "margin-top:0.45rem; display:flex; gap:1rem; flex-wrap:wrap;" }, [
        el("span", { className: "muted", text: `Window Credit: ${formatINR(data.window_totals.credit)}` }),
        el("span", { className: "muted", text: `Window Paid: ${formatINR(data.window_totals.payment)}` }),
      ])
    );
    container.appendChild(headerCard);

    // Entries list (newest first)
    container.appendChild(
      el("div", {
        className: "section-title",
        text: `Entries in last ${data.window.months} month${data.window.months > 1 ? "s" : ""} (${data.entries.length})`,
      })
    );

    if (data.entries.length === 0) {
      container.appendChild(
        el("div", { className: "card muted", text: "No entries inside this window." })
      );
    } else {
      for (const e of data.entries) {
        const isCredit = e.effect === 1;
        const card = el("div", {
          className: `ledger-entry-card ${isCredit ? "credit" : "payment"}`,
        });
        const left = el("div", {}, [
          el("div", { style: "display:flex; align-items:center; gap:0.4rem; flex-wrap:wrap;" }, [
            el("span", {
              className: `badge ${isCredit ? "badge-danger" : "badge-success"}`,
              text: e.type === "CREDIT" ? "Credit" : e.type === "PAYMENT" ? "Paid" : e.type,
            }),
            e.payment_mode ? el("span", { className: "badge badge-neutral", text: e.payment_mode }) : null,
            e.reversed ? el("span", { className: "badge badge-warn", text: "Reversed" }) : null,
          ]),
          el("div", {
            className: "muted",
            style: "margin-top:0.25rem;",
            text: `${formatShopDateTime(e.txn_at, tz)} • #${e.entry_no}`,
          }),
          e.description ? el("div", { style: "margin-top:0.2rem; font-size:0.9rem;", text: e.description }) : null,
        ]);

        const right = el("div", { style: "text-align:right; flex-shrink:0;" }, [
          el("div", {
            className: `num ${isCredit ? "text-credit" : "text-payment"}`,
            style: "font-weight:800; font-size:1.05rem;",
            text: `${isCredit ? "+" : "-"}${formatINR(e.amount)}`,
          }),
          el("div", { className: "muted num", text: `Bal: ${formatINR(e.running_balance)}` }),
        ]);

        right.appendChild(
          el("button", {
            type: "button",
            className: "btn btn-outline btn-sm",
            style: "margin-top:0.35rem; min-height:36px; font-size:0.76rem;",
            text: "🧾 Receipt",
            onClick: () => downloadWithAuth(`/transactions/${e.txn_id}/receipt?format=pdf`, `receipt-${e.entry_no}.pdf`).catch((err) => showToast(friendlyError(err), "error")),
          })
        );
        if (appState.user && appState.user.role === "OWNER" && !e.reversed && e.type !== "REVERSAL") {
          right.appendChild(
            el("button", {
              type: "button",
              className: "btn btn-outline btn-sm",
              style: "margin-top:0.35rem; min-height:36px; font-size:0.76rem;",
              text: "Reverse",
              onClick: () => openReverseSheet(e, () => loadLedger(selectedWindow)),
            })
          );
        }

        card.appendChild(left);
        card.appendChild(right);
        container.appendChild(card);
      }
    }

    // Previous balance row (carried forward)
    const cf = data.carried_forward;
    const prevCard = el("div", { className: "previous-balance-card" }, [
      el("div", { style: "display:flex; justify-content:space-between; align-items:center; gap:0.5rem;" }, [
        el("div", {}, [
          el("strong", { text: t("previous_balance") }),
          el("div", {
            className: "muted",
            text: `Before ${data.window.from_date} • Covers ${cf.entries_count} older entr${cf.entries_count === 1 ? "y" : "ies"}`,
          }),
        ]),
        el("div", { className: "num", style: "font-weight:800; font-size:1.15rem;", text: formatINR(cf.amount) }),
      ]),
    ]);
    if (cf.entries_count > 0) {
      prevCard.appendChild(
        el("button", {
          type: "button",
          className: "btn btn-outline btn-sm btn-block",
          style: "margin-top:0.65rem;",
          text: t("show_older"),
          onClick: () => { window.location.hash = `#/customers/${cust.id}/older`; },
        })
      );
    }
    container.appendChild(prevCard);

    // Subtle hidden/collapsible debug source tag (Rule 10 of 16_Frontend_SPA)
    container.appendChild(
      el("div", {
        className: "muted",
        style: "margin-top:0.65rem; font-size:0.72rem; text-align:right;",
        text: `Data source: ${data.source}`,
      })
    );

    // Sticky Bottom Action Bar
    const stickyBar = el("div", { className: "ledger-sticky-bar" }, [
      el("button", {
        type: "button",
        className: "btn btn-credit",
        text: t("give_credit"),
        onClick: () => openMoneySheet("CREDIT", cust, data.closing_balance, appState, () => loadLedger(selectedWindow)),
      }),
      el("button", {
        type: "button",
        className: "btn btn-payment",
        text: t("receive_payment"),
        onClick: () => openMoneySheet("PAYMENT", cust, data.closing_balance, appState, () => loadLedger(selectedWindow)),
      }),
    ]);
    container.appendChild(stickyBar);
  }

  loadLedger();
}

function openMoneySheet(type, customer, currentBalanceStr, appState, onSuccess) {
  const idemKey = newIdempotencyKey();
  const isCredit = type === "CREDIT";
  const currentBal = Number(currentBalanceStr || 0);

  openSheet((sheet, close) => {
    sheet.appendChild(
      el("h2", {
        className: "page-title",
        text: isCredit ? `Give Credit — ${customer.name}` : `Receive Payment — ${customer.name}`,
      })
    );
    sheet.appendChild(
      el("div", { className: "muted", style: "margin-bottom:0.75rem;", text: `Current balance: ${formatINR(currentBal)}` })
    );

    const amtInput = el("input", {
      type: "text",
      inputmode: "decimal",
      pattern: "[0-9]*[.]?[0-9]{0,2}",
      autocomplete: "off",
      enterkeyhint: "done",
      className: "amount-input",
      placeholder: "0",
      required: true,
    });

    sheet.appendChild(
      el("div", { className: "field" }, [
        el("label", { text: "Amount (₹)" }),
        el("div", { className: "amount-input-wrap" }, [el("span", { className: "rupee-prefix", text: "₹" }), amtInput]),
      ])
    );

    // Quick amount chips
    const quickAmounts = [];
    if (!isCredit && currentBal > 0) {
      quickAmounts.push({ label: `Full ${formatINR(currentBal)}`, val: currentBal.toFixed(2) });
    }
    quickAmounts.push({ label: "₹500", val: "500" }, { label: "₹1,000", val: "1000" }, { label: "₹2,000", val: "2000" });

    sheet.appendChild(
      el("div", { className: "chip-row" }, quickAmounts.map((q) =>
        el("button", {
          type: "button",
          className: "chip",
          text: q.label,
          onClick: () => {
            amtInput.value = q.val;
            updateSummary();
          },
        })
      ))
    );

    let modeSelect = null;
    if (!isCredit) {
      modeSelect = el("select", { className: "select" }, [
        el("option", { value: "CASH", text: "Cash" }),
        el("option", { value: "UPI", text: "UPI" }),
        el("option", { value: "CARD", text: "Card" }),
        el("option", { value: "BANK", text: "Bank Transfer" }),
        el("option", { value: "OTHER", text: "Other" }),
      ]);
      sheet.appendChild(el("div", { className: "field" }, [el("label", { text: "Payment Mode" }), modeSelect]));
    }

    const descInput = el("input", {
      type: "text",
      className: "input",
      placeholder: isCredit ? "Items / bill no. (optional)" : "Reference / note (optional)",
    });
    sheet.appendChild(el("div", { className: "field" }, [el("label", { text: "Note / Description" }), descInput]));

    let backdateInput = null;
    if (appState.shop && appState.shop.backdate_limit_days > 0) {
      backdateInput = el("input", { type: "datetime-local", className: "input" });
      sheet.appendChild(el("div", { className: "field" }, [el("label", { text: "Entry Date/Time (Optional)" }), backdateInput]));
    }

    const summaryCard = el("div", { className: "card", style: "background:var(--surface-alt);" });
    sheet.appendChild(summaryCard);

    function updateSummary() {
      const val = Number(amtInput.value || 0);
      const projected = isCredit ? currentBal + val : currentBal - val;
      summaryCard.textContent = isCredit
        ? `Give ${formatINR(val)} credit to ${customer.name}. New balance: ${formatINR(projected)}`
        : `Receive ${formatINR(val)} from ${customer.name}. New balance: ${formatINR(projected)}`;
    }
    amtInput.addEventListener("input", updateSummary);
    updateSummary();

    const confirmBtn = el("button", {
      type: "button",
      className: `btn btn-block ${isCredit ? "btn-credit" : "btn-payment"}`,
      text: isCredit ? "Confirm Give Credit" : "Confirm Payment",
      onClick: async () => {
        if (!navigator.onLine) {
          showToast("No internet connection — cannot save.", "error");
          return;
        }
        const rawAmt = amtInput.value.trim();
        if (!rawAmt || Number(rawAmt) <= 0) {
          showToast("Please enter an amount greater than 0.", "error");
          return;
        }
        confirmBtn.disabled = true;
        try {
          const endpoint = isCredit
            ? `/customers/${customer.id}/credits`
            : `/customers/${customer.id}/payments`;
          const body = isCredit
            ? { amount: rawAmt, description: descInput.value.trim() }
            : { amount: rawAmt, payment_mode: modeSelect.value, note: descInput.value.trim() };
          if (backdateInput && backdateInput.value) {
            body.txn_at = new Date(backdateInput.value).toISOString();
          }

          const res = await apiRequest(endpoint, {
            method: "POST",
            headers: { "Idempotency-Key": idemKey },
            body,
          });
          showToast(`Saved! Remaining balance: ${formatINR(res.balance_after)}`, "success");
          close();
          if (onSuccess) onSuccess();
        } catch (err) {
          confirmBtn.disabled = false;
          showToast(friendlyError(err), "error");
        }
      },
    });
    sheet.appendChild(confirmBtn);
  });
}

function openAdjustmentSheet(customer, onSuccess) {
  const idemKey = newIdempotencyKey();
  openSheet((sheet, close) => {
    sheet.appendChild(el("h2", { className: "page-title", text: `Adjust / Write-Off — ${customer.name}` }));
    const dirSel = el("select", { className: "select" }, [
      el("option", { value: "DECREASE", text: "Decrease Balance (Write-off / Discount)" }),
      el("option", { value: "INCREASE", text: "Increase Balance (Correction)" }),
    ]);
    const amtIn = el("input", { type: "text", inputmode: "decimal", className: "amount-input", placeholder: "0" });
    const reasonIn = el("input", { type: "text", className: "input", placeholder: "Reason (required)", required: true });
    const btn = el("button", {
      type: "button",
      className: "btn btn-primary btn-block",
      text: "Save Adjustment",
      onClick: async () => {
        if (!amtIn.value.trim() || !reasonIn.value.trim()) {
          showToast("Amount and reason are required.", "error");
          return;
        }
        btn.disabled = true;
        try {
          const res = await apiRequest(`/customers/${customer.id}/adjustments`, {
            method: "POST",
            headers: { "Idempotency-Key": idemKey },
            body: { direction: dirSel.value, amount: amtIn.value.trim(), reason: reasonIn.value.trim() },
          });
          showToast(`Adjusted! New balance: ${formatINR(res.balance_after)}`, "success");
          close();
          if (onSuccess) onSuccess();
        } catch (err) {
          btn.disabled = false;
          showToast(friendlyError(err), "error");
        }
      },
    });
    sheet.appendChild(el("div", { className: "field" }, [el("label", { text: "Direction" }), dirSel]));
    sheet.appendChild(
      el("div", { className: "field" }, [
        el("label", { text: "Amount (₹)" }),
        el("div", { className: "amount-input-wrap" }, [el("span", { className: "rupee-prefix", text: "₹" }), amtIn]),
      ])
    );
    sheet.appendChild(el("div", { className: "field" }, [el("label", { text: "Reason *" }), reasonIn]));
    sheet.appendChild(btn);
  });
}

function openReverseSheet(entry, onSuccess) {
  const idemKey = newIdempotencyKey();
  openSheet((sheet, close) => {
    sheet.appendChild(el("h2", { className: "page-title", text: `Reverse Entry #${entry.entry_no}` }));
    sheet.appendChild(
      el("p", {
        className: "muted",
        text: `Entries are never deleted. A reversal entry of ${formatINR(entry.amount)} will cancel this mistake.`,
      })
    );
    const reasonIn = el("input", {
      type: "text",
      className: "input",
      placeholder: "Reason for reversal (required)",
      required: true,
    });
    const revBtn = el("button", {
      type: "button",
      className: "btn btn-credit btn-block",
      text: "Confirm Reversal",
      onClick: async () => {
        if (!reasonIn.value.trim()) {
          showToast("Reason is required.", "error");
          return;
        }
        revBtn.disabled = true;
        try {
          await apiRequest(`/transactions/${entry.txn_id}/reverse`, {
            method: "POST",
            headers: { "Idempotency-Key": idemKey },
            body: { reason: reasonIn.value.trim() },
          });
          showToast("Reversal recorded.", "success");
          close();
          if (onSuccess) onSuccess();
        } catch (err) {
          revBtn.disabled = false;
          showToast(friendlyError(err), "error");
        }
      },
    });
    sheet.appendChild(el("div", { className: "field" }, [el("label", { text: "Reason *" }), reasonIn]));
    sheet.appendChild(revBtn);
  });
}

export async function renderOlderEntriesPage(root, appState, customerId) {
  clearNode(root);
  const tz = (appState.shop && appState.shop.timezone) || "Asia/Kolkata";
  root.appendChild(el("h1", { className: "page-title", text: "Older Entries (Before Window)" }));

  const listWrap = el("div", {}, [el("div", { className: "card muted", text: "Loading older entries from SQL..." })]);
  let nextCursor = null;
  const loadMoreBtn = el("button", {
    type: "button",
    className: "btn btn-outline btn-block hidden",
    text: "Load more older entries",
    onClick: () => fetchPage(false),
  });

  root.appendChild(listWrap);
  root.appendChild(loadMoreBtn);

  async function fetchPage(reset) {
    try {
      const qs = nextCursor ? `?cursor=${nextCursor}&limit=25` : "?limit=25";
      const data = await apiRequest(`/customers/${customerId}/ledger/older${qs}`);
      if (reset) clearNode(listWrap);
      if ((!data.entries || data.entries.length === 0) && reset) {
        listWrap.appendChild(el("div", { className: "card muted", text: "No entries older than the current window." }));
      } else {
        for (const e of data.entries || []) {
          const isCredit = e.effect === 1;
          listWrap.appendChild(
            el("div", { className: `ledger-entry-card ${isCredit ? "credit" : "payment"}` }, [
              el("div", {}, [
                el("span", {
                  className: `badge ${isCredit ? "badge-danger" : "badge-success"}`,
                  text: e.type,
                }),
                el("div", { className: "muted", text: `${formatShopDateTime(e.txn_at, tz)} • #${e.entry_no}` }),
                e.description ? el("div", { text: e.description }) : null,
              ]),
              el("div", {
                className: `num ${isCredit ? "text-credit" : "text-payment"}`,
                style: "font-weight:800;",
                text: `${isCredit ? "+" : "-"}${formatINR(e.amount)}`,
              }),
            ])
          );
        }
      }
      nextCursor = data.next_cursor;
      loadMoreBtn.classList.toggle("hidden", !nextCursor);
    } catch (err) {
      clearNode(listWrap);
      listWrap.appendChild(el("div", { className: "badge badge-danger", text: friendlyError(err) }));
    }
  }
  fetchPage(true);
}
