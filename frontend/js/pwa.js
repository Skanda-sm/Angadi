import { el, openSheet, showToast } from "./ui.js";

let deferredPrompt = null;
let bannerDismissed = false;

export function isStandaloneApp() {
  return (
    window.matchMedia("(display-mode: standalone)").matches ||
    window.navigator.standalone === true
  );
}

export function isIOSDevice() {
  return /iphone|ipad|ipod/i.test(window.navigator.userAgent || "");
}

function updateInstallUI() {
  const banner = document.getElementById("install-banner");
  const topBtn = document.getElementById("top-install-btn");
  if (!banner || !topBtn) return;

  if (isStandaloneApp()) {
    banner.classList.add("hidden");
    topBtn.classList.add("hidden");
    return;
  }

  topBtn.classList.remove("hidden");
  const canAutoShow = Boolean(deferredPrompt) || isIOSDevice();
  if (canAutoShow && !bannerDismissed) {
    banner.classList.remove("hidden");
  }
}

export function showInstallGuideSheet() {
  openSheet((sheet, close) => {
    sheet.appendChild(el("h2", { className: "page-title", text: "Install Angadi on Your Phone" }));
    sheet.appendChild(
      el("p", {
        className: "muted",
        text: "Install Angadi Khata just like a native mobile app so it opens full-screen from your home screen.",
      })
    );

    if (deferredPrompt) {
      sheet.appendChild(
        el("button", {
          type: "button",
          className: "btn btn-primary btn-block",
          text: "📲 Install App Now",
          onClick: async () => {
            await triggerInstallPrompt();
            close();
          },
        })
      );
      return;
    }

    if (isIOSDevice()) {
      sheet.appendChild(
        el("div", { className: "card" }, [
          el("strong", { text: "On iPhone / iPad (Safari):" }),
          el("ol", {}, [
            el("li", { text: "Tap the Share button (square with up arrow) at the bottom of Safari." }),
            el("li", { text: "Scroll down and tap 'Add to Home Screen'." }),
            el("li", { text: "Tap 'Add' in the top-right corner." }),
          ]),
        ])
      );
    } else {
      sheet.appendChild(
        el("div", { className: "card" }, [
          el("strong", { text: "On Android (Chrome / Samsung Internet):" }),
          el("ol", {}, [
            el("li", { text: "Tap the browser menu (⋮) in the top-right corner." }),
            el("li", { text: "Tap 'Install app' or 'Add to Home screen'." }),
            el("li", { text: "Confirm by tapping 'Install' — the Angadi icon will appear on your home screen." }),
          ]),
        ])
      );
    }

    sheet.appendChild(
      el("button", {
        type: "button",
        className: "btn btn-outline btn-block",
        text: "Got it",
        onClick: () => close(),
      })
    );
  });
}

export async function triggerInstallPrompt() {
  if (isStandaloneApp()) {
    showToast("Angadi is already installed on your device!", "success");
    return;
  }
  if (deferredPrompt) {
    deferredPrompt.prompt();
    const choice = await deferredPrompt.userChoice;
    deferredPrompt = null;
    updateInstallUI();
    if (choice && choice.outcome === "accepted") {
      showToast("Installing Angadi app on your home screen!", "success");
    }
    return;
  }
  showInstallGuideSheet();
}

export function initPWAInstall() {
  if ("serviceWorker" in navigator) {
    navigator.serviceWorker.register("/sw.js").catch(() => {});
  }

  window.addEventListener("beforeinstallprompt", (e) => {
    e.preventDefault();
    deferredPrompt = e;
    updateInstallUI();
  });

  window.addEventListener("appinstalled", () => {
    deferredPrompt = null;
    updateInstallUI();
    showToast("Angadi app installed!", "success");
  });

  const bannerBtn = document.getElementById("install-banner-btn");
  const dismissBtn = document.getElementById("install-banner-dismiss");
  const topBtn = document.getElementById("top-install-btn");

  if (bannerBtn) bannerBtn.addEventListener("click", triggerInstallPrompt);
  if (topBtn) topBtn.addEventListener("click", triggerInstallPrompt);
  if (dismissBtn) {
    dismissBtn.addEventListener("click", () => {
      bannerDismissed = true;
      document.getElementById("install-banner")?.classList.add("hidden");
    });
  }

  updateInstallUI();
}
