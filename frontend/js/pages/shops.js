import { apiRequest, setAccessToken } from "../api.js";
import { clearNode, el, formatINR, friendlyError, openSheet, showToast } from "../ui.js";

export async function renderShopsPage(root, appState) {
  clearNode(root);
  const header = el("div", {
    style: "display:flex; justify-content:space-between; align-items:center; gap:0.5rem; margin-bottom:0.75rem;",
  }, [
    el("h1", { className: "page-title", style: "margin:0;", text: "My Shops (Multi-Shop)" }),
  ]);

  if (appState.user && appState.user.role === "OWNER") {
    header.appendChild(
      el("button", {
        type: "button",
        className: "btn btn-primary btn-sm",
        text: "+ Add Shop",
        onClick: () => openCreateShopSheet(appState, () => renderShopsPage(root, appState)),
      })
    );
  }
  root.appendChild(header);

  root.appendChild(
    el("p", {
      className: "muted",
      text: "Each shop is completely isolated with its own customers, 3-month ledger, and staff. Switch active shop anytime in one tap.",
    })
  );

  const listWrap = el("div", {}, [el("div", { className: "card muted", text: "Loading your shops..." })]);
  root.appendChild(listWrap);

  try {
    const data = await apiRequest("/shops/mine");
    clearNode(listWrap);
    for (const s of data.shops || []) {
      const card = el("div", { className: "card" }, [
        el("div", { style: "display:flex; justify-content:space-between; align-items:flex-start; gap:0.5rem;" }, [
          el("div", {}, [
            el("div", { className: "customer-name", text: s.name }),
            el("div", { className: "muted", text: `${s.city || "India"} • Role: ${s.role} • ${s.customer_count} customers` }),
          ]),
          s.is_current
            ? el("span", { className: "badge badge-success", text: "Active Shop" })
            : el("span", { className: "badge badge-neutral", text: "Switchable" }),
        ]),
        el("div", { style: "margin-top:0.65rem; display:flex; justify-content:space-between; align-items:center;" }, [
          el("div", {}, [
            el("div", { className: "muted", text: "Outstanding" }),
            el("div", { className: "num text-credit", style: "font-weight:800;", text: formatINR(s.total_outstanding) }),
          ]),
          !s.is_current
            ? el("button", {
                type: "button",
                className: "btn btn-primary btn-sm",
                text: "Switch to This Shop →",
                onClick: async () => {
                  try {
                    const authData = await apiRequest("/auth/switch-shop", {
                      method: "POST",
                      body: { shop_id: s.id },
                    });
                    setAccessToken(authData.access_token);
                    await appState.onAuthenticated(authData);
                    showToast(`Switched to ${authData.shop.name}`, "success");
                    window.location.hash = "#/home";
                  } catch (err) {
                    showToast(friendlyError(err), "error");
                  }
                },
              })
            : el("button", {
                type: "button",
                className: "btn btn-outline btn-sm",
                text: "Open Dashboard",
                onClick: () => { window.location.hash = "#/home"; },
              }),
        ]),
      ]);
      listWrap.appendChild(card);
    }
  } catch (err) {
    clearNode(listWrap);
    listWrap.appendChild(el("div", { className: "badge badge-danger", text: friendlyError(err) }));
  }
}

export function openCreateShopSheet(appState, onCreated) {
  openSheet((sheet, close) => {
    sheet.appendChild(el("h2", { className: "page-title", text: "Add Another Shop / Branch" }));
    const nameIn = el("input", { type: "text", className: "input", placeholder: "e.g. Nandi Hardware Branch 2", required: true });
    const cityIn = el("input", { type: "text", className: "input", placeholder: "City" });
    const phoneIn = el("input", { type: "tel", className: "input", placeholder: "Shop contact phone (optional)" });
    const winIn = el("select", { className: "select" }, [
      el("option", { value: "3", text: "3 months (Default)" }),
      el("option", { value: "1", text: "1 month" }),
      el("option", { value: "2", text: "2 months" }),
      el("option", { value: "6", text: "6 months" }),
      el("option", { value: "12", text: "12 months" }),
    ]);

    const saveBtn = el("button", { type: "submit", className: "btn btn-primary btn-block", text: "Create Shop" });
    sheet.appendChild(
      el("form", {
        onSubmit: async (e) => {
          e.preventDefault();
          saveBtn.disabled = true;
          try {
            const res = await apiRequest("/shops/mine", {
              method: "POST",
              body: {
                name: nameIn.value.trim(),
                city: cityIn.value.trim(),
                phone: phoneIn.value.trim(),
                ledger_window_months: Number(winIn.value),
              },
            });
            appState.shops = res.shops || appState.shops;
            appState.updateChrome();
            showToast(`Created shop "${res.shop.name}"!`, "success");
            close();
            if (onCreated) onCreated(res.shop);
          } catch (err) {
            saveBtn.disabled = false;
            showToast(friendlyError(err), "error");
          }
        },
      }, [
        el("div", { className: "field" }, [el("label", { text: "Shop Name *" }), nameIn]),
        el("div", { className: "field" }, [el("label", { text: "City" }), cityIn]),
        el("div", { className: "field" }, [el("label", { text: "Shop Phone" }), phoneIn]),
        el("div", { className: "field" }, [el("label", { text: "Ledger View Window" }), winIn]),
        saveBtn,
      ])
    );
  });
}
