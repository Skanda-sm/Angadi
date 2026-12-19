import { apiRequest, clearAccessToken } from "../api.js";
import { clearNode, createPasswordField, el, formatShopDateTime, friendlyError, openSheet, showToast } from "../ui.js";

export async function renderPlatformPage(root, appState) {
  clearNode(root);

  const headerRow = el("div", {
    style: "display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:0.5rem; margin-bottom:0.75rem;",
  }, [
    el("div", {}, [
      el("h1", { className: "page-title", style: "margin:0;", text: "Platform Admin Console" }),
      el("div", { className: "muted", text: "Manage all shop owners, subscriptions, and platform sync health" }),
    ]),
    el("div", { className: "btn-row" }, [
      el("button", {
        type: "button",
        className: "btn btn-primary btn-sm",
        text: "+ Create Owner",
        onClick: () => openCreateOwnerSheet(() => loadAll()),
      }),
      el("button", {
        type: "button",
        className: "btn btn-outline btn-sm",
        text: "Logout",
        onClick: async () => {
          await apiRequest("/auth/logout", { method: "POST" }).catch(() => {});
          clearAccessToken();
          appState.onLoggedOut();
          window.location.hash = "#/admin-login";
        },
      }),
    ]),
  ]);
  root.appendChild(headerRow);

  const kpiWrap = el("div", { className: "kpi-grid" });
  root.appendChild(kpiWrap);

  const searchIn = el("input", {
    type: "search",
    className: "input",
    placeholder: "Search owners by name, phone, or shop...",
    "aria-label": "Search owners",
  });
  let searchTimer = null;
  searchIn.addEventListener("input", () => {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => loadOwners(), 250);
  });
  root.appendChild(el("div", { className: "field" }, [searchIn]));

  const ownersWrap = el("div");
  const syncWrap = el("div");
  root.appendChild(el("div", { className: "section-title", text: "All Shop Owners" }));
  root.appendChild(ownersWrap);
  root.appendChild(el("div", { className: "section-title", text: "Ledger Sync & Alerts" }));
  root.appendChild(syncWrap);

  let plansCache = [];

  async function loadAll() {
    await Promise.all([loadMetrics(), loadPlans(), loadOwners(), loadSyncRuns()]);
  }

  async function loadPlans() {
    try {
      const res = await apiRequest("/platform/plans");
      plansCache = res.results || [];
    } catch {
      plansCache = [];
    }
  }

  async function loadMetrics() {
    clearNode(kpiWrap);
    try {
      const m = await apiRequest("/platform/metrics");
      for (const [label, val] of [
        ["Owners", m.owners_count ?? 0],
        ["Shops (Active)", `${m.active_shops ?? 0} / ${m.shops ?? 0}`],
        ["Txns Today", m.txns_today ?? 0],
        ["Sync Queue", m.sync_queue_pending ?? 0],
      ]) {
        kpiWrap.appendChild(
          el("div", { className: "kpi-card" }, [
            el("div", { className: "kpi-label", text: label }),
            el("div", { className: "kpi-value", text: String(val) }),
          ])
        );
      }
    } catch (err) {
      kpiWrap.appendChild(el("div", { className: "badge badge-danger", text: friendlyError(err) }));
    }
  }

  async function loadOwners() {
    clearNode(ownersWrap);
    ownersWrap.appendChild(el("div", { className: "card muted", text: "Loading owners..." }));
    try {
      const q = searchIn.value.trim();
      const qs = q ? `?q=${encodeURIComponent(q)}` : "";
      const res = await apiRequest(`/platform/owners${qs}`);
      clearNode(ownersWrap);

      if (!res.results || res.results.length === 0) {
        ownersWrap.appendChild(
          el("div", { className: "card muted", text: "No owners found. Click '+ Create Owner' to add the first shop owner." })
        );
        return;
      }

      for (const owner of res.results) {
        const card = el("div", { className: "card" });
        card.appendChild(
          el("div", { style: "display:flex; justify-content:space-between; align-items:flex-start; gap:0.5rem; flex-wrap:wrap;" }, [
            el("div", {}, [
              el("div", { className: "customer-name", text: owner.full_name }),
              el("div", { className: "muted", text: `${owner.phone}${owner.email ? " • " + owner.email : ""}` }),
              el("div", {
                className: "muted",
                text: `Last login: ${owner.last_login_at ? formatShopDateTime(owner.last_login_at) : "Never"}`,
              }),
            ]),
            el("div", { style: "display:flex; gap:0.35rem; flex-wrap:wrap;" }, [
              el("span", {
                className: `badge ${owner.is_active ? "badge-success" : "badge-danger"}`,
                text: owner.is_active ? "Active" : "Disabled",
              }),
              owner.is_2fa_enabled
                ? el("span", { className: "badge badge-neutral", text: "2FA On" })
                : null,
            ]),
          ])
        );

        card.appendChild(
          el("div", { className: "btn-row", style: "margin-top:0.65rem;" }, [
            el("button", {
              type: "button",
              className: "btn btn-outline btn-sm",
              text: owner.is_active ? "Disable Owner" : "Activate Owner",
              onClick: async () => {
                await apiRequest(
                  `/platform/owners/${owner.id}/${owner.is_active ? "deactivate" : "activate"}`,
                  { method: "POST" }
                );
                showToast(`Owner ${owner.is_active ? "disabled" : "activated"}.`, "success");
                loadOwners();
              },
            }),
            el("button", {
              type: "button",
              className: "btn btn-outline btn-sm",
              text: "Reset Password",
              onClick: () => openResetOwnerPassSheet(owner),
            }),
          ])
        );

        // Owned Shops
        if (owner.shops && owner.shops.length > 0) {
          const shopsList = el("div", {
            style: "margin-top:0.75rem; padding-top:0.65rem; border-top:1px solid var(--border-light);",
          });
          for (const s of owner.shops) {
            shopsList.appendChild(
              el("div", {
                style: "display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:0.5rem; padding:0.45rem 0;",
              }, [
                el("div", {}, [
                  el("strong", { text: s.name }),
                  el("div", {
                    className: "muted",
                    text: `${s.city || "India"} • Plan: ${s.plan_name} • ${s.customer_count} customers • ${s.staff_count} staff`,
                  }),
                ]),
                el("div", { className: "btn-row" }, [
                  el("span", {
                    className: `badge ${s.status === "ACTIVE" ? "badge-success" : "badge-danger"}`,
                    text: s.status,
                  }),
                  el("button", {
                    type: "button",
                    className: "btn btn-outline btn-sm",
                    text: s.status === "ACTIVE" ? "Suspend" : "Activate",
                    onClick: async () => {
                      const act = s.status === "ACTIVE" ? "suspend" : "activate";
                      await apiRequest(`/platform/shops/${s.id}/${act}`, {
                        method: "POST",
                        body: { reason: "Platform admin action" },
                      });
                      showToast(`Shop ${act}d.`, "success");
                      loadAll();
                    },
                  }),
                  el("button", {
                    type: "button",
                    className: "btn btn-outline btn-sm",
                    text: "Rebuild",
                    onClick: async () => {
                      const r = await apiRequest(`/platform/shops/${s.id}/ledger-rebuild`, { method: "POST" });
                      showToast(`Queued ${r.queued_customers} customer(s) for rebuild.`, "success");
                    },
                  }),
                ]),
              ])
            );
          }
          card.appendChild(shopsList);
        }

        ownersWrap.appendChild(card);
      }
    } catch (err) {
      clearNode(ownersWrap);
      ownersWrap.appendChild(el("div", { className: "badge badge-danger", text: friendlyError(err) }));
    }
  }

  async function loadSyncRuns() {
    clearNode(syncWrap);
    try {
      const runs = await apiRequest("/platform/ledger-sync/runs");
      syncWrap.appendChild(
        el("div", { className: "card" }, [
          el("div", { style: "display:flex; justify-content:space-between; align-items:center; gap:0.5rem; margin-bottom:0.65rem;" }, [
            el("strong", { text: "Recent Nightly Sync Runs" }),
            el("button", {
              type: "button",
              className: "btn btn-outline btn-sm",
              text: "Run Sync Now",
              onClick: async () => {
                const res = await apiRequest("/platform/ledger-sync/run", { method: "POST", body: {} });
                showToast(`Sync ${res.status}: shops=${res.shops_processed}, errors=${res.errors}`, "info");
                loadAll();
              },
            }),
          ]),
          ...(runs.results && runs.results.length > 0
            ? runs.results.slice(0, 6).map((r) =>
                el("div", {
                  style: "display:flex; justify-content:space-between; padding:0.4rem 0; border-top:1px solid var(--border-light); font-size:0.86rem;",
                }, [
                  el("span", { text: `${r.run_date} (${r.trigger})` }),
                  el("span", {
                    className: `badge ${r.status === "OK" ? "badge-success" : "badge-warn"}`,
                    text: `${r.status} • shops:${r.shops_processed} • rebuilt:${r.customers_rebuilt}`,
                  }),
                ])
              )
            : [el("div", { className: "muted", text: "No sync runs recorded yet." })]),
        ])
      );
    } catch (err) {
      syncWrap.appendChild(el("div", { className: "badge badge-danger", text: friendlyError(err) }));
    }
  }

  function openCreateOwnerSheet(onCreated) {
    openSheet((sheet, close) => {
      sheet.appendChild(el("h2", { className: "page-title", text: "Create New Shop Owner" }));
      const nameIn = el("input", { type: "text", className: "input", placeholder: "Owner full name", required: true });
      const phoneIn = el("input", { type: "tel", className: "input", placeholder: "10-digit phone (e.g. 9876543210)", required: true });
      const emailIn = el("input", { type: "email", className: "input", placeholder: "Email (optional)" });
      const { wrap: passWrap, input: passIn } = createPasswordField({ placeholder: "Min 8 characters", required: true });
      const shopIn = el("input", { type: "text", className: "input", placeholder: "Initial shop name", required: true });
      const cityIn = el("input", { type: "text", className: "input", placeholder: "City (optional)" });

      const planSel = el("select", { className: "select" });
      if (plansCache.length > 0) {
        for (const p of plansCache) {
          planSel.appendChild(el("option", { value: p.id, text: `${p.name} (₹${p.price_monthly}/mo)` }));
        }
      } else {
        planSel.appendChild(el("option", { value: "", text: "Free (Default)" }));
      }
      const mustChg = el("input", { type: "checkbox", checked: true });

      const saveBtn = el("button", { type: "submit", className: "btn btn-primary btn-block", text: "Create Owner & Shop" });
      sheet.appendChild(
        el("form", {
          onSubmit: async (e) => {
            e.preventDefault();
            saveBtn.disabled = true;
            try {
              const body = {
                owner_name: nameIn.value.trim(),
                phone: phoneIn.value.trim(),
                email: emailIn.value.trim() || null,
                password: passIn.value,
                shop_name: shopIn.value.trim(),
                city: cityIn.value.trim(),
                must_change_password: mustChg.checked,
              };
              if (planSel.value) body.plan_id = planSel.value;
              const created = await apiRequest("/platform/owners", { method: "POST", body });
              showToast(`Created owner ${created.full_name}!`, "success");
              close();
              if (onCreated) onCreated();
            } catch (err) {
              saveBtn.disabled = false;
              showToast(friendlyError(err), "error");
            }
          },
        }, [
          el("div", { className: "field" }, [el("label", { text: "Owner Name *" }), nameIn]),
          el("div", { className: "field" }, [el("label", { text: "Phone Number *" }), phoneIn]),
          el("div", { className: "field" }, [el("label", { text: "Email" }), emailIn]),
          el("div", { className: "field" }, [el("label", { text: "Initial Password *" }), passWrap]),
          el("div", { className: "field" }, [el("label", { text: "Initial Shop Name *" }), shopIn]),
          el("div", { className: "field" }, [el("label", { text: "City" }), cityIn]),
          el("div", { className: "field" }, [el("label", { text: "Plan" }), planSel]),
          el("label", { style: "display:flex; align-items:center; gap:0.5rem; min-height:44px;" }, [
            mustChg,
            el("span", { text: "Require owner to change password on first login" }),
          ]),
          saveBtn,
        ])
      );
    });
  }

  function openResetOwnerPassSheet(owner) {
    openSheet((sheet, close) => {
      sheet.appendChild(el("h2", { className: "page-title", text: `Reset Password — ${owner.full_name}` }));
      const { wrap: passWrap, input: passIn } = createPasswordField({ placeholder: "New temporary password (min 8 chars)" });
      const btn = el("button", {
        type: "button",
        className: "btn btn-primary btn-block",
        text: "Set Temporary Password",
        onClick: async () => {
          btn.disabled = true;
          try {
            await apiRequest(`/platform/owners/${owner.id}/reset-password`, {
              method: "POST",
              body: { new_password: passIn.value },
            });
            showToast("Owner password reset.", "success");
            close();
          } catch (err) {
            btn.disabled = false;
            showToast(friendlyError(err), "error");
          }
        },
      });
      sheet.appendChild(el("div", { className: "field" }, [el("label", { text: "Temporary Password" }), passWrap]));
      sheet.appendChild(btn);
    });
  }

  loadAll();
}
