import { apiRequest, clearAccessToken } from "../api.js";
import { clearNode, createPasswordField, el, formatShopDateTime, friendlyError, showToast } from "../ui.js";

async function sha256Hex(text) {
  const buf = await window.crypto.subtle.digest("SHA-256", new TextEncoder().encode(text));
  return Array.from(new Uint8Array(buf))
    .map((b) => b.toString(16).padStart(2, "0"))
    .join("");
}

export async function renderAccountPage(root, appState) {
  clearNode(root);
  const user = appState.user;
  root.appendChild(el("h1", { className: "page-title", text: "My Account & Security" }));

  if (user && user.must_change_password) {
    root.appendChild(
      el("div", {
        className: "card",
        style: "border-color:var(--credit); background:var(--credit-soft);",
      }, [
        el("strong", { text: "Password Change Required" }),
        el("div", {
          className: "muted",
          text: "Your password was reset by the shop owner. Set a new password below before accessing customer ledgers.",
        }),
      ])
    );
  }

  // Change Password
  const { wrap: oldPassWrap, input: oldPass } = createPasswordField({ placeholder: "Current password" });
  const { wrap: newPassWrap, input: newPass } = createPasswordField({ placeholder: "New password (min 8 chars)" });
  const chgBtn = el("button", {
    type: "button",
    className: "btn btn-primary btn-block",
    text: "Change Password",
    onClick: async () => {
      chgBtn.disabled = true;
      try {
        await apiRequest("/auth/change-password", {
          method: "POST",
          body: { old_password: oldPass.value, new_password: newPass.value },
        });
        clearAccessToken();
        showToast("Password changed! Please sign in with your new password.", "success");
        appState.onLoggedOut();
      } catch (err) {
        chgBtn.disabled = false;
        showToast(friendlyError(err), "error");
      }
    },
  });
  root.appendChild(
    el("div", { className: "card" }, [
      el("strong", { text: "Change Password" }),
      el("div", { className: "field", style: "margin-top:0.65rem;" }, [el("label", { text: "Current Password" }), oldPassWrap]),
      el("div", { className: "field" }, [el("label", { text: "New Password" }), newPassWrap]),
      chgBtn,
    ])
  );

  // Two-Factor Authentication (TOTP)
  const tfaBox = el("div", { className: "card" });
  tfaBox.appendChild(el("strong", { text: "Authenticator 2FA (TOTP)" }));
  if (user.is_2fa_enabled) {
    tfaBox.appendChild(el("div", { className: "badge badge-success", style: "margin:0.5rem 0;", text: "2FA Enabled" }));
    const { wrap: disPassWrap, input: disPass } = createPasswordField({ placeholder: "Enter password to disable 2FA" });
    tfaBox.appendChild(el("div", { className: "field" }, [disPassWrap]));
    tfaBox.appendChild(
      el("button", {
        type: "button",
        className: "btn btn-outline btn-block",
        text: "Disable 2FA",
        onClick: async () => {
          try {
            await apiRequest("/auth/2fa/disable", { method: "POST", body: { password: disPass.value } });
            appState.user.is_2fa_enabled = false;
            showToast("2FA disabled.", "success");
            renderAccountPage(root, appState);
          } catch (err) {
            showToast(friendlyError(err), "error");
          }
        },
      })
    );
  } else {
    const setupArea = el("div", { style: "margin-top:0.5rem;" });
    tfaBox.appendChild(
      el("button", {
        type: "button",
        className: "btn btn-outline btn-block",
        style: "margin-top:0.5rem;",
        text: "Set Up TOTP 2FA",
        onClick: async () => {
          try {
            const res = await apiRequest("/auth/2fa/setup", { method: "POST" });
            clearNode(setupArea);
            const codeIn = el("input", { type: "text", inputmode: "numeric", className: "input", placeholder: "Enter 6-digit code from app" });
            setupArea.appendChild(el("div", { className: "muted", text: `Secret key: ${res.secret}` }));
            setupArea.appendChild(el("div", { className: "field", style: "margin-top:0.5rem;" }, [codeIn]));
            setupArea.appendChild(
              el("button", {
                type: "button",
                className: "btn btn-primary btn-block",
                text: "Verify & Enable 2FA",
                onClick: async () => {
                  await apiRequest("/auth/2fa/verify", { method: "POST", body: { totp_code: codeIn.value.trim() } });
                  appState.user.is_2fa_enabled = true;
                  showToast("2FA enabled!", "success");
                  renderAccountPage(root, appState);
                },
              })
            );
          } catch (err) {
            showToast(friendlyError(err), "error");
          }
        },
      })
    );
    tfaBox.appendChild(setupArea);
  }
  root.appendChild(tfaBox);

  // Device Quick PIN Lock (hashed locally on device)
  const hasPin = Boolean(localStorage.getItem("angadi_device_pin_hash"));
  const pinIn = el("input", { type: "password", inputmode: "numeric", maxLength: 6, className: "input", placeholder: "4-6 digit quick lock PIN" });
  root.appendChild(
    el("div", { className: "card" }, [
      el("strong", { text: "Device Quick PIN Lock" }),
      el("p", { className: "muted", text: hasPin ? "PIN lock is active on this device." : "Protects the screen if your shop phone is shared." }),
      el("div", { className: "field" }, [pinIn]),
      el("div", { className: "btn-row" }, [
        el("button", {
          type: "button",
          className: "btn btn-outline",
          text: hasPin ? "Update PIN" : "Enable PIN Lock",
          onClick: async () => {
            if (pinIn.value.trim().length < 4) {
              showToast("Enter at least 4 digits.", "error");
              return;
            }
            const hash = await sha256Hex(pinIn.value.trim());
            localStorage.setItem("angadi_device_pin_hash", hash);
            showToast("Device PIN saved.", "success");
            renderAccountPage(root, appState);
          },
        }),
        hasPin
          ? el("button", {
              type: "button",
              className: "btn btn-outline",
              text: "Lock Screen Now",
              onClick: () => appState.lockScreen(),
            })
          : null,
        hasPin
          ? el("button", {
              type: "button",
              className: "btn btn-outline",
              text: "Remove PIN",
              onClick: () => {
                localStorage.removeItem("angadi_device_pin_hash");
                showToast("Device PIN removed.", "success");
                renderAccountPage(root, appState);
              },
            })
          : null,
      ]),
    ])
  );

  // Active Sessions
  const sessWrap = el("div", { className: "card" }, [el("strong", { text: "Active Sessions" }), el("div", { className: "muted", text: "Loading..." })]);
  root.appendChild(sessWrap);
  try {
    const sessions = await apiRequest("/auth/sessions");
    clearNode(sessWrap);
    sessWrap.appendChild(el("strong", { text: "Active Sessions" }));
    for (const s of sessions || []) {
      sessWrap.appendChild(
        el("div", { style: "display:flex; justify-content:space-between; align-items:center; padding:0.5rem 0; border-top:1px solid var(--border-light); gap:0.5rem;" }, [
          el("div", {}, [
            el("div", { style: "font-weight:700;", text: `${s.current ? "This Device" : "Session"} • ${s.ip || "Unknown IP"}` }),
            el("div", { className: "muted", text: formatShopDateTime(s.created_at) }),
          ]),
          !s.current
            ? el("button", {
                type: "button",
                className: "btn btn-outline btn-sm",
                text: "Revoke",
                onClick: async () => {
                  await apiRequest(`/auth/sessions/${s.id}`, { method: "DELETE" });
                  showToast("Session revoked.", "success");
                  renderAccountPage(root, appState);
                },
              })
            : el("span", { className: "badge badge-success", text: "Current" }),
        ])
      );
    }
  } catch (err) {
    clearNode(sessWrap);
    sessWrap.appendChild(el("div", { className: "badge badge-danger", text: friendlyError(err) }));
  }

  // Logout actions
  root.appendChild(
    el("div", { className: "btn-row" }, [
      el("button", {
        type: "button",
        className: "btn btn-outline",
        text: "Logout",
        onClick: async () => {
          await apiRequest("/auth/logout", { method: "POST" }).catch(() => {});
          clearAccessToken();
          appState.onLoggedOut();
        },
      }),
      el("button", {
        type: "button",
        className: "btn btn-credit",
        text: "Logout All Devices",
        onClick: async () => {
          await apiRequest("/auth/logout-all", { method: "POST" }).catch(() => {});
          clearAccessToken();
          appState.onLoggedOut();
        },
      }),
    ])
  );
}
