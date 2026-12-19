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
      text: "Sign in to your multi-shop credit ledger (Udhaar Khata).",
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
        window.location.hash = data.user && data.user.must_change_password ? "#/account" : "#/home";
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
    el("div", { className: "btn-row", style: "margin-top:0.85rem; justify-content:space-between;" }, [
      el("a", { href: "#/register", className: "muted", text: "Register a new shop" }),
      el("a", { href: "#/reset", className: "muted", text: "Forgot password?" }),
    ])
  );

  // Helpful quick-fill demo credentials card if demo shops are seeded
  const demoCard = el("div", { className: "card" }, [
    el("div", { className: "section-title", text: "Quick Demo Access" }),
    el("p", {
      className: "muted",
      text: "Try our seeded multi-shop demo owner (2 shops) or register your own shop above.",
    }),
    el("button", {
      type: "button",
      className: "btn btn-outline btn-block",
      text: "Fill Demo Owner (9876543210)",
      onClick: () => {
        phoneInput.value = "9876543210";
        passInput.value = "AngadiDemo@2026";
      },
    }),
  ]);

  wrap.appendChild(card);
  wrap.appendChild(demoCard);
  root.appendChild(wrap);
}

export function renderRegisterPage(root, appState) {
  clearNode(root);
  const wrap = el("div", { className: "auth-wrap" });
  const card = el("div", { className: "card" });

  card.appendChild(el("h1", { className: "page-title", text: "Register Your Shop" }));

  const shopInput = el("input", { type: "text", className: "input", placeholder: "e.g. Sri Lakshmi Kirana", required: true });
  const ownerInput = el("input", { type: "text", className: "input", placeholder: "Owner full name", required: true });
  const phoneInput = el("input", { type: "tel", className: "input", autocomplete: "tel", placeholder: "9876543210", required: true });
  const cityInput = el("input", { type: "text", className: "input", placeholder: "City (optional)" });
  const passInput = el("input", { type: "password", className: "input", placeholder: "Min 8 characters", required: true });

  const regBtn = el("button", { type: "submit", className: "btn btn-primary btn-block", text: "Register & Send OTP" });
  const otpBox = el("div", { className: "hidden", style: "margin-top:1rem;" });

  const form = el("form", {
    onSubmit: async (e) => {
      e.preventDefault();
      regBtn.disabled = true;
      try {
        const res = await apiRequest("/auth/register-shop", {
          method: "POST",
          skipAuth: true,
          body: {
            shop_name: shopInput.value.trim(),
            owner_name: ownerInput.value.trim(),
            phone: phoneInput.value.trim(),
            city: cityInput.value.trim(),
            password: passInput.value,
            accept_terms: true,
          },
        });
        showToast("Shop created! Enter OTP to activate.", "success");
        showOTPStep(phoneInput.value.trim(), res.dev_otp);
      } catch (err) {
        regBtn.disabled = false;
        showToast(friendlyError(err), "error");
      }
    },
  }, [
    el("div", { className: "field" }, [el("label", { text: "Shop Name" }), shopInput]),
    el("div", { className: "field" }, [el("label", { text: "Owner Name" }), ownerInput]),
    el("div", { className: "field" }, [el("label", { text: "Mobile Number" }), phoneInput]),
    el("div", { className: "field" }, [el("label", { text: "City" }), cityInput]),
    el("div", { className: "field" }, [el("label", { text: "Password" }), passInput]),
    regBtn,
  ]);

  function showOTPStep(phone, devOtp) {
    clearNode(otpBox);
    otpBox.classList.remove("hidden");
    const otpInput = el("input", {
      type: "text",
      inputmode: "numeric",
      maxLength: 6,
      className: "input",
      placeholder: "6-digit OTP",
      value: devOtp || "",
    });
    if (devOtp) {
      otpBox.appendChild(
        el("div", { className: "badge badge-warn", style: "margin-bottom:0.5rem;", text: `Dev OTP: ${devOtp}` })
      );
    }
    const verifyBtn = el("button", {
      type: "button",
      className: "btn btn-payment btn-block",
      text: "Verify OTP & Open Shop",
      onClick: async () => {
        verifyBtn.disabled = true;
        try {
          const data = await apiRequest("/auth/verify-otp", {
            method: "POST",
            skipAuth: true,
            body: { phone, otp: otpInput.value.trim() },
          });
          setAccessToken(data.access_token);
          await appState.onAuthenticated(data);
          window.location.hash = "#/home";
        } catch (err) {
          verifyBtn.disabled = false;
          showToast(friendlyError(err), "error");
        }
      },
    });
    otpBox.appendChild(el("div", { className: "field" }, [el("label", { text: "Enter 6-Digit OTP" }), otpInput]));
    otpBox.appendChild(verifyBtn);
  }

  card.appendChild(form);
  card.appendChild(otpBox);
  card.appendChild(
    el("div", { style: "margin-top:0.85rem;" }, [
      el("a", { href: "#/login", className: "muted", text: "← Back to sign in" }),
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
