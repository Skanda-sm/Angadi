import { apiRequest, setAccessToken } from "../api.js";
import { clearNode, el, friendlyError, showToast } from "../ui.js";

export function renderLoginPage(root, appState) {
  clearNode(root);
  const wrap = el("div", { className: "auth-wrap" });
  const card = el("div", { className: "card" });

  card.appendChild(el("h1", { className: "page-title", text: "Angadi Khata" }));
  card.appendChild(
    el("p", {
      className: "muted",
      text: "Shop Owner & Staff Sign In — multi-shop credit ledger (Udhaar Khata).",
    })
  );

  const phoneInput = el("input", {
    type: "tel",
    className: "input",
    autocomplete: "tel",
    placeholder: "10-digit phone (e.g. 9876543210)",
    required: true,
  });
  const passInput = el("input", {
    type: "password",
    className: "input",
    autocomplete: "current-password",
    placeholder: "Password",
    required: true,
  });
  const totpInput = el("input", {
    type: "text",
    inputmode: "numeric",
    className: "input",
    placeholder: "6-digit 2FA code",
  });
  const totpField = el("div", { className: "field hidden" }, [
    el("label", { text: "Authenticator 2FA Code" }),
    totpInput,
  ]);
  const submitBtn = el("button", {
    type: "submit",
    className: "btn btn-primary btn-block",
    text: "Sign In",
  });

  const form = el("form", {
    onSubmit: async (e) => {
      e.preventDefault();
      submitBtn.disabled = true;
      try {
        const body = { phone: phoneInput.value.trim(), password: passInput.value };
        if (totpInput.value.trim()) body.totp_code = totpInput.value.trim();
        const data = await apiRequest("/auth/login", {
          method: "POST",
          skipAuth: true,
          body,
        });
        setAccessToken(data.access_token);
        await appState.onAuthenticated(data);
        if (data.user && data.user.role === "PLATFORM_ADMIN") {
          window.location.hash = "#/platform";
        } else {
          window.location.hash = data.user && data.user.must_change_password ? "#/account" : "#/home";
        }
      } catch (err) {
        submitBtn.disabled = false;
        if (err.code === "TOTP_REQUIRED") {
          totpField.classList.remove("hidden");
          totpInput.focus();
        }
        showToast(friendlyError(err), "error");
      }
    },
  }, [
    el("div", { className: "field" }, [el("label", { text: "Phone or Email" }), phoneInput]),
    el("div", { className: "field" }, [el("label", { text: "Password" }), passInput]),
    totpField,
    submitBtn,
  ]);

  card.appendChild(form);
  card.appendChild(
    el("div", { className: "muted", style: "margin-top:0.85rem; font-size:0.84rem;", text: "New shop owner accounts are created by the Platform Admin." })
  );
  card.appendChild(
    el("div", { className: "btn-row", style: "margin-top:0.65rem; justify-content:space-between;" }, [
      el("a", { href: "#/admin-login", className: "muted", style: "font-weight:700; color:var(--primary);", text: "Platform Admin Login →" }),
      el("a", { href: "#/reset", className: "muted", text: "Forgot password?" }),
    ])
  );

  wrap.appendChild(card);
  root.appendChild(wrap);
}

export function renderAdminLoginPage(root, appState) {
  clearNode(root);
  const wrap = el("div", { className: "auth-wrap" });
  const card = el("div", { className: "card" });

  card.appendChild(el("span", { className: "badge badge-neutral", text: "Platform Administration" }));
  card.appendChild(el("h1", { className: "page-title", style: "margin-top:0.35rem;", text: "Admin Portal Sign In" }));
  card.appendChild(
    el("p", {
      className: "muted",
      text: "Sign in as Platform Admin to view all shop owners and create new owner accounts.",
    })
  );

  const phoneInput = el("input", {
    type: "tel",
    className: "input",
    autocomplete: "tel",
    placeholder: "Admin phone number",
    required: true,
  });
  const passInput = el("input", {
    type: "password",
    className: "input",
    autocomplete: "current-password",
    placeholder: "Password",
    required: true,
  });
  const totpInput = el("input", {
    type: "text",
    inputmode: "numeric",
    className: "input",
    placeholder: "6-digit Authenticator code (if 2FA enabled)",
  });
  const submitBtn = el("button", {
    type: "submit",
    className: "btn btn-primary btn-block",
    text: "Sign In to Admin Console",
  });
  const enrollBox = el("div", { className: "hidden", style: "margin-top:1rem;" });

  const form = el("form", {
    onSubmit: async (e) => {
      e.preventDefault();
      submitBtn.disabled = true;
      try {
        const body = { phone: phoneInput.value.trim(), password: passInput.value };
        if (totpInput.value.trim()) body.totp_code = totpInput.value.trim();
        const data = await apiRequest("/auth/login", {
          method: "POST",
          skipAuth: true,
          body,
        });
        if (!data.user || data.user.role !== "PLATFORM_ADMIN") {
          submitBtn.disabled = false;
          showToast("This portal is restricted to Platform Admins.", "error");
          return;
        }
        setAccessToken(data.access_token);
        await appState.onAuthenticated(data);

        if (!data.user.is_2fa_enabled) {
          // Mandatory first-login TOTP enrollment for bootstrapped Platform Admin
          await showAdmin2FAEnrollment(data);
          return;
        }
        window.location.hash = "#/platform";
      } catch (err) {
        submitBtn.disabled = false;
        showToast(friendlyError(err), "error");
      }
    },
  }, [
    el("div", { className: "field" }, [el("label", { text: "Admin Phone" }), phoneInput]),
    el("div", { className: "field" }, [el("label", { text: "Password" }), passInput]),
    el("div", { className: "field" }, [el("label", { text: "Authenticator 2FA Code" }), totpInput]),
    submitBtn,
  ]);

  async function showAdmin2FAEnrollment() {
    form.classList.add("hidden");
    enrollBox.classList.remove("hidden");
    clearNode(enrollBox);
    enrollBox.appendChild(el("strong", { text: "Set Up Mandatory Admin 2FA" }));
    enrollBox.appendChild(
      el("p", {
        className: "muted",
        text: "Add this secret key in Google Authenticator / Authy, then enter the 6-digit code to open the Admin Console.",
      })
    );
    try {
      const setup = await apiRequest("/auth/2fa/setup", { method: "POST" });
      enrollBox.appendChild(
        el("div", { className: "card", style: "background:var(--surface-alt); word-break:break-all;" }, [
          el("div", { className: "muted", text: "Secret Key:" }),
          el("strong", { text: setup.secret }),
        ])
      );
      const codeIn = el("input", {
        type: "text",
        inputmode: "numeric",
        maxLength: 6,
        className: "input",
        placeholder: "6-digit code",
      });
      const verBtn = el("button", {
        type: "button",
        className: "btn btn-primary btn-block",
        text: "Verify & Open Admin Console",
        onClick: async () => {
          verBtn.disabled = true;
          try {
            await apiRequest("/auth/2fa/verify", {
              method: "POST",
              body: { totp_code: codeIn.value.trim() },
            });
            appState.user.is_2fa_enabled = true;
            showToast("Admin 2FA enabled!", "success");
            window.location.hash = "#/platform";
          } catch (err) {
            verBtn.disabled = false;
            showToast(friendlyError(err), "error");
          }
        },
      });
      enrollBox.appendChild(el("div", { className: "field" }, [el("label", { text: "Verification Code" }), codeIn]));
      enrollBox.appendChild(verBtn);
    } catch (err) {
      enrollBox.appendChild(el("div", { className: "badge badge-danger", text: friendlyError(err) }));
    }
  }

  card.appendChild(form);
  card.appendChild(enrollBox);
  card.appendChild(
    el("div", { style: "margin-top:0.85rem;" }, [
      el("a", { href: "#/login", className: "muted", text: "← Shop Owner & Staff Login" }),
    ])
  );
  wrap.appendChild(card);
  root.appendChild(wrap);
}

export function renderRegisterPage(root) {
  clearNode(root);
  const wrap = el("div", { className: "auth-wrap" });
  const card = el("div", { className: "card" });
  card.appendChild(el("h1", { className: "page-title", text: "Owner Registration" }));
  card.appendChild(
    el("p", {
      className: "muted",
      text: "Self-registration is disabled. Only the Platform Admin can create new Shop Owner accounts.",
    })
  );
  card.appendChild(
    el("div", { className: "btn-row" }, [
      el("a", { href: "#/admin-login", className: "btn btn-primary", text: "Platform Admin Login" }),
      el("a", { href: "#/login", className: "btn btn-outline", text: "Shop Login" }),
    ])
  );
  wrap.appendChild(card);
  root.appendChild(wrap);
}

export function renderResetPasswordPage(root) {
  clearNode(root);
  const wrap = el("div", { className: "auth-wrap" });
  const card = el("div", { className: "card" });
  card.appendChild(el("h1", { className: "page-title", text: "Reset Password" }));

  const phoneInput = el("input", { type: "tel", className: "input", placeholder: "9876543210" });
  const otpInput = el("input", { type: "text", inputmode: "numeric", className: "input", placeholder: "6-digit OTP" });
  const newPassInput = el("input", { type: "password", className: "input", placeholder: "New password (min 8 chars)" });
  const devHint = el("div", { className: "hidden badge badge-warn", style: "margin-bottom:0.5rem;" });

  const sendOtpBtn = el("button", {
    type: "button",
    className: "btn btn-outline btn-block",
    text: "Send Reset OTP",
    onClick: async () => {
      try {
        const res = await apiRequest("/auth/forgot-password", {
          method: "POST",
          skipAuth: true,
          body: { phone: phoneInput.value.trim() },
        });
        showToast("OTP sent if account exists.", "success");
        if (res && res.dev_otp) {
          devHint.textContent = `Dev OTP: ${res.dev_otp}`;
          devHint.classList.remove("hidden");
          otpInput.value = res.dev_otp;
        }
      } catch (err) {
        showToast(friendlyError(err), "error");
      }
    },
  });

  const resetBtn = el("button", {
    type: "button",
    className: "btn btn-primary btn-block",
    text: "Update Password",
    onClick: async () => {
      try {
        await apiRequest("/auth/reset-password", {
          method: "POST",
          skipAuth: true,
          body: {
            phone: phoneInput.value.trim(),
            otp: otpInput.value.trim(),
            new_password: newPassInput.value,
          },
        });
        showToast("Password updated! Please sign in.", "success");
        window.location.hash = "#/login";
      } catch (err) {
        showToast(friendlyError(err), "error");
      }
    },
  });

  card.appendChild(el("div", { className: "field" }, [el("label", { text: "Phone" }), phoneInput]));
  card.appendChild(sendOtpBtn);
  card.appendChild(el("div", { style: "height:0.75rem;" }));
  card.appendChild(devHint);
  card.appendChild(el("div", { className: "field" }, [el("label", { text: "OTP" }), otpInput]));
  card.appendChild(el("div", { className: "field" }, [el("label", { text: "New Password" }), newPassInput]));
  card.appendChild(resetBtn);
  card.appendChild(
    el("div", { style: "margin-top:0.85rem;" }, [
      el("a", { href: "#/login", className: "muted", text: "← Back to sign in" }),
    ])
  );

  wrap.appendChild(card);
  root.appendChild(wrap);
}
