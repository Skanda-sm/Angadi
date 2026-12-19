import { apiRequest } from "../api.js";
import { clearNode, el, friendlyError, showToast } from "../ui.js";

export async function renderSettingsPage(root, appState) {
  clearNode(root);
  root.appendChild(el("h1", { className: "page-title", text: "Shop Settings" }));

  const shop = appState.shop;
  const nameIn = el("input", { type: "text", className: "input", value: shop.name || "" });
  const cityIn = el("input", { type: "text", className: "input", value: shop.city || "" });
  const addrIn = el("input", { type: "text", className: "input", value: shop.address || "" });
  const gstIn = el("input", { type: "text", className: "input", value: shop.gstin || "" });

  const winSelect = el("select", { className: "select" }, [1, 2, 3, 6, 12].map((m) =>
    el("option", { value: String(m), text: `${m} month${m > 1 ? "s" : ""}`, selected: m === shop.ledger_window_months })
  ));
  const backdateIn = el("input", { type: "number", min: "0", max: "30", className: "input", value: String(shop.backdate_limit_days || 0) });
  const defLimitIn = el("input", { type: "text", inputmode: "decimal", className: "input", value: shop.default_credit_limit || "", placeholder: "Optional default credit limit (₹)" });
  const advCheck = el("input", { type: "checkbox", checked: Boolean(shop.allow_advance_payment) });
  const blockCheck = el("input", { type: "checkbox", checked: Boolean(shop.block_over_limit) });
  const langSelect = el("select", { className: "select" }, [
    el("option", { value: "en", text: "English", selected: appState.lang === "en" }),
    el("option", { value: "kn", text: "ಕನ್ನಡ (Kannada)", selected: appState.lang === "kn" }),
    el("option", { value: "hi", text: "हिन्दी (Hindi)", selected: appState.lang === "hi" }),
  ]);

  const saveBtn = el("button", {
    type: "button",
    className: "btn btn-primary btn-block",
    text: "Save Settings",
    onClick: async () => {
      saveBtn.disabled = true;
      try {
        const payload = {
          name: nameIn.value.trim(),
          city: cityIn.value.trim(),
          address: addrIn.value.trim(),
          gstin: gstIn.value.trim(),
          ledger_window_months: Number(winSelect.value),
          backdate_limit_days: Number(backdateIn.value || 0),
          default_credit_limit: defLimitIn.value.trim() || null,
          allow_advance_payment: advCheck.checked,
          block_over_limit: blockCheck.checked,
        };
        const updatedShop = await apiRequest("/shop", { method: "PATCH", body: payload });
        await apiRequest("/shop/settings", { method: "PATCH", body: { language: langSelect.value } });
        appState.shop = updatedShop;
        await appState.setLanguage(langSelect.value);
        showToast("Shop settings updated!", "success");
      } catch (err) {
        showToast(friendlyError(err), "error");
      } finally {
        saveBtn.disabled = false;
      }
    },
  });

  root.appendChild(
    el("div", { className: "card" }, [
      el("div", { className: "field" }, [el("label", { text: "Shop Name" }), nameIn]),
      el("div", { className: "field" }, [el("label", { text: "City" }), cityIn]),
      el("div", { className: "field" }, [el("label", { text: "Address" }), addrIn]),
      el("div", { className: "field" }, [el("label", { text: "GSTIN (optional)" }), gstIn]),
      el("div", { className: "field" }, [el("label", { text: "Ledger Window Months" }), winSelect]),
      el("div", { className: "field" }, [el("label", { text: "Backdate Limit (days, 0 = off)" }), backdateIn]),
      el("div", { className: "field" }, [el("label", { text: "Default Customer Credit Limit (₹)" }), defLimitIn]),
      el("label", { style: "display:flex; align-items:center; gap:0.5rem; min-height:44px;" }, [
        advCheck,
        el("span", { text: "Allow advance payments (above balance)" }),
      ]),
      el("label", { style: "display:flex; align-items:center; gap:0.5rem; min-height:44px;" }, [
        blockCheck,
        el("span", { text: "Block credits exceeding limit" }),
      ]),
      el("div", { className: "field" }, [el("label", { text: "Display Language" }), langSelect]),
      saveBtn,
    ])
  );
}
