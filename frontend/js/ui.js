export function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === undefined || v === null) continue;
    if (k === "className") {
      node.className = v;
    } else if (k === "text") {
      node.textContent = String(v);
    } else if (k === "dataset" && typeof v === "object") {
      for (const [dk, dv] of Object.entries(v)) {
        node.dataset[dk] = dv;
      }
    } else if (k.startsWith("on") && typeof v === "function") {
      node.addEventListener(k.slice(2).toLowerCase(), v);
    } else if (k === "disabled" || k === "checked" || k === "required" || k === "selected") {
      node[k] = Boolean(v);
    } else {
      node.setAttribute(k, String(v));
    }
  }
  for (const ch of children.flat()) {
    if (ch === undefined || ch === null || ch === false) continue;
    if (typeof ch === "string" || typeof ch === "number") {
      node.appendChild(document.createTextNode(String(ch)));
    } else {
      node.appendChild(ch);
    }
  }
  return node;
}

export function clearNode(node) {
  while (node.firstChild) {
    node.removeChild(node.firstChild);
  }
}

export function formatINR(amountStr) {
  const num = Number(amountStr || 0);
  return "₹" + new Intl.NumberFormat("en-IN", {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  }).format(num);
}

export function formatShopDateTime(isoStr, tz = "Asia/Kolkata") {
  if (!isoStr) return "—";
  try {
    return new Intl.DateTimeFormat("en-IN", {
      timeZone: tz,
      day: "2-digit",
      month: "short",
      year: "numeric",
      hour: "numeric",
      minute: "2-digit",
      hour12: true,
    }).format(new Date(isoStr));
  } catch {
    return String(isoStr).slice(0, 16);
  }
}

export function showToast(message, type = "info") {
  const container = document.getElementById("toast-container");
  if (!container) return;
  const item = el("div", { className: `toast ${type}`, text: message });
  container.appendChild(item);
  setTimeout(() => {
    item.remove();
  }, 3400);
}

export function openSheet(builderFn) {
  const backdrop = document.getElementById("sheet-backdrop");
  const sheet = document.getElementById("sheet-container");
  clearNode(sheet);
  sheet.appendChild(el("div", { className: "sheet-handle" }));
  builderFn(sheet, closeSheet);
  backdrop.classList.remove("hidden");
  sheet.classList.remove("hidden");

  backdrop.onclick = () => closeSheet();
  const focusable = sheet.querySelector("input, button, select, textarea");
  if (focusable) {
    setTimeout(() => focusable.focus(), 50);
  }
}

export function closeSheet() {
  const backdrop = document.getElementById("sheet-backdrop");
  const sheet = document.getElementById("sheet-container");
  if (backdrop) backdrop.classList.add("hidden");
  if (sheet) {
    sheet.classList.add("hidden");
    clearNode(sheet);
  }
}

export function friendlyError(err) {
  const map = {
    OVERPAYMENT: "Payment amount exceeds the customer's pending balance.",
    CREDIT_LIMIT_EXCEEDED: "This credit exceeds the customer's credit limit.",
    BACKDATE_NOT_ALLOWED: "Backdated entries are disabled by shop settings.",
    ACCOUNT_LOCKED: "Account temporarily locked for 15 minutes due to failed attempts.",
    PLAN_LIMIT_REACHED: "Plan limit reached. Upgrade your shop plan to add more.",
    ALREADY_REVERSED: "This transaction was already reversed.",
    NON_ZERO_BALANCE: "Settle the customer's remaining balance before archiving.",
  };
  return (err && map[err.code]) || (err && err.message) || "Something went wrong.";
}
