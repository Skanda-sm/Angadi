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

function buildEyeSvg(visible) {
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  svg.setAttribute("width", "20");
  svg.setAttribute("height", "20");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("fill", "none");
  svg.setAttribute("stroke", "currentColor");
  svg.setAttribute("stroke-width", "2");
  svg.setAttribute("stroke-linecap", "round");
  svg.setAttribute("stroke-linejoin", "round");
  svg.setAttribute("aria-hidden", "true");

  const path = document.createElementNS(ns, "path");
  path.setAttribute("d", "M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z");
  svg.appendChild(path);

  const circle = document.createElementNS(ns, "circle");
  circle.setAttribute("cx", "12");
  circle.setAttribute("cy", "12");
  circle.setAttribute("r", "3");
  svg.appendChild(circle);

  if (visible) {
    const slash = document.createElementNS(ns, "line");
    slash.setAttribute("x1", "3");
    slash.setAttribute("y1", "3");
    slash.setAttribute("x2", "21");
    slash.setAttribute("y2", "21");
    svg.appendChild(slash);
  }
  return svg;
}

export function createPasswordField(attrs = {}) {
  const input = el("input", {
    type: "password",
    className: "input",
    ...attrs,
  });
  let shown = false;
  const toggleBtn = el("button", {
    type: "button",
    className: "password-toggle-btn",
    "aria-label": "Show password",
    title: "Show password",
  });
  toggleBtn.appendChild(buildEyeSvg(false));
  toggleBtn.addEventListener("click", () => {
    shown = !shown;
    input.type = shown ? "text" : "password";
    toggleBtn.setAttribute("aria-label", shown ? "Hide password" : "Show password");
    toggleBtn.setAttribute("title", shown ? "Hide password" : "Show password");
    clearNode(toggleBtn);
    toggleBtn.appendChild(buildEyeSvg(shown));
  });
  const wrap = el("div", { className: "password-wrap" }, [input, toggleBtn]);
  return { wrap, input };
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
