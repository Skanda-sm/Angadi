import { isStandaloneApp, triggerInstallPrompt } from "../pwa.js";
import { clearNode, el } from "../ui.js";

export async function renderMorePage(root, appState) {
  clearNode(root);
  const isOwner = appState.user && appState.user.role === "OWNER";

  root.appendChild(el("h1", { className: "page-title", text: appState.t("nav_more") }));

  if (!isStandaloneApp()) {
    root.appendChild(
      el("div", { className: "card", style: "border-color:var(--primary);" }, [
        el("strong", { text: "📲 Install Angadi Mobile App" }),
        el("p", {
          className: "muted",
          text: "Add Angadi Khata to your phone's home screen for fast full-screen launch.",
        }),
        el("button", {
          type: "button",
          className: "btn btn-primary btn-block",
          text: appState.t("install_app"),
          onClick: () => triggerInstallPrompt(),
        }),
      ])
    );
  }

  const links = [
    {
      title: "🏪 My Shops (Switch / Add Branch)",
      sub: `Active: ${appState.shop ? appState.shop.name : "-"} (${(appState.shops || []).length} shop${(appState.shops || []).length === 1 ? "" : "s"})`,
      hash: "#/shops",
    },
    {
      title: "🧾 All Transactions",
      sub: "Search and filter every credit, payment, adjustment, and reversal",
      hash: "#/transactions",
    },
    ...(isOwner
      ? [
          {
            title: "💬 Reminders & Delivery Log",
            sub: "Send bulk WhatsApp/SMS reminders and review history",
            hash: "#/reminders",
          },
          {
            title: "👥 Staff Accounts",
            sub: "Add staff, activate/disable access, or reset temporary password",
            hash: "#/staff",
          },
          {
            title: "⚙️ Shop Settings & Rules",
            sub: "Ledger window (1–12 months), credit limits, backdating, language",
            hash: "#/settings",
          },
        ]
      : []),
    {
      title: "🔒 My Account & Security",
      sub: "Change password, TOTP 2FA, device PIN lock, active sessions, logout",
      hash: "#/account",
    },
  ];

  for (const item of links) {
    root.appendChild(
      el("button", {
        type: "button",
        className: "customer-card",
        onClick: () => { window.location.hash = item.hash; },
      }, [
        el("div", {}, [
          el("div", { className: "customer-name", text: item.title }),
          el("div", { className: "muted", text: item.sub }),
        ]),
        el("span", { style: "font-weight:800; color:var(--primary);", text: "→" }),
      ])
    );
  }
}
