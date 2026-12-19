import { apiRequest, setAccessToken } from "../api.js";
import { clearNode, createPasswordField, el, friendlyError, showToast } from "../ui.js";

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

  let needsAdminSetup = false;
  const setupNotice = el(
    "div",
    {
      className: "hidden",
      style:
        "margin-bottom:1rem; padding:0.85rem; border-radius:12px; background:var(--surface-alt); border:1px solid var(--primary);",
    },
    [
      el("div", { style: "font-weight:700; margin-bottom:0.25rem;", text: "First-Time Setup Required" }),
      el("div", {
        className: "muted",
        style: "font-size:0.85rem; margin-bottom:0.65rem;",
        text: "No Admin or Shop Owner accounts exist yet. Create your Platform Admin account first.",
      }),
      el("a", {
        href: "#/admin-login",
        className: "btn btn-primary btn-block",
        text: "Set Up Platform Admin Account →",
      }),
    ]
  );
  const adminLink = el("a", {
    href: "#/admin-login",
    className: "muted",
    style: "font-weight:700; color:var(--primary);",
    text: "Platform Admin Login →",
  });
  apiRequest("/auth/admin-setup", { skipAuth: true })
    .then((st) => {
      if (st && st.needs_setup) {
        needsAdminSetup = true;
        setupNotice.classList.remove("hidden");
        adminLink.textContent = "Create First Platform Admin →";
      }
    })
    .catch(() => {});

  card.appendChild(setupNotice);

  const phoneInput = el("input", {
    type: "tel",
    className: "input",
    autocomplete: "tel",
    placeholder: "10-digit phone (e.g. 9876543210)",
    required: true,
  });
  const { wrap: passWrap, input: passInput } = createPasswordField({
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
        if (err.code === "INVALID_CREDENTIALS" && needsAdminSetup) {
          showToast("No accounts exist yet. Click 'Set Up Platform Admin Account →' above first.", "error");
          return;
        }
        showToast(friendlyError(err), "error");
      }
    },
  }, [
    el("div", { className: "field" }, [el("label", { text: "Phone or Email" }), phoneInput]),
    el("div", { className: "field" }, [el("label", { text: "Password" }), passWrap]),
    totpField,
    submitBtn,
  ]);

  card.appendChild(form);
  card.appendChild(
    el("div", { className: "muted", style: "margin-top:0.85rem; font-size:0.84rem;", text: "New shop owner accounts are created by the Platform Admin." })
  );
  card.appendChild(
    el("div", { className: "btn-row", style: "margin-top:0.65rem; justify-content:space-between;" }, [
      adminLink,
      el("a", { href: "#/reset", className: "muted", text: "Forgot password?" }),
    ])
  );

  wrap.appendChild(card);
  root.appendChild(wrap);
}

export async function renderAdminLoginPage(root, appState) {
  clearNode(root);
  const wrap = el("div", { className: "auth-wrap" });
  const card = el("div", { className: "card" });

  card.appendChild(el("span", { className: "badge badge-neutral", text: "Platform Administration" }));
  const titleEl = el("h1", { className: "page-title", style: "margin-top:0.35rem;", text: "Admin Portal Sign In" });
  const descEl = el("p", {
    className: "muted",
    text: "Sign in as Platform Admin to view all shop owners and create new owner accounts.",
  });
  const bodyBox = el("div", {}, [el("div", { className: "muted", text: "Checking admin status..." })]);

  card.appendChild(titleEl);
  card.appendChild(descEl);
  card.appendChild(bodyBox);
  card.appendChild(
    el("div", { style: "margin-top:0.85rem;" }, [
      el("a", { href: "#/login", className: "muted", text: "← Shop Owner & Staff Login" }),
    ])
  );
  wrap.appendChild(card);
  root.appendChild(wrap);

  let needsSetup = false;
  try {
    const st = await apiRequest("/auth/admin-setup", { skipAuth: true });
    needsSetup = Boolean(st && st.needs_setup);
  } catch {
    needsSetup = false;
  }

  clearNode(bodyBox);

  if (needsSetup) {
    titleEl.textContent = "Create First Platform Admin";
    descEl.textContent = "No admin account exists yet. Set your admin phone number and password below to activate the Admin Console.";

    const nameIn = el("input", { type: "text", className: "input", value: "Platform Admin", required: true });
    const phoneIn = el("input", { type: "tel", className: "input", placeholder: "Your 10-digit phone (e.g. 9876543210)", required: true });
    const { wrap: passWrap, input: passIn } = createPasswordField({
      placeholder: "Choose strong password (min 8 chars)",
      required: true,
    });
    const createBtn = el("button", { type: "submit", className: "btn btn-primary btn-block", text: "Create Admin Account" });

    bodyBox.appendChild(
      el("form", {
        onSubmit: async (e) => {
          e.preventDefault();
          createBtn.disabled = true;
          try {
            const data = await apiRequest("/auth/admin-setup/create", {
              method: "POST",
              skipAuth: true,
              body: {
                full_name: nameIn.value.trim(),
                phone: phoneIn.value.trim(),
                password: passIn.value,
              },
            });
            setAccessToken(data.access_token);
            await appState.onAuthenticated(data);
            showToast("Admin account created! Complete 2FA setup below.", "success");
            await showAdmin2FAEnrollment(data.totp_setup);
          } catch (err) {
            createBtn.disabled = false;
            showToast(friendlyError(err), "error");
          }
        },
      }, [
        el("div", { className: "field" }, [el("label", { text: "Admin Name" }), nameIn]),
        el("div", { className: "field" }, [el("label", { text: "Admin Phone Number *" }), phoneIn]),
        el("div", { className: "field" }, [el("label", { text: "Admin Password *" }), passWrap]),
        createBtn,
      ])
    );
    return;
  }

  // Standard Admin Sign In
  const phoneInput = el("input", {
    type: "tel",
    className: "input",
    autocomplete: "tel",
    placeholder: "Admin phone number",
    required: true,
  });
  const { wrap: adminPassWrap, input: passInput } = createPasswordField({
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

  bodyBox.appendChild(
    el("form", {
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
            await showAdmin2FAEnrollment(null);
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
      el("div", { className: "field" }, [el("label", { text: "Password" }), adminPassWrap]),
      el("div", { className: "field" }, [el("label", { text: "Authenticator 2FA Code" }), totpInput]),
      submitBtn,
    ])
  );

  async function showAdmin2FAEnrollment(existingSetup) {
    clearNode(bodyBox);
    titleEl.textContent = "Set Up Mandatory Admin 2FA";
    descEl.textContent = "Add this secret key in Google Authenticator / Authy, then enter the 6-digit code to open the Admin Console.";
    try {
      const setup = existingSetup || (await apiRequest("/auth/2fa/setup", { method: "POST" }));
      bodyBox.appendChild(
        el("div", { className: "card", style: "background:var(--surface-alt); word-break:break-all;" }, [
          el("div", { className: "muted", text: "Authenticator Secret Key (copy into app):" }),
          el("strong", { text: setup.secret }),
        ])
      );
      const codeIn = el("input", {
        type: "text",
        inputmode: "numeric",
        maxLength: 6,
        className: "input",
        placeholder: "6-digit code from Authenticator app",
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
      bodyBox.appendChild(el("div", { className: "field" }, [el("label", { text: "Verification Code" }), codeIn]));
      bodyBox.appendChild(verBtn);
    } catch (err) {
      bodyBox.appendChild(el("div", { className: "badge badge-danger", text: friendlyError(err) }));
    }
  }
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
  const { wrap: newPassWrap, input: newPassInput } = createPasswordField({
    placeholder: "New password (min 8 chars)",
  });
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
  card.appendChild(el("div", { className: "field" }, [el("label", { text: "New Password" }), newPassWrap]));
  card.appendChild(resetBtn);
  card.appendChild(
    el("div", { style: "margin-top:0.85rem;" }, [
      el("a", { href: "#/login", className: "muted", text: "← Back to sign in" }),
    ])
  );

  wrap.appendChild(card);
  root.appendChild(wrap);
}
