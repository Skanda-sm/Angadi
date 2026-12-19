import { apiRequest } from "../api.js";
import { clearNode, el, formatINR, friendlyError, openSheet, showToast } from "../ui.js";

export async function renderCustomersPage(root, appState) {
  clearNode(root);
  const t = appState.t;

  const headerRow = el("div", {
    style: "display:flex; justify-content:space-between; align-items:center; gap:0.5rem; margin-bottom:0.75rem;",
  }, [
    el("h1", { className: "page-title", style: "margin:0;", text: t("nav_customers") }),
    el("button", {
      type: "button",
      className: "btn btn-primary btn-sm",
      text: "+ Add Customer",
      onClick: () => openAddCustomerSheet(appState, () => loadCustomers(true)),
    }),
  ]);
  root.appendChild(headerRow);

  const searchInput = el("input", {
    type: "search",
    className: "input",
    placeholder: "Search customer name or phone...",
    "aria-label": "Search customers",
  });
  root.appendChild(el("div", { className: "field" }, [searchInput]));

  let activeFilter = "all";
  let page = 1;
  let allLoaded = [];
  let debounceTimer = null;

  const chipAll = el("button", { type: "button", className: "chip active", text: "All" });
  const chipDues = el("button", { type: "button", className: "chip", text: "Has dues" });
  const chipUnpaid = el("button", { type: "button", className: "chip", text: t("no_payment_badge") });

  function setFilter(next) {
    activeFilter = next;
    chipAll.classList.toggle("active", next === "all");
    chipDues.classList.toggle("active", next === "dues");
    chipUnpaid.classList.toggle("active", next === "unpaid");
    loadCustomers(true);
  }
  chipAll.onclick = () => setFilter("all");
  chipDues.onclick = () => setFilter("dues");
  chipUnpaid.onclick = () => setFilter("unpaid");

  root.appendChild(el("div", { className: "chip-row" }, [chipAll, chipDues, chipUnpaid]));

  const listWrap = el("div");
  const loadMoreBtn = el("button", {
    type: "button",
    className: "btn btn-outline btn-block hidden",
    text: "Load more",
    onClick: () => {
      page += 1;
      loadCustomers(false);
    },
  });
  root.appendChild(listWrap);
  root.appendChild(loadMoreBtn);

  searchInput.addEventListener("input", () => {
    clearTimeout(debounceTimer);
    debounceTimer = setTimeout(() => loadCustomers(true), 300);
  });

  async function loadCustomers(reset) {
    if (reset) {
      page = 1;
      allLoaded = [];
      clearNode(listWrap);
      listWrap.appendChild(el("div", { className: "card muted", text: "Loading customers..." }));
    }
    const params = new URLSearchParams({ page: String(page), page_size: "25" });
    if (searchInput.value.trim()) params.set("q", searchInput.value.trim());
    if (activeFilter === "dues") params.set("has_balance", "true");
    if (activeFilter === "unpaid") params.set("unpaid_in_window", "true");

    try {
      const data = await apiRequest(`/customers?${params.toString()}`);
      if (reset) clearNode(listWrap);
      allLoaded = allLoaded.concat(data.results || []);

      if (allLoaded.length === 0) {
        listWrap.appendChild(
          el("div", { className: "card muted", text: "No customers found. Tap '+ Add Customer' to add one." })
        );
      } else if (reset) {
        renderCards(data.results);
      } else {
        renderCards(data.results);
      }
      loadMoreBtn.classList.toggle("hidden", !data.has_next);
    } catch (err) {
      if (reset) clearNode(listWrap);
      listWrap.appendChild(el("div", { className: "badge badge-danger", text: friendlyError(err) }));
    }
  }

  function renderCards(items) {
    for (const c of items) {
      const balNum = Number(c.current_balance || 0);
      const left = el("div", {}, [
        el("div", { className: "customer-name", text: c.name }),
        el("div", { className: "muted", text: c.phone || "No phone number" }),
      ]);
      if (c.unpaid_in_window) {
        left.appendChild(
          el("div", { style: "margin-top:0.25rem;" }, [
            el("span", { className: "badge badge-danger", text: t("no_payment_badge") }),
          ])
        );
      }
      const right = el("div", { style: "text-align:right;" }, [
        el("div", {
          className: `num ${balNum > 0 ? "text-credit" : "text-payment"}`,
          style: "font-weight:800; font-size:1.05rem;",
          text: formatINR(c.current_balance),
        }),
        el("div", { className: "muted", text: balNum > 0 ? "Due" : "Settled" }),
      ]);
      listWrap.appendChild(
        el("button", {
          type: "button",
          className: "customer-card",
          onClick: () => { window.location.hash = `#/customers/${c.id}`; },
        }, [left, right])
      );
    }
  }

  loadCustomers(true);
}

export function openAddCustomerSheet(appState, onCreated) {
  openSheet((sheet, close) => {
    sheet.appendChild(el("h2", { className: "page-title", text: "Add Customer" }));
    const nameIn = el("input", { type: "text", className: "input", placeholder: "Customer full name", required: true });
    const phoneIn = el("input", { type: "tel", className: "input", placeholder: "Mobile (optional)" });
    const addrIn = el("input", { type: "text", className: "input", placeholder: "Address / landmark (optional)" });
    const limitIn = el("input", { type: "text", inputmode: "decimal", className: "input", placeholder: "Credit limit ₹ (optional)" });
    const openBalIn = el("input", { type: "text", inputmode: "decimal", className: "input", placeholder: "Opening balance ₹ (optional)" });

    const saveBtn = el("button", { type: "submit", className: "btn btn-primary btn-block", text: "Save Customer" });

    const fields = [
      el("div", { className: "field" }, [el("label", { text: "Name *" }), nameIn]),
      el("div", { className: "field" }, [el("label", { text: "Phone" }), phoneIn]),
      el("div", { className: "field" }, [el("label", { text: "Address" }), addrIn]),
    ];
    if (appState.user && appState.user.role === "OWNER") {
      fields.push(el("div", { className: "field" }, [el("label", { text: "Credit Limit (₹)" }), limitIn]));
      fields.push(el("div", { className: "field" }, [el("label", { text: "Opening Balance (₹)" }), openBalIn]));
    }
    fields.push(saveBtn);

    sheet.appendChild(
      el("form", {
        onSubmit: async (e) => {
          e.preventDefault();
          saveBtn.disabled = true;
          try {
            const body = {
              name: nameIn.value.trim(),
              phone: phoneIn.value.trim(),
              address: addrIn.value.trim(),
            };
            if (limitIn.value.trim()) body.credit_limit = limitIn.value.trim();
            if (openBalIn.value.trim()) body.opening_balance = openBalIn.value.trim();
            const created = await apiRequest("/customers", { method: "POST", body });
            showToast(`Added ${created.name}`, "success");
            close();
            if (onCreated) onCreated(created);
          } catch (err) {
            saveBtn.disabled = false;
            showToast(friendlyError(err), "error");
          }
        },
      }, fields)
    );
  });
}
