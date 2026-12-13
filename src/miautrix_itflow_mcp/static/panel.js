"use strict";
(async () => {
  const error = document.querySelector("#error");
  const loginForm = document.querySelector("form");
  if (loginForm) {
    loginForm.addEventListener("submit", async (event) => {
      event.preventDefault();
      const data = new URLSearchParams(new FormData(event.currentTarget));
      const response = await fetch("/login", {
        method: "POST",
        body: data,
        headers: { "Content-Type": "application/x-www-form-urlencoded" },
      });
      if (response.ok) location.assign("/");
      else if (error) error.textContent = "Sign-in failed.";
    });
    return;
  }

  const session = await fetch("/api/session").then((response) => response.ok ? response.json() : null);
  if (!session) { location.assign("/login"); return; }
  const request = (url, method = "GET", body = undefined) => fetch(url, {
    method,
    headers: { "X-CSRF-Token": session.csrf_token, "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify({ ...body, csrf_token: session.csrf_token }),
  });
  const usersResponse = await request("/api/users");
  if (!usersResponse.ok) { location.assign("/login"); return; }
  const users = (await usersResponse.json()).users;
  document.querySelector("#users").innerHTML = `<p>Failed-attempt counters are in memory and reset when the process restarts.</p><table><thead><tr><th>User</th><th>Email</th><th>Last login</th><th>Last failed</th><th>Attempts / lock</th><th>Created</th><th>Password reset</th><th>Sessions</th><th>Actions</th></tr></thead><tbody>${users.map((user) => `<tr><td>${escapeHtml(user.username)}</td><td>${escapeHtml(user.email)}</td><td>${escapeHtml(user.last_login_at || "—")} ${escapeHtml(user.last_login_source || "")}</td><td>${escapeHtml(user.last_failed_at || "—")} ${escapeHtml(user.last_failed_source || "")}</td><td>${user.failed_attempts}${user.blocked ? `; locked until ${escapeHtml(user.blocked_until)}` : ""}</td><td>${escapeHtml(user.created_at || "—")} by ${escapeHtml(user.created_by || "—")}</td><td>${escapeHtml(user.last_password_reset_at || "—")} by ${escapeHtml(user.last_password_reset_by || "—")}</td><td>${user.active_sessions}</td><td><button data-action="email" data-user="${escapeAttr(user.username)}">Change email</button> <button data-action="password" data-user="${escapeAttr(user.username)}">Reset password</button> <button data-action="delete" data-user="${escapeAttr(user.username)}">Delete</button></td></tr>`).join("")}</tbody></table>`;

  document.querySelectorAll("#users button").forEach((button) => button.addEventListener("click", async () => {
    const username = button.dataset.user;
    const action = button.dataset.action;
    let response;
    if (action === "email") {
      const email = prompt("New contact email:");
      if (email === null) return;
      response = await request(`/api/users/${encodeURIComponent(username)}/email`, "PATCH", { email });
    } else if (action === "password") {
      const password = await requestPassword();
      if (password === null) return;
      response = await request(`/api/users/${encodeURIComponent(username)}/password`, "POST", { password });
    } else {
      if (!confirm(`Delete administrator ${username}?`)) return;
      response = await request(`/api/users/${encodeURIComponent(username)}`, "DELETE", {});
    }
    if (response.ok) location.reload();
    else alert((await response.json()).error || "Request failed.");
  }));

  const audit = await request("/api/audit?limit=50").then((response) => response.json());
  document.querySelector("#audit").textContent = JSON.stringify(audit, null, 2);
  document.querySelector("#logout").addEventListener("click", async () => {
    await request("/logout", "POST", { csrf_token: session.csrf_token });
    location.assign("/login");
  });

  function escapeHtml(value) {
    const span = document.createElement("span");
    span.textContent = value;
    return span.innerHTML;
  }
  function escapeAttr(value) {
    return escapeHtml(value).replaceAll('"', "&quot;").replaceAll("'", "&#39;");
  }
  function requestPassword() {
    return new Promise((resolve) => {
      const dialog = document.createElement("dialog");
      const form = document.createElement("form");
      form.method = "dialog";
      const label = document.createElement("label");
      label.textContent = "New password (minimum 16 characters)";
      const input = document.createElement("input");
      input.type = "password";
      input.autocomplete = "new-password";
      input.minLength = 16;
      input.required = true;
      label.append(input);
      const submit = document.createElement("button");
      submit.textContent = "Reset password";
      const cancel = document.createElement("button");
      cancel.type = "button";
      cancel.textContent = "Cancel";
      form.append(label, submit, cancel);
      dialog.append(form);
      document.body.append(dialog);
      cancel.addEventListener("click", () => dialog.close());
      form.addEventListener("submit", () => resolve(input.value));
      dialog.addEventListener("close", () => { if (!input.value) resolve(null); dialog.remove(); });
      dialog.showModal();
      input.focus();
    });
  }
})();
