"use strict";
(async () => {
  const status = document.querySelector("#status");
  const loginForm = document.querySelector('form[action="/login"]');
  if (loginForm) {
    // ERR-064: the sign-in page has #error, not #status. Writing the failure to
    // #status threw on null and left the page looking as if nothing happened.
    const loginError = document.querySelector("#error");
    loginForm.addEventListener("submit", async (event) => {
      event.preventDefault();
      const data = new URLSearchParams(new FormData(event.currentTarget));
      const response = await fetch("/login", {
        method: "POST",
        body: data,
        headers: { "Content-Type": "application/x-www-form-urlencoded" },
      });
      if (response.ok) location.assign("/");
      else if (loginError) loginError.textContent = "Sign-in failed.";
    });
    return;
  }

  let tokenVersion = 0;
  const sessionResponse = await fetch("/api/session");
  const session = sessionResponse.ok ? await sessionResponse.json() : null;
  if (!session) { clearOneTimeToken(); location.assign("/login"); return; }
  const request = async (url, method = "GET", body = undefined) => {
    const response = await fetch(url, {
      method,
      headers: { "X-CSRF-Token": session.csrf_token, "Content-Type": "application/json" },
      body: body === undefined ? undefined : JSON.stringify({ ...body, csrf_token: session.csrf_token }),
    });
    if (response.status === 401) clearOneTimeToken();
    return response;
  };

  const usersResponse = await request("/api/users");
  if (!usersResponse.ok) { location.assign("/login"); return; }
  renderUsers((await usersResponse.json()).users);
  const identitiesResponse = await request("/api/identities");
  if (!identitiesResponse.ok) { location.assign("/login"); return; }
  renderIdentities((await identitiesResponse.json()).identities);
  let currentSettings = null;
  await loadSettings();
  await loadPublicReplySettings();

  let auditOffset = 0;
  const auditLimit = 50;
  let auditSearch = "";
  await loadAudit();
  await loadCoordination();
  await loadCredentialMetadataRequests();
  await loadMetrics();
  await loadDiagnostics();

  // Which identity the form is editing, or null when it is enrolling a new one. The
  // same form does both on purpose: two forms with the same fields drift apart, and the
  // operator would have to retype a scope to change one number in it.
  let editingIdentity = null;

  document.querySelector("#create-identity").addEventListener("submit", async (event) => {
    event.preventDefault();
    const form = event.currentTarget;
    if (editingIdentity) { await submitIdentityEdit(form); return; }
    clearOneTimeToken();
    const issuanceVersion = tokenVersion;
    let values;
    try {
      values = {
        name: form.elements.name.value.trim(),
        role: form.elements.role.value,
        client_ids: parseIds(form.elements.client_ids.value),
        project_ids: parseOptionalIds(form.elements.project_ids.value),
        ticket_ids: parseOptionalIds(form.elements.ticket_ids.value),
        ...readExpiry(form),
        ...readToolList(form, "allowed_tools"),
        ...readToolList(form, "denied_tools"),
      };
    } catch (error) {
      showStatus(error && error.expiry ? error.message : "Enter comma-separated numeric IDs.");
      return;
    }
    const response = await request("/api/identities", "POST", values);
    if (issuanceVersion !== tokenVersion) return;
    if (!response.ok) { clearOneTimeToken(); showStatus(await responseError(response)); return; }
    const minted = await response.json();
    if (issuanceVersion !== tokenVersion) return;
    renderOneTimeToken(minted.token);
    form.reset();
    form.elements.client_ids.value = "0";
    form.elements.expires_in_days.value = "90";
    const refreshed = await request("/api/identities");
    if (refreshed.ok) renderIdentities((await refreshed.json()).identities);
    await refreshPublicReplyIdentityPermissions();
    showStatus("Identity created.");
  });

  const cancelEdit = document.querySelector("#cancel-edit");
  if (cancelEdit) {
    cancelEdit.addEventListener("click", () => {
      stopEditingIdentity();
      showStatus("Edit cancelled; nothing was changed.");
    });
  }

  document.querySelector("#settings-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const form = event.currentTarget;
    const apiKey = form.elements.itflow_api_key.value;
    const baseUrl = form.elements.itflow_base_url.value.trim();
    if (currentSettings && baseUrl !== currentSettings.itflow_base_url && !apiKey) {
      showSettingsStatus("Re-enter the API key before changing the ITFlow address.");
      return;
    }
    let proposal;
    try {
      proposal = {
        read_only: form.elements.read_only.checked,
        allowed_client_ids: parseIds(form.elements.allowed_client_ids.value),
        allowed_project_ids: parseOptionalIds(form.elements.allowed_project_ids.value),
        allowed_sources: form.elements.allowed_sources.value.split(",").map((item) => item.trim()).filter(Boolean),
        itflow_base_url: baseUrl,
        itflow_host_header: form.elements.itflow_host_header.value.trim(),
      };
    } catch {
      showSettingsStatus("Enter comma-separated numeric IDs.");
      return;
    }
    if (apiKey) proposal.itflow_api_key = apiKey;
    const response = await request("/api/settings", "PATCH", proposal);
    form.elements.itflow_api_key.value = "";
    if (!response.ok) {
      const message = await responseError(response);
      showSettingsStatus(message === "hay cambios guardados sin cargar"
        ? "hay cambios guardados sin cargar"
        : message);
      return;
    }
    showSettingsStatus("Settings saved and loaded.");
    await loadSettings();
  });

  document.querySelector("#public-replies-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const rawCompanyName = document.querySelector("#public-replies-company-name").value;
    if (/[\u0000-\u001F\u007F-\u009F]/.test(rawCompanyName)) {
      showPublicRepliesStatus("Company name must not contain control characters.");
      return;
    }
    const companyName = rawCompanyName.trim();
    const cooldown = Number(document.querySelector("#public-replies-ticket-cooldown").value);
    const dailyLimit = Number(document.querySelector("#public-replies-daily-limit").value);
    let clientIds;
    try {
      clientIds = parsePositiveIds(document.querySelector("#public-replies-client-ids").value);
    } catch {
      showPublicRepliesStatus("Enter positive comma-separated client IDs, or leave blank for all scoped clients.");
      return;
    }
    if (!Number.isSafeInteger(cooldown) || cooldown <= 0 || !Number.isSafeInteger(dailyLimit) || dailyLimit <= 0) {
      showPublicRepliesStatus("Rate limits must be positive whole numbers.");
      return;
    }
    const identityPermissions = {};
    for (const label of document.querySelector("#public-replies-identities").children) {
      const checkbox = label.children[0];
      if (label.dataset.identity && checkbox) identityPermissions[label.dataset.identity] = checkbox.checked;
    }
    const response = await request("/api/public-replies", "PATCH", {
      enabled: document.querySelector("#public-replies-enabled").checked,
      company_name: companyName,
      client_ids: clientIds,
      ticket_cooldown_minutes: cooldown,
      client_daily_limit: dailyLimit,
      identity_permissions: identityPermissions,
    });
    if (!response.ok) {
      showPublicRepliesStatus(await responseError(response));
      return;
    }
    showPublicRepliesStatus("Public reply gate settings saved.");
    await loadPublicReplySettings();
  });

  document.querySelector("#audit-search").addEventListener("submit", async (event) => {
    event.preventDefault();
    auditSearch = document.querySelector("#audit-query").value.trim();
    auditOffset = 0;
    await loadAudit();
  });
  document.querySelector("#clear-audit-search").addEventListener("click", async () => {
    document.querySelector("#audit-query").value = "";
    auditSearch = "";
    auditOffset = 0;
    await loadAudit();
  });
  document.querySelector("#audit-previous").addEventListener("click", async () => {
    auditOffset = Math.max(0, auditOffset - auditLimit);
    await loadAudit();
  });
  document.querySelector("#audit-next").addEventListener("click", async () => {
    auditOffset += auditLimit;
    await loadAudit();
  });
  document.querySelector("#refresh-coordination").addEventListener("click", loadCoordination);
  document.querySelector("#refresh-metrics").addEventListener("click", loadMetrics);
  document.querySelector("#metrics-window").addEventListener("change", loadMetrics);
  document.querySelector("#refresh-diagnostics").addEventListener("click", loadDiagnostics);
  document.querySelector("#logout").addEventListener("click", async () => {
    clearOneTimeToken();
    await request("/logout", "POST", {});
    location.assign("/login");
  });

  async function loadSettings() {
    const response = await request("/api/settings");
    if (!response.ok) { showSettingsStatus(await responseError(response)); return; }
    const result = (await response.json()).settings;
    currentSettings = result;
    const form = document.querySelector("#settings-form");
    form.elements.read_only.checked = result.read_only;
    form.elements.allowed_client_ids.value = result.allowed_client_ids.join(", ");
    form.elements.allowed_project_ids.value = result.allowed_project_ids?.join(", ") || "";
    form.elements.allowed_sources.value = result.allowed_sources.join(", ");
    form.elements.itflow_base_url.value = result.itflow_base_url;
    form.elements.itflow_host_header.value = result.itflow_host_header;
    form.elements.itflow_api_key.value = "";
    const ceilings = result.ceilings || {};
    form.elements.read_only.disabled = Boolean(ceilings.read_only);
    document.querySelector("#ceilings").textContent = [
      ceilings.read_only ? "Read-only is locked on by the process environment." : "The process environment does not force read-only mode.",
      `Client ID ceiling: ${displayCeiling(ceilings.allowed_client_ids)}.`,
      `Project ID ceiling: ${displayCeiling(ceilings.allowed_project_ids)}.`,
      `Network ceiling: ${displayCeiling(ceilings.allowed_sources)}. Networks cannot be empty or wider than IPv4 /16 or IPv6 /48.`,
    ].join(" ");
  }

  async function loadPublicReplySettings() {
    const response = await request("/api/public-replies");
    if (!response.ok) {
      showPublicRepliesStatus(await responseError(response));
      return;
    }
    const result = (await response.json()).public_replies;
    document.querySelector("#public-replies-enabled").checked = result.public_reply_enabled;
    document.querySelector("#public-replies-company-name").value = result.public_reply_company_name;
    document.querySelector("#public-replies-client-ids").value = result.public_reply_client_ids.join(", ");
    document.querySelector("#public-replies-ticket-cooldown").value = String(result.public_reply_ticket_cooldown_minutes);
    document.querySelector("#public-replies-daily-limit").value = String(result.public_reply_client_daily_limit);
    renderPublicReplyIdentityPermissions(result.identity_permissions, false);
    const metrics = document.querySelector("#public-replies-metrics");
    metrics.replaceChildren();
    for (const item of result.rate_decisions_30d) {
      const row = document.createElement("p");
      row.textContent = `${item.decision}: ${item.count}${item.reason ? ` (${item.reason})` : ""}`;
      metrics.append(row);
    }
    if (!result.rate_decisions_30d.length) {
      const empty = document.createElement("p");
      empty.textContent = "No gate decisions recorded.";
      metrics.append(empty);
    }
  }

  function renderPublicReplyIdentityPermissions(items, preserveCurrent) {
    const identities = document.querySelector("#public-replies-identities");
    const selected = new Map();
    if (preserveCurrent) {
      for (const label of identities.children) {
        const checkbox = label.children[0];
        if (label.dataset.identity && checkbox) selected.set(label.dataset.identity, checkbox.checked);
      }
    }
    identities.replaceChildren();
    for (const identity of items) {
      const label = document.createElement("label");
      const checkbox = document.createElement("input");
      checkbox.type = "checkbox";
      label.dataset.identity = identity.name;
      checkbox.checked = selected.has(identity.name) ? selected.get(identity.name) : identity.enabled;
      checkbox.disabled = !identity.identity_enabled;
      label.append(checkbox, document.createTextNode(` ${identity.name}${identity.identity_enabled ? "" : " (disabled)"}`));
      identities.append(label);
    }
  }

  async function refreshPublicReplyIdentityPermissions() {
    const response = await request("/api/public-replies");
    if (!response.ok) {
      showPublicRepliesStatus(await responseError(response));
      return;
    }
    const result = (await response.json()).public_replies;
    renderPublicReplyIdentityPermissions(result.identity_permissions, true);
  }

  async function loadAudit() {
    const response = await request(`/api/audit?limit=${auditLimit}&offset=${auditOffset}`, "POST", { search: auditSearch });
    if (!response.ok) { showStatus(await responseError(response)); return; }
    const result = await response.json();
    const page = result.page;
    renderGrid("#admin-audit", [
      ["id", "ID"], ["timestamp", "Time"], ["actor", "Who"], ["action", "Action"], ["source", "Source"],
    ], result.admin);
    renderGrid("#operations-audit", [
      ["id", "ID"], ["timestamp", "Time"], ["identity", "Identity"], ["tool", "Tool"],
      ["operation_id", "Operation"], ["client_id", "Client"], ["project_id", "Project"],
      ["ticket_id", "Ticket"], ["entity_id", "Entity"], ["outcome", "Outcome"],
      ["error_code", "Error"], ["correlation_id", "Correlation"], ["duration_ms", "Duration (ms)"],
    ], result.operations);
    const total = Math.max(page.admin_total, page.operations_total);
    const first = total === 0 ? 0 : page.offset + 1;
    document.querySelector("#audit-page").textContent = `Showing ${first}–${Math.min(page.offset + page.limit, total)} of ${page.admin_total} panel events and ${page.operations_total} MCP operations`;
    document.querySelector("#audit-previous").disabled = page.offset === 0;
    document.querySelector("#audit-next").disabled = page.offset + page.limit >= total;
  }

  function renderUsers(users) {
    const rows = users.map((user) => {
      const actions = document.createElement("td");
      for (const [action, label] of [["email", "Change email"], ["password", "Reset password"], ["delete", "Delete"]]) {
        const button = document.createElement("button");
        button.type = "button";
        button.textContent = label;
        button.addEventListener("click", () => userAction(user.username, action));
        actions.append(button, document.createTextNode(" "));
      }
      return [user.username, user.email, `${user.last_login_at || "—"} ${user.last_login_source || ""}`,
        `${user.last_failed_at || "—"} ${user.last_failed_source || ""}`,
        `${user.failed_attempts}${user.blocked ? `; locked until ${user.blocked_until}` : ""}`,
        `${user.created_at || "—"} by ${user.created_by || "—"}`,
        `${user.last_password_reset_at || "—"} by ${user.last_password_reset_by || "—"}`,
        user.active_sessions, actions];
    });
    const note = document.createElement("p");
    note.textContent = "Failed-attempt counters are in memory and reset when the process restarts.";
    const container = document.querySelector("#users");
    container.replaceChildren(note, makeGrid(["User", "Email", "Last login", "Last failed", "Attempts / lock", "Created", "Password reset", "Sessions", "Actions"], rows));
  }

  async function userAction(username, action) {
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
    else showStatus(await responseError(response));
  }

  // One place decides what the server is told about expiry, so the enrolment form and
  // the rotate button cannot disagree about what "never" means (I06).
  const NEVER_WARNING =
    "Security warning: a token that never expires stays valid until somebody revokes or " +
    "rotates it by hand. If it leaks, nothing takes it out of service on its own. " +
    "OK to issue a token with no expiry, Cancel to keep a term.";

  function readExpiry(form) {
    const never = form.elements.never_expires && form.elements.never_expires.checked;
    if (never) {
      if (!confirm(NEVER_WARNING)) {
        const error = new Error("Cancelled: the token still has an expiry.");
        error.expiry = true;
        throw error;
      }
      return { never_expires: true };
    }
    const raw = form.elements.expires_in_days.value.trim();
    // Blank is not "never": it is the default, exactly as the server reads an absent field.
    if (raw === "") return {};
    const days = Number(raw);
    if (!Number.isInteger(days) || days < 1 || days > 3650) {
      const error = new Error("The term must be a whole number of days, 1 to 3650.");
      error.expiry = true;
      throw error;
    }
    return { expires_in_days: days };
  }

  // Blank means "not stated", which is not the same as an empty list: an empty allowlist
  // would mean this identity may call nothing at all (I07).
  function readToolList(form, field) {
    const element = form.elements[field];
    if (!element) return {};
    const raw = element.value.trim();
    if (raw === "") return {};
    return { [field]: raw.split(",").map((item) => item.trim()).filter((item) => item !== "") };
  }

  function displayTools(identity) {
    const parts = [];
    if (identity.allowed_tools) parts.push(`only ${identity.allowed_tools.join(", ")}`);
    if (identity.denied_tools) parts.push(`never ${identity.denied_tools.join(", ")}`);
    return parts.length ? parts.join("; ") : "role default";
  }

  // W09: the set the policy would really allow, computed by the server with the same
  // resolver the live request uses. The count is what an operator scans; the full list
  // is on the tooltip, because a narrowed agent is read one row at a time.
  function displayEffectiveTools(identity) {
    const cell = document.createElement("td");
    const tools = identity.effective_tools;
    if (!tools) {
      cell.textContent = "unknown";
      cell.title = "The stored row names a role or a tool this server does not know.";
      return cell;
    }
    cell.textContent = `${tools.length} tools`;
    cell.title = tools.join(", ");
    return cell;
  }

  // Counted from the operations audit itself (I10), so there is no second number that
  // can disagree with it. "Never" means the agent has not called anything at all.
  function displayActivity(identity) {
    if (!identity.last_seen) return "Never";
    const when = new Date(identity.last_seen);
    const stamp = Number.isNaN(when.getTime()) ? identity.last_seen : when.toISOString().slice(0, 16).replace("T", " ");
    const denied = identity.denied ? `, ${identity.denied} denied` : "";
    return `${stamp} (${identity.operations} ops${denied})`;
  }

  function displayExpiry(identity) {
    if (!identity.expires_at) return "Never";
    const when = new Date(identity.expires_at);
    if (Number.isNaN(when.getTime())) return identity.expires_at;
    const days = Math.ceil((when.getTime() - Date.now()) / 86400000);
    return days <= 0 ? `Expired ${when.toISOString().slice(0, 10)}`
      : `${when.toISOString().slice(0, 10)} (${days}d)`;
  }

  function renderIdentities(identities) {
    const rows = identities.map((identity) => {
      const actions = document.createElement("td");
      const rotate = document.createElement("button");
      rotate.type = "button";
      rotate.textContent = "Set or rotate ITFlow key";
      rotate.addEventListener("click", () => rotateIdentityKey(identity.name));
      const useProcessKey = document.createElement("button");
      useProcessKey.type = "button";
      useProcessKey.textContent = "Use process key";
      useProcessKey.addEventListener("click", () => resetIdentityKey(identity.name));
      // Two different secrets live on this row, so neither button may say just
      // "rotate": the one above replaces the ITFlow API key, this one replaces the
      // agent's own bearer token.
      const rotateToken = document.createElement("button");
      rotateToken.type = "button";
      rotateToken.textContent = "Rotate MCP token";
      rotateToken.addEventListener("click", () => rotateIdentityToken(identity.name));
      const edit = document.createElement("button");
      edit.type = "button";
      edit.textContent = "Edit scopes";
      edit.addEventListener("click", () => startEditingIdentity(identity));
      const test = document.createElement("button");
      test.type = "button";
      test.textContent = "Test connection";
      test.addEventListener("click", () => testIdentityConnection(identity.name));
      const capabilities = document.createElement("button");
      capabilities.type = "button";
      capabilities.textContent = "API capabilities";
      capabilities.addEventListener("click", () => showCapabilities(identity.name));
      const revoke = document.createElement("button");
      revoke.type = "button";
      revoke.textContent = "Revoke";
      revoke.disabled = !identity.enabled;
      revoke.addEventListener("click", () => revokeIdentity(identity.name));
      const reinstate = document.createElement("button");
      reinstate.type = "button";
      reinstate.textContent = "Reinstate";
      reinstate.disabled = Boolean(identity.enabled);
      reinstate.addEventListener("click", () => reinstateIdentity(identity.name));
      actions.append(edit, rotate, useProcessKey, rotateToken, test, capabilities, revoke, reinstate);
      const agent = document.createElement("code");
      agent.textContent = identity.agent_id ? identity.agent_id.slice(0, 8) : "—";
      agent.title = identity.agent_id || "enrolled before the stable agent id existed";
      return [identity.name, agent, identity.role, JSON.stringify(identity.client_ids),
        displayCeiling(identity.project_ids), displayCeiling(identity.ticket_ids),
        identity.enabled ? "Enabled" : "Revoked", displayExpiry(identity),
        displayTools(identity), displayEffectiveTools(identity), displayActivity(identity),
        actions];
    });
    document.querySelector("#identities").replaceChildren(makeGrid(
      ["Name", "Agent ID", "Role", "Client IDs", "Project IDs", "Ticket IDs", "Status",
        "Token expires", "Tools", "Effective tools", "Last activity", "Actions"],
      rows,
    ));
  }

  async function revokeIdentity(name) {
    if (!confirm(`Revoke MCP identity ${name}?`)) return;
    const response = await request(`/api/identities/${encodeURIComponent(name)}/revoke`, "POST", {});
    if (!response.ok) { showStatus(await responseError(response)); return; }
    const refreshed = await request("/api/identities");
    if (refreshed.ok) renderIdentities((await refreshed.json()).identities);
    await refreshPublicReplyIdentityPermissions();
    showStatus("Identity revoked; the running process has reloaded.");
  }

  async function rotateIdentityToken(name) {
    clearOneTimeToken();
    // The term comes from the enrolment form, which is the only place it can be typed.
    // It is read first and then named in the confirmation, so the operator sees which
    // term they are about to apply instead of discovering it afterwards in the table.
    let body;
    try {
      body = readExpiry(document.querySelector("#create-identity"));
    } catch (error) {
      showStatus(error.message);
      return;
    }
    const term = body.never_expires ? "never expires"
      : `expires in ${body.expires_in_days || 90} days`;
    if (!confirm(`Issue a new MCP token for ${name} that ${term}? The current token stops working.`)) {
      clearOneTimeToken();
      return;
    }
    const issuanceVersion = tokenVersion;
    const response = await request(`/api/identities/${encodeURIComponent(name)}/token`, "POST", body);
    if (issuanceVersion !== tokenVersion) return;
    if (!response.ok) { clearOneTimeToken(); showStatus(await responseError(response)); return; }
    const rotated = await response.json();
    if (issuanceVersion !== tokenVersion) return;
    renderOneTimeToken(rotated.token);
    showStatus(`New token issued for ${name}; the previous one no longer authenticates.`);
  }

  async function submitIdentityEdit(form) {
    // Scopes and tool lists only. The token, its expiry and the agent id are not part of
    // an edit: changing a scope must not hand the agent a new credential, and it must
    // not break the thread of its history either.
    let values;
    try {
      values = {
        role: form.elements.role.value,
        client_ids: parseIds(form.elements.client_ids.value),
        project_ids: parseOptionalIds(form.elements.project_ids.value),
        ticket_ids: parseOptionalIds(form.elements.ticket_ids.value),
        ...readToolList(form, "allowed_tools"),
        ...readToolList(form, "denied_tools"),
      };
    } catch {
      showStatus("Enter comma-separated numeric IDs.");
      return;
    }
    const name = editingIdentity;
    const response = await request(`/api/identities/${encodeURIComponent(name)}`, "PATCH", values);
    if (!response.ok) { showStatus(await responseError(response)); return; }
    stopEditingIdentity();
    const refreshed = await request("/api/identities");
    if (refreshed.ok) renderIdentities((await refreshed.json()).identities);
    await refreshPublicReplyIdentityPermissions();
    showStatus(`${name} updated; its token and agent ID are unchanged.`);
  }

  function startEditingIdentity(identity) {
    const form = document.querySelector("#create-identity");
    editingIdentity = identity.name;
    form.elements.name.value = identity.name;
    form.elements.name.readOnly = true;
    form.elements.role.value = identity.role;
    form.elements.client_ids.value = identity.client_ids.join(", ");
    form.elements.project_ids.value = identity.project_ids ? identity.project_ids.join(", ") : "";
    form.elements.ticket_ids.value = identity.ticket_ids ? identity.ticket_ids.join(", ") : "";
    form.elements.allowed_tools.value = identity.allowed_tools ? identity.allowed_tools.join(", ") : "";
    form.elements.denied_tools.value = identity.denied_tools ? identity.denied_tools.join(", ") : "";
    // The expiry fields are hidden rather than ignored, so nobody sets a term here and
    // then wonders why the token still expires on the old date.
    setEditingMode(true);
    showStatus(`Editing ${identity.name}. Saving changes leaves its token alone.`);
  }

  function stopEditingIdentity() {
    const form = document.querySelector("#create-identity");
    editingIdentity = null;
    form.reset();
    form.elements.name.readOnly = false;
    form.elements.client_ids.value = "0";
    form.elements.expires_in_days.value = "90";
    setEditingMode(false);
  }

  function setEditingMode(editing) {
    const form = document.querySelector("#create-identity");
    const submit = form.querySelector("button[type=submit]");
    submit.textContent = editing ? "Save changes" : "Create identity";
    const cancel = document.querySelector("#cancel-edit");
    if (cancel) cancel.hidden = !editing;
    for (const field of ["expires_in_days", "never_expires"]) {
      const element = form.elements[field];
      if (element && element.parentElement) element.parentElement.hidden = editing;
    }
  }

  async function testIdentityConnection(name) {
    // The answer is one word from a fixed vocabulary; the panel never shows a key, its
    // length, or anything ITFlow said back (D-41).
    const response = await request(`/api/identities/${encodeURIComponent(name)}/test`, "POST", {});
    if (!response.ok) { showStatus(await responseError(response)); return; }
    const result = await response.json();
    const detail = result.status ? ` (HTTP ${result.status})` : "";
    showStatus(`${name}: ${result.verdict}${detail}, ${result.duration_ms} ms.`);
  }

  // W10: endpoint names and one word of state each, plus the gaps that are the API's
  // own. It is rendered into the page rather than an alert, because the gap table is
  // several lines of text an operator will want to read, not dismiss.
  async function showCapabilities(name) {
    const response = await request("/api/capabilities", "POST", { identity: name });
    if (!response.ok) { showStatus(await responseError(response)); return; }
    const result = await response.json();
    const target = document.querySelector("#capabilities");
    if (!target) { showStatus(`${name}: capability probe answered.`); return; }
    const heading = document.createElement("h3");
    heading.textContent = `ITFlow capabilities as ${result.identity} (${result.duration_ms} ms)`;
    const endpoints = makeGrid(
      ["Read endpoint", "State"],
      Object.keys(result.read_endpoints).sort().map((path) => [path, result.read_endpoints[path]]),
    );
    const gaps = makeGrid(
      ["Capability", "State", "Why"],
      result.known_gaps.map((gap) => [gap.capability, gap.state, gap.detail]),
    );
    target.replaceChildren(heading, endpoints, gaps);
    showStatus(`${name}: capability probe answered in ${result.duration_ms} ms.`);
  }

  // 1.11: who holds what, and what has not finished. Both tables come from this
  // server's own store, so the panel answers them without touching ITFlow.
  const credentialMetadataRefresh = document.querySelector("#refresh-credential-metadata");
  if (credentialMetadataRefresh) credentialMetadataRefresh.addEventListener("click", loadCredentialMetadataRequests);

  async function loadCredentialMetadataRequests() {
    const response = await request("/api/credential-metadata-requests");
    const container = document.querySelector("#credential-metadata-requests");
    const status = document.querySelector("#credential-metadata-status");
    if (!container || !status) return;
    container.replaceChildren();
    if (!response.ok) { status.textContent = "Requests could not be loaded."; return; }
    const { requests: rows } = await response.json();
    const table = document.createElement("table");
    const head = document.createElement("tr");
    for (const label of ["Identity", "Credential ID", "Status", "Requested", "Decision"]) {
      const cell = document.createElement("th"); cell.textContent = label; head.append(cell);
    }
    table.append(head);
    for (const row of rows) {
      const tr = document.createElement("tr");
      for (const value of [row.identity, row.credential_id, row.status, row.created_at]) {
        const cell = document.createElement("td"); cell.textContent = String(value); tr.append(cell);
      }
      const decision = document.createElement("td");
      if (row.status === "pending") {
        for (const [label, value] of [["Grant", "grant"], ["Deny", "deny"]]) {
          const button = document.createElement("button"); button.type = "button"; button.textContent = label;
          button.addEventListener("click", async () => {
            const result = await request(`/api/credential-metadata-requests/${row.request_id}`, "POST", { decision: value });
            if (value === "grant" && result.status === 409) status.textContent = "Grant refused: trusted credential ownership metadata is unavailable; request remains pending.";
            else if (!result.ok) status.textContent = "Request decision could not be saved.";
            else { status.textContent = "Request denied."; await loadCredentialMetadataRequests(); }
          });
          decision.append(button);
        }
      }
      tr.append(decision); table.append(tr);
    }
    container.append(table); status.textContent = rows.length ? "" : "No metadata requests.";
  }

  async function loadCoordination() {
    const response = await request("/api/coordination");
    if (!response.ok) { showStatus(await responseError(response)); return; }
    const result = await response.json();
    document.querySelector("#work-claims").replaceChildren(makeGrid(
      ["Ticket", "Held by", "Agent ID", "Client", "Project", "Claimed", "Expires", "State", "Intent", "Handed over from"],
      result.claims.map((claim) => [
        claim.ticket_id, claim.identity, claim.agent_id, claim.client_id, claim.project_id,
        claim.claimed_at, claim.expires_at, claim.expired ? "expired" : "held",
        claim.intent, claim.handed_over_from,
      ]),
    ));
    document.querySelector("#open-operations").replaceChildren(makeGrid(
      ["Identity", "Operation", "Tool", "State", "Started", "Last change", "Client", "Project", "Ticket"],
      result.operations.map((operation) => [
        operation.identity, operation.operation_id, operation.tool, operation.status,
        operation.created_at, operation.updated_at, operation.client_id, operation.project_id,
        operation.ticket_id,
      ]),
    ));
    showStatus(`${result.claims.length} work claims, ${result.operations.length} open operations.`);
  }

  async function loadMetrics() {
    const window_hours = document.querySelector("#metrics-window").value;
    const response = await request(`/api/metrics?window_hours=${encodeURIComponent(window_hours)}`);
    if (!response.ok) { showStatus(await responseError(response)); return; }
    const result = await response.json();
    document.querySelector("#metrics-totals").replaceChildren(makeGrid(
      ["Window (hours)", "Since", "Calls", "Failures", "Slowest (ms)", "Pending", "Unknown", "Claims", "Expired claims"],
      [[
        result.window_hours, result.since, result.totals.calls, result.totals.failures,
        result.totals.max_ms, result.operations_open.pending, result.operations_open.unknown,
        result.work_claims.total, result.work_claims.expired,
      ]],
    ));
    document.querySelector("#metrics-by-tool").replaceChildren(makeGrid(
      ["Tool", "Calls", "Failures", "p95 (ms)", "Slowest (ms)"],
      result.by_tool.map((row) => [row.tool, row.calls, row.failures, row.p95_ms, row.max_ms]),
    ));
    document.querySelector("#metrics-by-identity").replaceChildren(makeGrid(
      ["Agent", "Calls", "Failures", "Last seen"],
      result.by_identity.map((row) => [row.identity, row.calls, row.failures, row.last_seen]),
    ));
    document.querySelector("#metrics-by-error").replaceChildren(makeGrid(
      ["Error code", "Calls"],
      result.by_error_code.map((row) => [row.error_code, row.calls]),
    ));
    showStatus(`${result.totals.calls} calls and ${result.totals.failures} failures in the last ${result.window_hours} h.`);
  }

  async function loadDiagnostics() {
    const response = await request("/api/diagnostics");
    if (!response.ok) { showStatus(await responseError(response)); return; }
    const result = await response.json();
    const configuration = result.configuration;
    document.querySelector("#diagnostics-summary").replaceChildren(makeGrid(
      ["Version", "Python", "SQLite", "Transport", "Bind", "Port", "Writes", "Panel", "TLS", "ITFlow key", "Decrypt password", "Log format", "Schema", "Audit rows"],
      [[
        result.server.version, result.server.python, result.server.sqlite,
        configuration.transport, configuration.bind, configuration.port,
        configuration.read_only ? "read only" : "enabled",
        configuration.gui_enabled ? "on" : "off",
        configuration.tls_configured ? "configured" : "none",
        configuration.itflow_api_key_configured ? "configured" : "missing",
        configuration.itflow_decrypt_password_configured ? "configured" : "not configured",
        configuration.log_format, result.database.user_version, result.database.audit_rows,
      ]],
    ));
    document.querySelector("#diagnostics-identities").replaceChildren(makeGrid(
      ["Name", "Role", "Expires", "Effective tools", "Clients", "Projects", "Tickets"],
      result.identities.map((identity) => [
        identity.name, identity.role, identity.expires_at, identity.effective_tools,
        (identity.client_ids || []).join(", "),
        identity.project_ids === null ? "all" : (identity.project_ids || []).join(", "),
        identity.ticket_ids === null ? "all" : (identity.ticket_ids || []).join(", "),
      ]),
    ));
    showStatus(`Diagnostics for ${result.server.version}; no secret is included.`);
  }

  async function reinstateIdentity(name) {
    const response = await request(`/api/identities/${encodeURIComponent(name)}/reinstate`, "POST", {});
    if (!response.ok) { showStatus(await responseError(response)); return; }
    const refreshed = await request("/api/identities");
    if (refreshed.ok) renderIdentities((await refreshed.json()).identities);
    await refreshPublicReplyIdentityPermissions();
    showStatus(`${name} is active again with the same agent ID; its token is unchanged.`);
  }

  async function rotateIdentityKey(name) {
    let apiKey = await requestSecret(`ITFlow API key for ${name}`);
    if (apiKey === null) return;
    try {
      const response = await request(`/api/identities/${encodeURIComponent(name)}/api-key`, "PATCH", { api_key: apiKey });
      if (!response.ok) { showStatus(await responseError(response)); return; }
      showStatus("Identity API key saved and loaded.");
    } finally {
      apiKey = "";
    }
  }

  async function resetIdentityKey(name) {
    if (!confirm(`Remove the key for ${name} and use the process API key?`)) return;
    const response = await request(`/api/identities/${encodeURIComponent(name)}/api-key`, "PATCH", { api_key: null });
    if (!response.ok) { showStatus(await responseError(response)); return; }
    showStatus("Identity now uses the process API key.");
  }

  function renderOneTimeToken(token) {
    clearOneTimeToken();
    const dialog = document.querySelector("#token-notice");
    const value = document.querySelector("#new-token");
    const copy = document.querySelector("#copy-token");
    const select = document.querySelector("#select-token");
    const close = document.querySelector("#close-token");
    const feedback = document.querySelector("#token-status");
    const version = tokenVersion;
    value.value = token;
    feedback.textContent = "";
    dialog.showModal();
    value.focus();
    copy.onclick = async () => {
      if (version !== tokenVersion || !value.value) return;
      try {
        if (!navigator.clipboard || typeof navigator.clipboard.writeText !== "function") {
          throw new Error("Clipboard unavailable.");
        }
        await navigator.clipboard.writeText(value.value);
        if (version !== tokenVersion) return;
        feedback.textContent = "Token copied.";
      } catch {
        if (version !== tokenVersion) return;
        selectTokenValue(value);
        feedback.textContent = "Clipboard unavailable or blocked. The token is selected; copy it manually.";
      }
    };
    select.onclick = () => {
      if (version !== tokenVersion || !value.value) return;
      selectTokenValue(value);
      feedback.textContent = "Token selected; copy it manually.";
    };
    close.onclick = clearOneTimeToken;
  }

  function selectTokenValue(value) {
    value.focus();
    value.select();
  }

  function clearOneTimeToken() {
    tokenVersion += 1;
    const dialog = document.querySelector("#token-notice");
    const value = document.querySelector("#new-token");
    const copy = document.querySelector("#copy-token");
    const select = document.querySelector("#select-token");
    const close = document.querySelector("#close-token");
    const feedback = document.querySelector("#token-status");
    if (value) value.value = "";
    if (feedback) feedback.textContent = "";
    if (dialog && dialog.open) dialog.close();
    if (copy) copy.onclick = null;
    if (select) select.onclick = null;
    if (close) close.onclick = null;
  }

  const tokenDialog = document.querySelector("#token-notice");
  tokenDialog.addEventListener("cancel", (event) => {
    event.preventDefault();
    clearOneTimeToken();
  });
  tokenDialog.addEventListener("close", () => {
    // close is queued by the browser. A previous modal lifetime may close after a
    // replacement token has already opened; never let that old event erase the new one.
    if (tokenDialog.open) return;
    if (document.querySelector("#new-token").value) clearOneTimeToken();
  });

  async function requestSecret(labelText) {
    return new Promise((resolve) => {
      const dialog = document.createElement("dialog");
      const form = document.createElement("form");
      const label = document.createElement("label");
      label.textContent = labelText;
      const input = document.createElement("input");
      input.type = "password";
      input.autocomplete = "new-password";
      input.required = true;
      label.append(input);
      const save = document.createElement("button");
      save.textContent = "Save key";
      const cancel = document.createElement("button");
      cancel.type = "button";
      cancel.textContent = "Cancel";
      form.append(label, save, cancel);
      dialog.append(form);
      document.body.append(dialog);
      let settled = false;
      form.addEventListener("submit", (event) => {
        event.preventDefault();
        settled = true;
        const value = input.value;
        input.value = "";
        dialog.close();
        resolve(value);
      });
      cancel.addEventListener("click", () => dialog.close());
      dialog.addEventListener("close", () => {
        input.value = "";
        dialog.remove();
        if (!settled) resolve(null);
      });
      dialog.showModal();
      input.focus();
    });
  }

  function requestPassword() {
    return new Promise((resolve) => {
      const dialog = document.createElement("dialog");
      const form = document.createElement("form");
      form.method = "dialog";
      const label = document.createElement("label");
      label.textContent = "New password";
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
      let settled = false;
      cancel.addEventListener("click", () => dialog.close());
      form.addEventListener("submit", (event) => {
        event.preventDefault();
        settled = true;
        const value = input.value;
        input.value = "";
        dialog.close();
        resolve(value);
      });
      dialog.addEventListener("close", () => { input.value = ""; dialog.remove(); if (!settled) resolve(null); });
      dialog.showModal();
      input.focus();
    });
  }

  function renderGrid(target, columns, rows) {
    document.querySelector(target).replaceChildren(makeGrid(
      columns.map((column) => column[1]),
      rows.map((row) => [...columns.map(([key]) => row[key]),]),
    ));
  }

  function makeGrid(headers, rows) {
    const table = document.createElement("table");
    const head = document.createElement("thead");
    const headerRow = document.createElement("tr");
    for (const label of headers) {
      const cell = document.createElement("th");
      cell.scope = "col";
      cell.textContent = label;
      headerRow.append(cell);
    }
    head.append(headerRow);
    const body = document.createElement("tbody");
    for (const row of rows) {
      const tableRow = document.createElement("tr");
      for (const item of row) {
        if (item instanceof Node) { tableRow.append(item); continue; }
        const cell = document.createElement("td");
        cell.textContent = item === null || item === undefined || item === "" ? "—" : String(item);
        tableRow.append(cell);
      }
      body.append(tableRow);
    }
    table.append(head, body);
    return table;
  }

  async function responseError(response) {
    try { return (await response.json()).error || "Request failed."; }
    catch { return "Request failed."; }
  }

  function parseIds(value) {
    const parts = value.split(",").map((item) => item.trim()).filter(Boolean);
    if (!parts.length || parts.some((item) => !/^\d+$/.test(item))) throw new Error("invalid ids");
    return [...new Set(parts.map(Number))];
  }

  function parseOptionalIds(value) {
    return value.trim() ? parseIds(value) : null;
  }

  function parsePositiveIds(value) {
    const parts = value.split(",").map((item) => item.trim()).filter(Boolean);
    if (parts.some((item) => !/^\d+$/.test(item))) throw new Error("invalid ids");
    const ids = parts.map(Number);
    if (ids.some((item) => !Number.isSafeInteger(item) || item <= 0)) throw new Error("invalid ids");
    return [...new Set(ids)];
  }

  function displayCeiling(value) {
    return value === null || value === undefined ? "No additional process ceiling" : JSON.stringify(value);
  }

  function showStatus(message) {
    status.textContent = message;
    status.hidden = false;
  }

  function showSettingsStatus(message) {
    document.querySelector("#settings-status").textContent = message;
  }

  function showPublicRepliesStatus(message) {
    document.querySelector("#public-replies-status").textContent = message;
  }
})();
