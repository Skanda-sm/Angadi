import { apiRequest, clearAccessToken, getAccessToken, refreshSession } from "./api.js";
import { initPWAInstall } from "./pwa.js";
import { clearNode, closeSheet, el, openSheet, showToast } from "./ui.js";
import { openVoiceCommandSheet } from "./voice.js";
import { renderLoginPage, renderAdminLoginPage, renderRegisterPage, renderResetPasswordPage } from "./pages/auth.js";
import { renderPlatformPage } from "./pages/platform.js";
import { renderHomePage } from "./pages/home.js";
import { renderCustomersPage } from "./pages/customers.js";
import { renderCustomerLedgerPage, renderOlderEntriesPage } from "./pages/ledger.js";
import { renderReportsPage } from "./pages/reports.js";
import { renderTransactionsPage } from "./pages/transactions.js";
import { renderRemindersPage } from "./pages/reminders.js";
import { renderStaffPage } from "./pages/staff.js";
import { renderSettingsPage } from "./pages/settings.js";
import { renderAccountPage } from "./pages/account.js";
import { renderShopsPage } from "./pages/shops.js";
import { renderMorePage } from "./pages/more.js";

const DEFAULT_STRINGS = {
  app_name: "Angadi Khata",
  nav_home: "Home",
  nav_customers: "Customers",
  nav_voice: "Voice +",
  nav_reports: "Reports",
  nav_more: "More",
  give_credit: "Give credit",
  receive_payment: "Receive payment",
  previous_balance: "Previous balance",
  show_older: "Show older entries",
  no_payment_badge: "No payment in 3 months",
  voice_cta: "Speak entry (e.g. 'Add 500 for Ramesh')",
  total_outstanding: "Total outstanding",
  today_credit: "Today's credit",
  today_collected: "Today's collected",
  customers_with_dues: "Customers with dues",
  long_overdue: "Long-overdue (3m+)",
  install_app: "Install App on Phone",
};

let idleTimer = null;
const IDLE_MS = 30 * 60 * 1000;

async function sha256Hex(text) {
  const buf = await window.crypto.subtle.digest("SHA-256", new TextEncoder().encode(text));
  return Array.from(new Uint8Array(buf))
    .map((b) => b.toString(16).padStart(2, "0"))
    .join("");
}

const appState = {
  user: null,
  shop: null,
  shops: [],
  permissions: [],
  lang: "en",
  isLocked: false,
  strings: { ...DEFAULT_STRINGS },
  t(key) {
    return (this.strings && this.strings[key]) || DEFAULT_STRINGS[key] || key;
  },
  async setLanguage(langCode) {
    this.lang = langCode || "en";
    try {
      const resp = await fetch(`/lang/${this.lang}.json`);
      if (resp.ok) {
        this.strings = { ...DEFAULT_STRINGS, ...(await resp.json()) };
      }
    } catch {
      this.strings = { ...DEFAULT_STRINGS };
    }
    this.updateChrome();
  },
  async onAuthenticated(payload) {
    this.user = payload.user;
    this.shop = payload.shop;
    this.shops = payload.shops || [];
    this.permissions = payload.permissions || [];
    try {
      const cosmetic = await apiRequest("/shop/settings");
      if (cosmetic && cosmetic.language) {
        await this.setLanguage(cosmetic.language);
      }
    } catch {
      // Keep default language
    }
    this.updateChrome();
    resetIdleTimer();
  },
  onLoggedOut() {
    this.user = null;
    this.shop = null;
    this.shops = [];
    this.permissions = [];
    this.isLocked = false;
    clearTimeout(idleTimer);
    this.updateChrome();
    window.location.hash = "#/login";
  },
  lockScreen() {
    const pinHash = localStorage.getItem("angadi_device_pin_hash");
    if (!pinHash) return;
    this.isLocked = true;
    openSheet((sheet, close) => {
      sheet.appendChild(el("h2", { className: "page-title", text: "🔒 Screen Locked" }));
      sheet.appendChild(el("p", { className: "muted", text: "Enter your device PIN to unlock Angadi Khata." }));
      const pinIn = el("input", { type: "password", inputmode: "numeric", className: "input", placeholder: "Enter PIN" });
      const unlockBtn = el("button", {
        type: "button",
        className: "btn btn-primary btn-block",
        text: "Unlock",
        onClick: async () => {
          const entered = await sha256Hex(pinIn.value.trim());
          if (entered === pinHash) {
            appState.isLocked = false;
            close();
          } else {
            showToast("Incorrect PIN.", "error");
          }
        },
      });
      sheet.appendChild(el("div", { className: "field" }, [pinIn]));
      sheet.appendChild(unlockBtn);
      // Prevent closing lock sheet via backdrop click
      document.getElementById("sheet-backdrop").onclick = null;
    });
  },
  updateChrome() {
    const authed = Boolean(this.user && getAccessToken());
    const isAdmin = Boolean(authed && this.user.role === "PLATFORM_ADMIN");
    const topBar = document.getElementById("top-bar");
    const bottomNav = document.getElementById("bottom-nav");
    const desktopNav = document.getElementById("desktop-nav");
    const shopNameEl = document.getElementById("top-shop-name");
    const shopCountEl = document.getElementById("shop-count-label");
    const switchPill = document.getElementById("shop-switch-pill");
    const topVoiceBtn = document.getElementById("top-voice-btn");
    const backBtn = document.getElementById("back-btn");

    topBar.classList.toggle("hidden", !authed);
    bottomNav.classList.toggle("hidden", !authed || isAdmin);
    desktopNav.classList.toggle("hidden", !authed || isAdmin);

    if (!authed) return;

    if (isAdmin) {
      shopNameEl.textContent = "Angadi Platform Admin";
      switchPill.classList.add("hidden");
      topVoiceBtn.classList.add("hidden");
      backBtn.classList.add("hidden");
      return;
    }

    switchPill.classList.remove("hidden");
    topVoiceBtn.classList.remove("hidden");
    shopNameEl.textContent = this.shop ? this.shop.name : "Angadi Khata";
    const count = (this.shops || []).length;
    shopCountEl.textContent = `${count} shop${count === 1 ? "" : "s"}`;

    const hash = window.location.hash || "#/home";
    const showBack =
      hash.startsWith("#/customers/") ||
      ["#/shops", "#/transactions", "#/reminders", "#/staff", "#/settings", "#/account"].includes(hash);
    backBtn.classList.toggle("hidden", !showBack);

    renderNavLinks(hash);
  },
};

function renderNavLinks(currentHash) {
  const bottomNav = document.getElementById("bottom-nav");
  const desktopLinks = document.getElementById("desktop-nav-links");
  clearNode(bottomNav);
  clearNode(desktopLinks);

  const items = [
    { id: "home", hash: "#/home", icon: "🏠", label: appState.t("nav_home") },
    { id: "customers", hash: "#/customers", icon: "👥", label: appState.t("nav_customers") },
    { id: "voice", action: "voice", icon: "🎙️", label: appState.t("nav_voice") },
    { id: "reports", hash: "#/reports", icon: "📊", label: appState.t("nav_reports") },
    { id: "more", hash: "#/more", icon: "☰", label: appState.t("nav_more") },
  ];

  for (const item of items) {
    const isActive = item.hash && (currentHash === item.hash || currentHash.startsWith(item.hash + "/"));
    const onActivate = () => {
      if (item.action === "voice") {
        openVoiceCommandSheet(appState, () => route());
      } else {
        window.location.hash = item.hash;
      }
    };

    bottomNav.appendChild(
      el("button", {
        type: "button",
        className: `bottom-nav-btn ${isActive ? "active" : ""} ${item.action === "voice" ? "voice-center" : ""}`,
        onClick: onActivate,
      }, [
        el("span", { className: "bottom-nav-icon", text: item.icon }),
        el("span", { text: item.label }),
      ])
    );

    desktopLinks.appendChild(
      el("button", {
        type: "button",
        className: `desktop-nav-btn ${isActive ? "active" : ""}`,
        onClick: onActivate,
      }, [
        el("span", { text: item.icon }),
        el("span", { text: item.label }),
      ])
    );
  }

  for (const extra of [
    { hash: "#/transactions", icon: "🧾", label: "Transactions" },
    { hash: "#/shops", icon: "🏪", label: "My Shops" },
    { hash: "#/account", icon: "🔒", label: "Account" },
  ]) {
    desktopLinks.appendChild(
      el("button", {
        type: "button",
        className: `desktop-nav-btn ${currentHash === extra.hash ? "active" : ""}`,
        onClick: () => { window.location.hash = extra.hash; },
      }, [
        el("span", { text: extra.icon }),
        el("span", { text: extra.label }),
      ])
    );
  }
}

function resetIdleTimer() {
  clearTimeout(idleTimer);
  if (!appState.user) return;
  idleTimer = setTimeout(async () => {
    await apiRequest("/auth/logout", { method: "POST" }).catch(() => {});
    clearAccessToken();
    showToast("Logged out after 30 minutes of inactivity for device safety.", "info");
    appState.onLoggedOut();
  }, IDLE_MS);
}

async function route() {
  if (!appState.isLocked) closeSheet();
  const root = document.getElementById("main-content");
  const hash = window.location.hash || "#/home";
  const publicRoutes = ["#/login", "#/admin-login", "#/register", "#/reset"];

  const authed = Boolean(appState.user && getAccessToken());
  if (!authed && !publicRoutes.includes(hash)) {
    window.location.hash = "#/login";
    return;
  }

  if (authed && appState.user.role === "PLATFORM_ADMIN") {
    if (!appState.user.is_2fa_enabled && hash !== "#/admin-login") {
      window.location.hash = "#/admin-login";
      return;
    }
    if (appState.user.is_2fa_enabled && hash !== "#/platform") {
      window.location.hash = "#/platform";
      return;
    }
  } else if (authed && hash === "#/platform") {
    window.location.hash = "#/home";
    return;
  }

  // Enforce temporary password change before accessing shop routes
  if (authed && appState.user.must_change_password && hash !== "#/account") {
    window.location.hash = "#/account";
    return;
  }

  appState.updateChrome();

  if (hash === "#/login") return renderLoginPage(root, appState);
  if (hash === "#/admin-login") return renderAdminLoginPage(root, appState);
  if (hash === "#/register") return renderRegisterPage(root, appState);
  if (hash === "#/reset") return renderResetPasswordPage(root);
  if (hash === "#/platform") return renderPlatformPage(root, appState);
  if (hash === "#/home") return renderHomePage(root, appState);
  if (hash === "#/customers") return renderCustomersPage(root, appState);
  if (hash === "#/transactions") return renderTransactionsPage(root, appState);
  if (hash === "#/reminders") return renderRemindersPage(root, appState);
  if (hash === "#/staff") return renderStaffPage(root, appState);
  if (hash === "#/settings") return renderSettingsPage(root, appState);
  if (hash === "#/account") return renderAccountPage(root, appState);
  if (hash === "#/shops") return renderShopsPage(root, appState);
  if (hash === "#/more") return renderMorePage(root, appState);
  if (hash === "#/reports") return renderReportsPage(root, appState, "daily");
  if (hash === "#/reports/long-overdue") return renderReportsPage(root, appState, "long_overdue");

  const olderMatch = hash.match(/^#\/customers\/([^/]+)\/older$/);
  if (olderMatch) return renderOlderEntriesPage(root, appState, olderMatch[1]);

  const custMatch = hash.match(/^#\/customers\/([^/]+)$/);
  if (custMatch) return renderCustomerLedgerPage(root, appState, custMatch[1]);

  window.location.hash = "#/home";
}

function updateOnlineBanner() {
  const banner = document.getElementById("offline-banner");
  if (banner) {
    banner.classList.toggle("hidden", navigator.onLine);
  }
}

async function bootstrap() {
  initPWAInstall();
  updateOnlineBanner();
  window.addEventListener("online", updateOnlineBanner);
  window.addEventListener("offline", updateOnlineBanner);

  for (const evt of ["click", "keydown", "touchstart"]) {
    window.addEventListener(evt, resetIdleTimer, { passive: true });
  }

  document.getElementById("back-btn").addEventListener("click", () => {
    window.history.back();
  });
  document.getElementById("shop-switch-pill").addEventListener("click", () => {
    window.location.hash = "#/shops";
  });
  document.getElementById("top-voice-btn").addEventListener("click", () => {
    openVoiceCommandSheet(appState, () => route());
  });

  const refreshed = await refreshSession();
  if (refreshed && refreshed.access_token) {
    try {
      const me = await apiRequest("/auth/me");
      await appState.onAuthenticated(me);
    } catch {
      clearAccessToken();
    }
  }

  window.addEventListener("hashchange", route);
  if (!window.location.hash) {
    if (!appState.user) {
      window.location.hash = "#/login";
    } else if (appState.user.role === "PLATFORM_ADMIN") {
      window.location.hash = "#/platform";
    } else {
      window.location.hash = "#/home";
    }
  } else {
    route();
  }
}

bootstrap();
