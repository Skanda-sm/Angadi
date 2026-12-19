import { apiRequest } from "../api.js";
import { clearNode, createPasswordField, el, friendlyError, openSheet, showToast } from "../ui.js";

export async function renderStaffPage(root) {
  clearNode(root);
  root.appendChild(
    el("div", { style: "display:flex; justify-content:space-between; align-items:center; margin-bottom:0.75rem;" }, [
      el("h1", { className: "page-title", style: "margin:0;", text: "Staff Accounts" }),
      el("button", {
        type: "button",
        className: "btn btn-primary btn-sm",
        text: "+ Add Staff",
        onClick: () => openAddStaffSheet(() => loadStaff()),
      }),
    ])
  );

  const listWrap = el("div");
  root.appendChild(listWrap);

  async function loadStaff() {
    clearNode(listWrap);
    listWrap.appendChild(el("div", { className: "card muted", text: "Loading staff..." }));
    try {
      const res = await apiRequest("/staff");
      clearNode(listWrap);
      if (!res.results || res.results.length === 0) {
        listWrap.appendChild(el("div", { className: "card muted", text: "No staff added to this shop yet." }));
        return;
      }
      for (const s of res.results) {
        listWrap.appendChild(
          el("div", { className: "card" }, [
            el("div", { style: "display:flex; justify-content:space-between; align-items:center;" }, [
              el("div", {}, [
                el("div", { className: "customer-name", text: s.full_name }),
                el("div", { className: "muted", text: s.phone }),
              ]),
              el("span", {
                className: `badge ${s.is_active ? "badge-success" : "badge-danger"}`,
                text: s.is_active ? "Active" : "Disabled",
              }),
            ]),
            el("div", { className: "btn-row", style: "margin-top:0.65rem;" }, [
              el("button", {
                type: "button",
                className: "btn btn-outline btn-sm",
                text: s.is_active ? "Disable" : "Activate",
                onClick: async () => {
                  await apiRequest(`/staff/${s.id}/${s.is_active ? "deactivate" : "activate"}`, { method: "POST" });
                  loadStaff();
                },
              }),
              el("button", {
                type: "button",
                className: "btn btn-outline btn-sm",
                text: "Reset Password",
                onClick: () => openResetStaffPassSheet(s),
              }),
            ]),
          ])
        );
      }
    } catch (err) {
      clearNode(listWrap);
      listWrap.appendChild(el("div", { className: "badge badge-danger", text: friendlyError(err) }));
    }
  }

  loadStaff();
}

function openAddStaffSheet(onAdded) {
  openSheet((sheet, close) => {
    sheet.appendChild(el("h2", { className: "page-title", text: "Create Staff Account" }));
    const nameIn = el("input", { type: "text", className: "input", placeholder: "Full name", required: true });
    const phoneIn = el("input", { type: "tel", className: "input", placeholder: "9876543210", required: true });
    const { wrap: passWrap, input: passIn } = createPasswordField({ placeholder: "Min 8 chars", required: true });
    const btn = el("button", { type: "submit", className: "btn btn-primary btn-block", text: "Create Staff" });
    sheet.appendChild(
      el("form", {
        onSubmit: async (e) => {
          e.preventDefault();
          btn.disabled = true;
          try {
            await apiRequest("/staff", {
              method: "POST",
              body: { full_name: nameIn.value.trim(), phone: phoneIn.value.trim(), password: passIn.value },
            });
            showToast("Staff created!", "success");
            close();
            if (onAdded) onAdded();
          } catch (err) {
            btn.disabled = false;
            showToast(friendlyError(err), "error");
          }
        },
      }, [
        el("div", { className: "field" }, [el("label", { text: "Full Name" }), nameIn]),
        el("div", { className: "field" }, [el("label", { text: "Phone" }), phoneIn]),
        el("div", { className: "field" }, [el("label", { text: "Temporary Password" }), passWrap]),
        btn,
      ])
    );
  });
}

function openResetStaffPassSheet(staff) {
  openSheet((sheet, close) => {
    sheet.appendChild(el("h2", { className: "page-title", text: `Reset Password — ${staff.full_name}` }));
    sheet.appendChild(
      el("p", {
        className: "muted",
        text: "Staff will be forced to change this temporary password upon their next login.",
      })
    );
    const { wrap: passWrap, input: passIn } = createPasswordField({ placeholder: "New temporary password", required: true });
    const btn = el("button", { type: "button", className: "btn btn-primary btn-block", text: "Set Temporary Password",
      onClick: async () => {
        btn.disabled = true;
        try {
          await apiRequest(`/staff/${staff.id}/reset-password`, {
            method: "POST",
            body: { new_password: passIn.value },
          });
          showToast("Temporary password set.", "success");
          close();
        } catch (err) {
          btn.disabled = false;
          showToast(friendlyError(err), "error");
        }
      },
    });
    sheet.appendChild(el("div", { className: "field" }, [el("label", { text: "Temporary Password" }), passWrap]));
    sheet.appendChild(btn);
  });
}
