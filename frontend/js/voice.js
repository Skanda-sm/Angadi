import { apiRequest, newIdempotencyKey } from "./api.js";
import { closeSheet, el, formatINR, friendlyError, openSheet, showToast, clearNode } from "./ui.js";

function speakConfirmation(text) {
  try {
    if (!("speechSynthesis" in window)) return;
    window.speechSynthesis.cancel();
    const utter = new SpeechSynthesisUtterance(text);
    utter.lang = "en-IN";
    utter.rate = 1.02;
    window.speechSynthesis.speak(utter);
  } catch {
    // Ignore TTS errors cleanly
  }
}

export function openVoiceCommandSheet(appState, onSavedCallback) {
  const SpeechRec = window.SpeechRecognition || window.webkitSpeechRecognition;
  let recognition = null;
  let isListening = false;
  let idemKey = newIdempotencyKey();

  openSheet((sheet, close) => {
    sheet.appendChild(el("h2", { className: "page-title", text: "🎙️ Voice Ledger Entry" }));
    sheet.appendChild(
      el("p", {
        className: "muted",
        text: "Say something like \"Add 500 for Ramesh\" or \"Ramesh paid 1000 by UPI\". You always verify before saving.",
      })
    );

    const langSelect = el("select", { className: "select", "aria-label": "Voice recognition language" }, [
      el("option", { value: "en-IN", text: "English (India) / Hinglish / Kannada names" }),
      el("option", { value: "kn-IN", text: "Kannada (India)" }),
      el("option", { value: "hi-IN", text: "Hindi (India)" }),
    ]);

    const micBtn = el("button", {
      type: "button",
      className: "voice-pulse",
      text: "🎙️",
      "aria-label": "Tap to speak",
    });
    const statusLabel = el("div", {
      className: "muted",
      text: SpeechRec ? "Tap the microphone and speak clearly" : "Live mic unavailable in this browser — type your command below",
    });

    const micCenter = el("div", {
      style: "display:flex; flex-direction:column; align-items:center; gap:0.5rem; margin:0.75rem 0;",
    }, [micBtn, statusLabel]);

    const transcriptInput = el("input", {
      type: "text",
      className: "input",
      placeholder: "e.g. Add 500 credit for Ramesh for rice",
      "aria-label": "Voice command text",
    });

    const sampleRow = el("div", { className: "chip-row" }, [
      "Add 500 for Ramesh",
      "Ramesh paid 1000 by UPI",
      "Give 350 to Suresh for groceries",
      "Check balance for Anitha",
    ].map((sample) =>
      el("button", {
        type: "button",
        className: "chip",
        text: sample,
        onClick: () => {
          transcriptInput.value = sample;
          runParse();
        },
      })
    ));

    const parseBtn = el("button", {
      type: "button",
      className: "btn btn-outline btn-block",
      text: "Understand Command",
      onClick: () => runParse(),
    });

    const resultBox = el("div", { style: "margin-top:0.85rem;" });

    sheet.appendChild(el("div", { className: "field" }, [el("label", { text: "Voice Language" }), langSelect]));
    sheet.appendChild(micCenter);
    sheet.appendChild(el("div", { className: "field" }, [el("label", { text: "Spoken / Typed Command" }), transcriptInput]));
    sheet.appendChild(sampleRow);
    sheet.appendChild(parseBtn);
    sheet.appendChild(resultBox);

    async function runParse() {
      const text = transcriptInput.value.trim();
      if (!text) return;
      clearNode(resultBox);
      resultBox.appendChild(el("div", { className: "muted", text: "Understanding command..." }));
      try {
        const parsed = await apiRequest("/voice/parse", {
          method: "POST",
          body: { transcript: text },
        });
        renderParsedPreview(parsed);
      } catch (err) {
        clearNode(resultBox);
        resultBox.appendChild(el("div", { className: "badge badge-danger", text: friendlyError(err) }));
      }
    }

    function renderParsedPreview(parsed) {
      clearNode(resultBox);
      idemKey = newIdempotencyKey();

      if (parsed.intent === "OPEN_CUSTOMER" && parsed.matched_customer) {
        const cust = parsed.matched_customer;
        resultBox.appendChild(
          el("div", { className: "card" }, [
            el("div", { className: "customer-name", text: `Open ${cust.name}'s ledger` }),
            el("div", { className: "muted", text: `Current balance: ${formatINR(cust.current_balance)}` }),
            el("button", {
              type: "button",
              className: "btn btn-primary btn-block",
              style: "margin-top:0.65rem;",
              text: "Open Customer Ledger",
              onClick: () => {
                close();
                window.location.hash = `#/customers/${cust.id}`;
              },
            }),
          ])
        );
        return;
      }

      let selectedIntent = parsed.intent === "PAYMENT" ? "PAYMENT" : "CREDIT";
      let selectedCustomerId = parsed.matched_customer ? parsed.matched_customer.id : "";
      let selectedMode = parsed.payment_mode || "CASH";

      const card = el("div", { className: "card" });
      card.appendChild(el("div", { className: "section-title", text: "Verify Before Saving" }));

      // Intent toggle
      const creditChip = el("button", { type: "button", className: "chip", text: "Give Credit (+)" });
      const payChip = el("button", { type: "button", className: "chip", text: "Receive Payment (-)" });
      const modeField = el("div", { className: "field" });
      const modeSelect = el("select", { className: "select" }, [
        el("option", { value: "CASH", text: "Cash" }),
        el("option", { value: "UPI", text: "UPI" }),
        el("option", { value: "CARD", text: "Card" }),
        el("option", { value: "BANK", text: "Bank Transfer" }),
        el("option", { value: "OTHER", text: "Other" }),
      ]);
      modeSelect.value = selectedMode;
      modeSelect.addEventListener("change", () => {
        selectedMode = modeSelect.value;
      });
      modeField.appendChild(el("label", { text: "Payment Mode" }));
      modeField.appendChild(modeSelect);

      function syncIntentUI() {
        creditChip.classList.toggle("active", selectedIntent === "CREDIT");
        payChip.classList.toggle("active", selectedIntent === "PAYMENT");
        modeField.classList.toggle("hidden", selectedIntent !== "PAYMENT");
      }
      creditChip.onclick = () => { selectedIntent = "CREDIT"; syncIntentUI(); updatePreviewLine(); };
      payChip.onclick = () => { selectedIntent = "PAYMENT"; syncIntentUI(); updatePreviewLine(); };
      syncIntentUI();

      card.appendChild(el("div", { className: "chip-row" }, [creditChip, payChip]));

      // Customer candidate selector
      const custSelect = el("select", { className: "select" });
      if (parsed.customer_candidates && parsed.customer_candidates.length > 0) {
        for (const c of parsed.customer_candidates) {
          custSelect.appendChild(
            el("option", {
              value: c.id,
              text: `${c.name} (Bal: ${formatINR(c.current_balance)})`,
            })
          );
        }
        custSelect.value = selectedCustomerId || parsed.customer_candidates[0].id;
        selectedCustomerId = custSelect.value;
      } else {
        custSelect.appendChild(el("option", { value: "", text: "No matching customer found" }));
      }
      custSelect.addEventListener("change", () => {
        selectedCustomerId = custSelect.value;
        updatePreviewLine();
      });

      card.appendChild(el("div", { className: "field" }, [el("label", { text: "Customer" }), custSelect]));

      // Offer 1-tap new customer creation if spoken name wasn't matched
      if (!selectedCustomerId && parsed.spoken_name) {
        const quickCreateBtn = el("button", {
          type: "button",
          className: "btn btn-outline btn-sm btn-block",
          style: "margin-bottom:0.75rem;",
          text: `+ Create new customer "${parsed.spoken_name}"`,
          onClick: async () => {
            quickCreateBtn.disabled = true;
            try {
              const created = await apiRequest("/customers", {
                method: "POST",
                body: { name: parsed.spoken_name },
              });
              clearNode(custSelect);
              custSelect.appendChild(el("option", { value: created.id, text: `${created.name} (Bal: ₹0.00)` }));
              custSelect.value = created.id;
              selectedCustomerId = created.id;
              quickCreateBtn.remove();
              updatePreviewLine();
              showToast(`Created customer ${created.name}`, "success");
            } catch (err) {
              quickCreateBtn.disabled = false;
              showToast(friendlyError(err), "error");
            }
          },
        });
        card.appendChild(quickCreateBtn);
      }

      const amtInput = el("input", {
        type: "text",
        inputmode: "decimal",
        className: "amount-input",
        value: parsed.amount ? String(Number(parsed.amount)) : "",
        placeholder: "0",
      });
      card.appendChild(
        el("div", { className: "field" }, [
          el("label", { text: "Amount (₹)" }),
          el("div", { className: "amount-input-wrap" }, [el("span", { className: "rupee-prefix", text: "₹" }), amtInput]),
        ])
      );

      card.appendChild(modeField);

      const descInput = el("input", {
        type: "text",
        className: "input",
        value: parsed.description || "",
        placeholder: "Optional item / note",
      });
      card.appendChild(el("div", { className: "field" }, [el("label", { text: "Note / Items" }), descInput]));

      const previewBadge = el("div", { className: "badge badge-neutral", style: "margin-bottom:0.75rem;" });
      card.appendChild(previewBadge);

      function updatePreviewLine() {
        const cust = (parsed.customer_candidates || []).find((x) => x.id === selectedCustomerId);
        const amt = Number(amtInput.value || 0);
        const verb = selectedIntent === "CREDIT" ? "Add credit" : "Receive payment";
        const who = cust ? cust.name : (parsed.spoken_name || "customer");
        previewBadge.textContent = `${verb} ${formatINR(amt)} for ${who}`;
      }
      amtInput.addEventListener("input", updatePreviewLine);
      updatePreviewLine();

      const confirmBtn = el("button", {
        type: "button",
        className: "btn btn-primary btn-block",
        text: "Confirm & Save Entry",
        onClick: async () => {
          if (!navigator.onLine) {
            showToast("No internet — cannot save entry.", "error");
            return;
          }
          if (!selectedCustomerId) {
            showToast("Please select or create a customer first.", "error");
            return;
          }
          const amt = amtInput.value.trim();
          if (!amt || Number(amt) <= 0) {
            showToast("Enter a valid positive amount.", "error");
            return;
          }
          confirmBtn.disabled = true;
          try {
            const endpoint =
              selectedIntent === "CREDIT"
                ? `/customers/${selectedCustomerId}/credits`
                : `/customers/${selectedCustomerId}/payments`;
            const body =
              selectedIntent === "CREDIT"
                ? { amount: amt, description: descInput.value.trim() }
                : { amount: amt, payment_mode: selectedMode, note: descInput.value.trim() };

            const res = await apiRequest(endpoint, {
              method: "POST",
              headers: { "Idempotency-Key": idemKey },
              body,
            });
            showToast(`Saved! New balance: ${formatINR(res.balance_after)}`, "success");
            close();
            if (onSavedCallback) onSavedCallback(selectedCustomerId, res);
          } catch (err) {
            confirmBtn.disabled = false;
            showToast(friendlyError(err), "error");
          }
        },
      });
      card.appendChild(confirmBtn);
      resultBox.appendChild(card);

      if (parsed.matched_customer && parsed.amount) {
        const spokenWord = selectedIntent === "CREDIT" ? "credit" : "payment";
        speakConfirmation(`${spokenWord} ${parsed.amount} rupees for ${parsed.matched_customer.name}. Tap confirm to save.`);
      }
    }

    micBtn.onclick = () => {
      if (!SpeechRec) {
        showToast("Speech recognition not supported here — type your command below.", "error");
        transcriptInput.focus();
        return;
      }
      if (isListening && recognition) {
        recognition.stop();
        return;
      }
      recognition = new SpeechRec();
      recognition.lang = langSelect.value || "en-IN";
      recognition.interimResults = true;
      recognition.maxAlternatives = 1;

      recognition.onstart = () => {
        isListening = true;
        micBtn.classList.add("listening");
        statusLabel.textContent = "Listening... speak now";
      };
      recognition.onresult = (event) => {
        let finalText = "";
        for (let i = 0; i < event.results.length; i++) {
          finalText += event.results[i][0].transcript;
        }
        transcriptInput.value = finalText.trim();
        if (event.results[event.results.length - 1].isFinal) {
          runParse();
        }
      };
      recognition.onerror = (ev) => {
        isListening = false;
        micBtn.classList.remove("listening");
        statusLabel.textContent = `Mic error (${ev.error}). You can type below instead.`;
      };
      recognition.onend = () => {
        isListening = false;
        micBtn.classList.remove("listening");
        statusLabel.textContent = "Tap microphone to speak again";
      };
      recognition.start();
    };
  });
}
