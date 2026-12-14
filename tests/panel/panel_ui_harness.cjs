const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");

class Element {
  constructor(tag = "div", id = "") {
    this.tagName = tag.toUpperCase();
    this.id = id;
    this.children = [];
    this.listeners = {};
    this.dataset = {};
    this.elements = {};
    this.hidden = false;
    this.disabled = false;
    this.checked = false;
    this.value = "";
    this.text = "";
    this.type = "";
    this.onclick = null;
  }
  addEventListener(type, listener) { (this.listeners[type] ||= []).push(listener); }
  append(...children) { this.children.push(...children); }
  replaceChildren(...children) { this.children = [...children]; this.text = ""; }
  reset() { for (const element of Object.values(this.elements)) element.value = ""; }
  remove() { this.removed = true; }
  close() { this.closed = true; for (const listener of this.listeners.close || []) listener({}); }
  showModal() { this.open = true; }
  focus() {}
  set textContent(value) { this.text = String(value); this.children = []; }
  get textContent() { return this.text + this.children.map((child) => child.textContent).join(""); }
  async emit(type) {
    const event = { preventDefault() {}, currentTarget: this };
    const listeners = [...(this.listeners[type] || [])];
    for (const listener of listeners) await listener(event);
    if (type === "click" && this.onclick) await this.onclick(event);
  }
  find(predicate) {
    if (predicate(this)) return this;
    for (const child of this.children) {
      if (child instanceof Element) {
        const found = child.find(predicate);
        if (found) return found;
      }
    }
    return null;
  }
}

class FormDataFake {
  constructor(form) { this.form = form; }
  entries() { return Object.entries(this.form.elements).map(([key, value]) => [key, value.value]); }
}

function response(payload, status = 200) {
  return { ok: status >= 200 && status < 300, status, async json() { return payload; } };
}

async function run() {
  const root = process.cwd();
  const html = fs.readFileSync(`${root}/src/miautrix_itflow_mcp/static/index.html`, "utf8");
  const script = fs.readFileSync(`${root}/src/miautrix_itflow_mcp/static/panel.js`, "utf8");
  const ids = [
    "status", "logout", "create-identity", "cancel-edit", "token-notice", "new-token", "copy-token", "close-token",
    "identities", "capabilities", "settings-form", "read-only", "allowed-client-ids", "allowed-project-ids",
    "allowed-sources", "itflow-base-url", "itflow-host-header", "itflow-api-key", "ceilings",
    "settings-status", "users", "audit-search", "audit-query", "clear-audit-search", "admin-audit",
    "operations-audit", "audit-previous", "audit-next", "audit-page",
    "refresh-coordination", "work-claims", "open-operations",
    "refresh-metrics", "metrics-window", "metrics-totals", "metrics-by-tool",
    "metrics-by-identity", "metrics-by-error",
    "refresh-diagnostics", "diagnostics-summary", "diagnostics-identities",
  ];
  const elements = Object.fromEntries(ids.map((id) => [id, new Element("div", id)]));
  const form = (id, names) => {
    elements[id] = new Element("form", id);
    elements[id].elements = Object.fromEntries(names.map((name) => [name, new Element("input")]));
  };
  form("create-identity", ["name", "role", "client_ids", "project_ids", "ticket_ids",
    "expires_in_days", "never_expires", "allowed_tools", "denied_tools"]);
  elements["create-identity"].elements.client_ids.value = "0";
  // The real page ships 90 in the term field and the checkbox clear (I06). The fake DOM
  // has to carry both, or the enrolment path throws on a field that is not there: that
  // is exactly how this harness failed when the term was added.
  elements["create-identity"].elements.expires_in_days.value = "90";
  elements["create-identity"].elements.never_expires.checked = false;
  elements["create-identity"].elements.role.value = "reader";
  form("settings-form", ["read_only", "allowed_client_ids", "allowed_project_ids", "allowed_sources", "itflow_base_url", "itflow_host_header", "itflow_api_key"]);
  form("audit-search", ["search"]);
  // The real page ships a window selector with 24 chosen. Without a value the metrics
  // view asks for an empty window, which is how this harness caught the omission.
  elements["metrics-window"].value = "24";
  const body = new Element("body");
  elements["token-notice"].append(elements["new-token"], elements["copy-token"], elements["close-token"]);
  body.append(elements["token-notice"]);
  let identities = [];
  let settings = {
    read_only: false,
    allowed_client_ids: [0],
    allowed_project_ids: null,
    allowed_sources: ["127.0.0.0/8"],
    itflow_base_url: "https://itflow.example.test",
    itflow_host_header: "itflow.example.test",
    ceilings: { read_only: false, allowed_client_ids: [0, 1], allowed_project_ids: null, allowed_sources: [] },
  };
  const calls = [];
  let mintedToken = "FAKE-one-time-ui-token";
  let clipboard = "";
  let rejectWideClient = false;
  let failSettingsReload = false;
  const auditRows = {
    admin: [{ id: 1, timestamp: "now", actor: "alpha", action: "settings.updated", source: "127.0.0.1" }],
    operations: [{ id: 2, timestamp: "now", identity: "agent", tool: "read_ticket", operation_id: "op-1", client_id: 0, outcome: "succeeded", duration_ms: 1 }],
    page: { limit: 50, offset: 0, admin_total: 1, operations_total: 1 },
  };
  const document = {
    body,
    querySelector(selector) {
      if (selector === 'form[action="/login"]') return null;
      if (selector === "#logout") return elements.logout;
      return elements[selector.replace(/^#/, "")] || null;
    },
    createElement(tag) { return new Element(tag); },
    createTextNode(text) { const node = new Element("text"); node.textContent = text; return node; },
  };
  const fetch = async (url, init = {}) => {
    calls.push({ url, init });
    if (url === "/api/session") return response({ csrf_token: "fake-csrf" });
    if (url === "/api/users") return response({ users: [] });
    if (url === "/api/identities" && (init.method || "GET") === "GET") return response({ identities });
    if (url === "/api/identities" && init.method === "POST") {
      identities = [{ name: "reader-new", role: "reader", client_ids: [0], project_ids: null, ticket_ids: null, enabled: true, effective_tools: ["get_ticket", "itflow_health"] }];
      return response({ name: "reader-new", token: mintedToken }, 201);
    }
    if (url.includes("/revoke")) {
      identities = identities.map((identity) => ({ ...identity, enabled: false }));
      return response({ ok: true });
    }
    if (url === "/api/capabilities") {
      return response({
        identity: JSON.parse(init.body).identity,
        read_endpoints: { "clients/read.php": "available", "tickets/read.php": "denied" },
        known_gaps: [{ capability: "project phases", state: "absent from the ITFlow API", detail: "No phase endpoint." }],
        duration_ms: 12,
      });
    }
    if (url.includes("/api-key")) return response({ ok: true });
    if (url === "/api/settings" && (init.method || "GET") === "GET") return response({ settings });
    if (url === "/api/settings" && init.method === "PATCH") {
      const body = JSON.parse(init.body);
      if (rejectWideClient && body.allowed_client_ids.includes(99)) return response({ error: "MCP_ALLOWED_CLIENT_IDS exceeds server.env." }, 400);
      if (failSettingsReload) return response({ error: "hay cambios guardados sin cargar" }, 503);
      const { csrf_token, itflow_api_key, ...editable } = body;
      settings = { ...settings, ...editable };
      return response({ ok: true });
    }
    if (url.startsWith("/api/audit")) return response(auditRows);
    if (url.startsWith("/api/metrics")) {
      return response({
        window_hours: 24, since: "yesterday", oldest_audited_at: "yesterday",
        totals: { calls: 11, failures: 1, max_ms: 12000 },
        by_outcome: [{ outcome: "ok", calls: 10 }, { outcome: "denied", calls: 1 }],
        by_tool: [{ tool: "list_clients", calls: 10, failures: 0, p95_ms: 12000, max_ms: 12000 }],
        by_identity: [{ identity: "agent-one", calls: 11, failures: 1, last_seen: "now" }],
        by_error_code: [{ error_code: "forbidden", calls: 1 }],
        operations_open: { pending: 0, unknown: 1 },
        work_claims: { total: 1, expired: 0 },
      });
    }
    if (url.startsWith("/api/diagnostics")) {
      return response({
        generated_at: "now",
        server: { version: "1.12.0", python: "3.13.5", platform: "Linux", sqlite: "3.53.1", pid: 7 },
        configuration: {
          transport: "http", bind: "10.11.1.30", port: 8765, read_only: false, gui_enabled: true,
          allowed_hosts: [], allowed_origins: [], allowed_sources: [], allowed_client_ids: [0, 1],
          allowed_project_ids: null, itflow_timeout_seconds: 10, itflow_status_map: {},
          tls_configured: true, itflow_api_key_configured: true,
          itflow_decrypt_password_configured: false, log_format: "json",
        },
        identities: [{ name: "agent-one", role: "executor", expires_at: null, effective_tools: 21,
          client_ids: [0, 1], project_ids: null, ticket_ids: null }],
        database: { user_version: 9, tables: ["audit"], audit_rows: 11, admin_audit_rows: 3,
          operations_rows: 1, oldest_audit_at: "then", newest_audit_at: "now" },
        tools: { total: 41, mutations: 19, local_writes: 3 },
      });
    }
    if (url === "/api/coordination") {
      return response({
        claims: [{ ticket_id: 41, identity: "agent-one", agent_id: "AG-1", client_id: 0, project_id: 7,
          claimed_at: "now", expires_at: "later", expired: false, intent: "Reading the logs",
          handed_over_from: null }],
        operations: [{ identity: "agent-one", operation_id: "op-7", tool: "add_internal_note",
          status: "unknown", created_at: "now", updated_at: "now", client_id: 0, project_id: 7,
          ticket_id: 41 }],
      });
    }
    return response({ error: "not found" }, 404);
  };
  const context = {
    document,
    Node: Element,
    FormData: FormDataFake,
    URLSearchParams,
    fetch,
    location: { assign() {}, reload() {} },
    confirm: () => true,
    prompt: () => "fake@example.test",
    navigator: { clipboard: { async writeText(value) { clipboard = value; } } },
    console,
  };
  vm.runInNewContext(script, context);
  await new Promise((resolve) => setTimeout(resolve, 0));

  const create = elements["create-identity"];
  create.elements.name.value = "reader-new";
  create.elements.role.value = "reader";
  create.elements.client_ids.value = "0";
  await create.emit("submit");
  assert.equal(elements["new-token"].textContent, mintedToken);
  assert.match(html, /token is shown once and cannot be viewed again after you close/i);
  await elements["copy-token"].emit("click");
  assert.equal(clipboard, mintedToken);
  await elements["close-token"].emit("click");
  assert.equal(elements["new-token"].textContent, "");
  assert.equal(elements["token-notice"].hidden, true);
  assert.equal(body.textContent.includes(mintedToken), false);
  assert.equal(calls.filter((call) => call.url === "/api/identities" && call.init.method === "POST").length, 1);

  const revokeButton = elements.identities.find((node) => node.textContent === "Revoke");
  assert.ok(revokeButton);
  await revokeButton.emit("click");
  assert.ok(calls.some((call) => call.url === "/api/identities/reader-new/revoke" && call.init.method === "POST"));

  const rotateButton = elements.identities.find((node) => node.textContent === "Set or rotate ITFlow key");
  const rotating = rotateButton.emit("click");
  await new Promise((resolve) => setTimeout(resolve, 0));
  const secretDialog = body.find((node) => node.tagName === "DIALOG" && node.open);
  const secretInput = secretDialog.find((node) => node.tagName === "INPUT");
  secretInput.value = "FAKE-rotated-identity-key";
  const secretForm = secretDialog.find((node) => node.tagName === "FORM");
  await secretForm.emit("submit");
  await rotating;
  const keyCall = calls.find((call) => call.url === "/api/identities/reader-new/api-key");
  assert.ok(keyCall);
  assert.equal(JSON.parse(keyCall.init.body).api_key, "FAKE-rotated-identity-key");
  const processKeyButton = elements.identities.find((node) => node.textContent === "Use process key");
  await processKeyButton.emit("click");
  const resetKeyCall = calls.filter((call) => call.url === "/api/identities/reader-new/api-key").at(-1);
  assert.equal(JSON.parse(resetKeyCall.init.body).api_key, null);

  // W09: the row must state the effective set, not only the allowlist and the denial.
  const effectiveCell = elements.identities.find((node) => node.textContent === "2 tools");
  assert.ok(effectiveCell, "the identity row does not show the effective tool count");
  assert.equal(effectiveCell.title, "get_ticket, itflow_health");

  // W10: the capability probe fills its own container with endpoints and gaps.
  const capabilitiesButton = elements.identities.find((node) => node.textContent === "API capabilities");
  assert.ok(capabilitiesButton, "the identity row has no capability button");
  await capabilitiesButton.emit("click");
  const capabilityCall = calls.find((call) => call.url === "/api/capabilities");
  assert.ok(capabilityCall);
  assert.equal(JSON.parse(capabilityCall.init.body).identity, "reader-new");
  assert.ok(elements.capabilities.find((node) => node.textContent === "clients/read.php"));
  assert.ok(elements.capabilities.find((node) => node.textContent === "project phases"));

  // 1.11: the coordination tables are filled on load, and the button refreshes them.
  assert.ok(calls.some((call) => call.url === "/api/coordination"), "coordination is not loaded");
  assert.ok(elements["work-claims"].find((node) => node.textContent === "agent-one"));
  assert.ok(elements["work-claims"].find((node) => node.textContent === "Reading the logs"));
  assert.ok(elements["open-operations"].find((node) => node.textContent === "op-7"));
  await elements["refresh-coordination"].emit("click");
  assert.equal(calls.filter((call) => call.url === "/api/coordination").length, 2);

  // 1.12: metrics and diagnostics fill on load, and no secret reaches either table.
  assert.ok(calls.some((call) => call.url.startsWith("/api/metrics")), "metrics are not loaded");
  assert.ok(elements["metrics-totals"].find((node) => node.textContent === "11"));
  assert.ok(elements["metrics-by-tool"].find((node) => node.textContent === "12000"),
    "the p95 column is missing");
  assert.ok(elements["metrics-by-error"].find((node) => node.textContent === "forbidden"));
  await elements["refresh-metrics"].emit("click");
  assert.equal(calls.filter((call) => call.url.startsWith("/api/metrics")).length, 2);
  // Changing the window asks again, with the window in the query string.
  elements["metrics-window"].value = "168";
  await elements["metrics-window"].emit("change");
  assert.ok(calls.some((call) => call.url === "/api/metrics?window_hours=168"),
    "the window selector does not reach the request");

  assert.ok(calls.some((call) => call.url.startsWith("/api/diagnostics")),
    "diagnostics are not loaded");
  assert.ok(elements["diagnostics-summary"].find((node) => node.textContent === "configured"),
    "a configured secret is not reported as configured");
  assert.ok(elements["diagnostics-summary"].find((node) => node.textContent === "not configured"));
  assert.ok(elements["diagnostics-identities"].find((node) => node.textContent === "agent-one"));
  await elements["refresh-diagnostics"].emit("click");
  assert.equal(calls.filter((call) => call.url.startsWith("/api/diagnostics")).length, 2);

  const settingsForm = elements["settings-form"];
  settingsForm.elements.read_only.checked = true;
  settingsForm.elements.allowed_client_ids.value = "0";
  settingsForm.elements.allowed_sources.value = "127.0.0.0/8";
  settingsForm.elements.itflow_base_url.value = "https://itflow.example.test";
  settingsForm.elements.itflow_host_header.value = "itflow.example.test";
  await settingsForm.emit("submit");
  assert.ok(calls.some((call) => call.url === "/api/settings" && call.init.method === "PATCH"));
  assert.match(elements.ceilings.textContent, /locked on by the process environment|does not force read-only/i);
  assert.match(html, /Changing the ITFlow address requires entering the API key again/i);
  assert.match(html, /no systemd restart control/i);
  rejectWideClient = true;
  settingsForm.elements.allowed_client_ids.value = "0,99";
  await settingsForm.emit("submit");
  assert.match(elements["settings-status"].textContent, /exceeds server\.env/);
  rejectWideClient = false;
  settingsForm.elements.allowed_client_ids.value = "0";
  settingsForm.elements.itflow_base_url.value = "https://new-itflow.example.test";
  const patchesBeforeMissingKey = calls.filter((call) => call.url === "/api/settings" && call.init.method === "PATCH").length;
  await settingsForm.emit("submit");
  assert.match(elements["settings-status"].textContent, /Re-enter the API key/);
  assert.equal(calls.filter((call) => call.url === "/api/settings" && call.init.method === "PATCH").length, patchesBeforeMissingKey);
  settingsForm.elements.itflow_api_key.value = "FAKE-reentered-process-key";
  await settingsForm.emit("submit");
  const addressChange = calls.filter((call) => call.url === "/api/settings" && call.init.method === "PATCH").at(-1);
  assert.equal(JSON.parse(addressChange.init.body).itflow_api_key, "FAKE-reentered-process-key");
  assert.equal(elements["itflow-api-key"].value, "");
  failSettingsReload = true;
  await settingsForm.emit("submit");
  assert.equal(elements["settings-status"].textContent, "hay cambios guardados sin cargar");

  elements["audit-query"].value = "needle-in-search";
  await elements["audit-search"].emit("submit");
  const auditRequest = calls.filter((call) => call.url.startsWith("/api/audit")).at(-1);
  assert.equal(auditRequest.init.method, "POST");
  assert.equal(auditRequest.url.includes("needle-in-search"), false);
  assert.equal(JSON.parse(auditRequest.init.body).search, "needle-in-search");
  assert.ok(elements["admin-audit"].find((node) => node.tagName === "TABLE"));
  assert.ok(elements["operations-audit"].find((node) => node.tagName === "TABLE"));
  assert.match(html, /server; administrative and MCP operation records remain separate/i);
  assert.match(script, /visibleToken = ""/);
}

run().then(() => process.stdout.write("panel UI flows passed\n")).catch((error) => {
  process.stderr.write(`${error.stack || error}\n`);
  process.exitCode = 1;
});
