"use strict";
// All text from the server is inserted with textContent, never as HTML.

const $ = (id) => document.getElementById(id);
const state = { token: null, clients: [], scope: null, clientToken: null, conversationId: null, busy: false };

const MESSAGES = {
  question_blocked: "השאלה מכילה פרט מזהה ({what}) ולכן לא נשלחה. בחרו את הלקוח מהרשימה ונסחו את השאלה בלי שמות או מספרים מזהים.",
  blocked: "השאלה לא נשלחה: זוהה בה או בנתונים פרט מזהה. נסו לנסח מחדש.",
  chat_disabled: "העוזר אינו פעיל כרגע עבור הסוכנות שלכם.",
  rate_limited: "נשלחו יותר מדי שאלות בדקה האחרונה. נסו שוב בעוד רגע.",
  spend_limit: "הסוכנות הגיעה למכסת השימוש היומית. אפשר להמשיך מחר.",
  not_found: "הלקוח או השיחה לא נמצאו.",
  question_too_long: "השאלה ארוכה מדי.",
  llm_error: "אירעה תקלה בקבלת התשובה. נסו שוב.",
  stream_blocked: "התשובה לא הוצגה: זוהה בה פרט מזהה. האירוע דווח.",
  network: "אין חיבור לשרת. נסו שוב.",
  auth: "נדרשת התחברות מחדש.",
};
const REASONS = {
  israeli_id: "מספר זהות", phone: "מספר טלפון", email: "כתובת דוא״ל", full_date: "תאריך מלא",
  known_value: "מספר פוליסה או פרט מזהה של לקוח", ambiguous_client_name: "שם שמתאים לכמה לקוחות",
  name_of_unselected_client: "שם של לקוח שלא נבחר",
};

const NA = "לא זמין";  // missing in the source data; never shown as zero
const money = (n) => n == null ? NA : "₪" + Number(n).toLocaleString("he-IL", { maximumFractionDigits: 2 });
const pct = (n) => n == null ? NA : Number(n).toLocaleString("he-IL", { maximumFractionDigits: 2 }) + "%";
const initials = (name) => name.split(/\s+/).map((w) => w[0] || "").slice(0, 2).join("");

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text != null) node.textContent = text;
  return node;
}
function ltr(text) {  // numbers and policy numbers keep their direction inside Hebrew text
  const node = el("bdi", "num", text);
  node.dir = "ltr";
  return node;
}

async function api(path, options = {}) {
  const response = await fetch(path, {
    ...options,
    headers: { "Authorization": "Bearer " + state.token, "Content-Type": "application/json", ...(options.headers || {}) },
  });
  if (response.status === 401) { showNotice(MESSAGES.auth, true); throw new Error("auth"); }
  return response;
}

// ---- clients -------------------------------------------------------------

function renderClients() {
  const filter = $("client-search").value.trim();
  const list = $("client-list");
  list.replaceChildren();
  for (const c of state.clients) {
    if (filter && !c.name.includes(filter)) continue;
    const button = el("button", "client" + (state.clientToken === c.client_token ? " selected" : ""));
    button.type = "button";
    button.append(el("span", "avatar", initials(c.name)), el("span", null, c.name));
    button.addEventListener("click", () => select("client", c));
    const li = el("li");
    li.append(button);
    list.append(li);
  }
  $("all-clients").classList.toggle("selected", state.scope === "all");
}

function select(scope, client) {
  if (state.busy) return;
  state.scope = scope;
  state.clientToken = scope === "client" ? client.client_token : null;
  state.conversationId = null;
  $("chat-title").textContent = scope === "client" ? client.name : "כל הלקוחות שלי";
  $("chat-sub").textContent = scope === "client"
    ? "השאלות מתייחסות ללקוח שנבחר. אין צורך להקליד את שמו."
    : "שאלות רוחב על כל הלקוחות. סכומים בתשובות מעוגלים; הערכים המדויקים מוצגים בלוח הנתונים.";
  $("new-chat").hidden = false;
  $("question").disabled = false;
  $("send").disabled = false;
  hideNotice();
  resetMessages();
  renderClients();
  scope === "client" ? loadClientPanel(client) : loadPortfolioPanel();
  $("question").focus();
}

function resetMessages() {
  const box = $("messages");
  box.replaceChildren();
  const welcome = el("div", "welcome");
  welcome.append(el("strong", null, "אפשר להתחיל לשאול"),
    document.createTextNode("למשל: מה דמי הניהול בכל המוצרים? מה היתרה הכוללת? איזה כיסויים קיימים?"));
  box.append(welcome);
}

// ---- data panel (exact values from our DB) --------------------------------

async function loadClientPanel(client) {
  $("panel-title").textContent = "נתוני " + client.name;
  const body = $("panel-body");
  body.replaceChildren(el("p", "empty", "טוען…"));
  const response = await api(`/api/clients/${encodeURIComponent(client.client_token)}/data`);
  if (!response.ok || state.clientToken !== client.client_token) return;
  const data = await response.json();
  const total = data.policies.reduce((sum, p) => sum + (p.balance || 0), 0);
  const deposits = data.policies.reduce((sum, p) => sum + (p.monthly_deposit || 0), 0);
  const kpis = el("div", "kpis");
  for (const [k, v] of [["גיל", data.age ?? "—"], ["יתרה כוללת", money(total)], ["הפקדה חודשית", money(deposits)]]) {
    const box = el("div", "kpi");
    box.append(el("div", "v", String(v)), el("div", "k", k));
    kpis.append(box);
  }
  body.replaceChildren(kpis);
  for (const p of data.policies) {
    const card = el("div", "policy");
    card.append(el("div", "t", `${p.product_type} · ${p.managing_company}`));
    const number = el("div", "n", "מס׳ פוליסה ");
    number.append(ltr(p.policy_number));
    card.append(number);
    const dl = el("dl");
    const rows = [
      ["יתרה", money(p.balance)], ["הפקדה חודשית", money(p.monthly_deposit)],
      ...(p.monthly_premium != null ? [["פרמיה חודשית", money(p.monthly_premium)]] : []),
      ["דמי ניהול מהפקדה", pct(p.deposit_fee_pct)], ["דמי ניהול מצבירה", pct(p.accumulation_fee_pct)],
      ["מסלול השקעה", p.investment_track || "—"], ["סטטוס", p.status || "—"],
      ["הצטרפות", p.join_year ? `${String(p.join_month || "").padStart(2, "0")}/${p.join_year}` : "—"],
      ...p.coverages.map((c) => [
        `כיסוי: ${c.coverage_type}`,
        c.amount == null ? NA : money(c.amount) + (c.payout_type === "monthly" ? " לחודש" : ""),
      ]),
    ];
    for (const [k, v] of rows) dl.append(el("dt", null, k), el("dd", null, v));
    card.append(dl);
    body.append(card);
  }
}

async function loadPortfolioPanel() {
  $("panel-title").textContent = "כל הלקוחות שלי";
  const body = $("panel-body");
  body.replaceChildren(el("p", "empty", "טוען…"));
  const response = await api("/api/portfolio");
  if (!response.ok || state.scope !== "all") return;
  const rows = await response.json();
  const table = el("table", "portfolio");
  const head = el("tr");
  head.append(el("th", null, "לקוח"), el("th", "num", "מוצרים"), el("th", "num", "יתרה כוללת"));
  table.append(head);
  for (const r of rows) {
    const tr = el("tr");
    tr.append(el("td", null, r.name), el("td", "num", String(r.policies)), el("td", "num", money(r.total_balance)));
    table.append(tr);
  }
  body.replaceChildren(table);
}

// ---- chat ----------------------------------------------------------------

function addMessage(role, text) {
  const box = $("messages");
  box.querySelector(".welcome")?.remove();
  const message = el("div", "msg " + role);
  if (role === "assistant") message.append(el("span", "ai-label", "נוצר על ידי AI"));
  const body = el("span", "body", text);
  message.append(body);
  box.append(message);
  box.scrollTop = box.scrollHeight;
  return { message, body };
}

function showNotice(text, isError, actions) {
  const notice = $("notice");
  notice.replaceChildren(document.createTextNode(text));
  notice.className = "notice" + (isError ? " error" : "");
  if (actions) {
    const row = el("div", "actions");
    for (const [label, primary, handler] of actions) {
      const button = el("button", primary ? "primary" : null, label);
      button.type = "button";
      button.addEventListener("click", handler);
      row.append(button);
    }
    notice.append(row);
  }
  notice.hidden = false;
}
function hideNotice() { $("notice").hidden = true; }

function setBusy(busy) {
  state.busy = busy;
  $("send").disabled = busy || !state.scope;
  $("question").disabled = busy || !state.scope;
}

async function ask(question, confirmName) {
  hideNotice();
  setBusy(true);
  let response;
  try {
    response = await api("/api/chat", {
      method: "POST",
      body: JSON.stringify({
        question, scope: state.scope, client_token: state.clientToken,
        conversation_id: state.conversationId, confirm_name: !!confirmName,
      }),
    });
  } catch (error) {
    if (error.message !== "auth") showNotice(MESSAGES.network, true);
    setBusy(false);
    return;
  }

  if (!response.ok) {  // refused before anything was sent to the model
    const body = await response.json().catch(() => ({}));
    if (body.error === "name_confirmation") {
      showNotice("נראה שהשאלה כוללת שם פרטי. שמות אינם נדרשים ועדיף שלא לשלוח אותם. לערוך את השאלה או לשלוח בכל זאת?", false, [
        ["עריכה", true, () => { hideNotice(); $("question").focus(); }],
        ["שליחה בכל זאת", false, () => ask(question, true)],
      ]);
    } else if (body.error === "question_blocked") {
      showNotice(MESSAGES.question_blocked.replace("{what}", REASONS[body.reason] || "פרט מזהה"), true);
    } else {
      showNotice(MESSAGES[body.error] || MESSAGES.llm_error, true);
    }
    setBusy(false);
    $("question").focus();
    return;
  }

  $("question").value = "";
  autoGrow();
  addMessage("user", question);
  const answer = addMessage("assistant", "");
  answer.body.classList.add("typing");
  try {
    await readEvents(response, (event, data) => {
      if (event === "meta") state.conversationId = data.conversation_id;
      if (event === "delta") {
        answer.body.textContent += data.text;
        $("messages").scrollTop = $("messages").scrollHeight;
      }
      if (event === "done") {
        answer.message.append(el("span", "foot", "מידע וניתוח לסוכן בלבד, לא המלצה אישית ללקוח. ההחלטה בידי הסוכן."));
      }
      if (event === "error") {  // nothing of a blocked answer stays on screen
        answer.body.textContent = data.code === "blocked" ? MESSAGES.stream_blocked : MESSAGES.llm_error;
        answer.message.classList.add("error");
      }
    });
  } catch {
    answer.body.textContent = MESSAGES.network;
    answer.message.classList.add("error");
  }
  answer.body.classList.remove("typing");
  setBusy(false);
  $("question").focus();
}

async function readEvents(response, onEvent) {
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    let end;
    while ((end = buffer.indexOf("\n\n")) >= 0) {
      const block = buffer.slice(0, end);
      buffer = buffer.slice(end + 2);
      const event = /^event: (.*)$/m.exec(block)?.[1];
      const data = /^data: (.*)$/m.exec(block)?.[1];
      if (event && data) onEvent(event, JSON.parse(data));
    }
  }
}

function autoGrow() {
  const box = $("question");
  box.style.height = "auto";
  box.style.height = Math.min(box.scrollHeight, 140) + "px";
}

// ---- views ---------------------------------------------------------------

function showView(view) {
  for (const name of ["chat", "upload", "admin"]) $("view-" + name).hidden = name !== view;
  for (const tab of document.querySelectorAll(".tab")) tab.classList.toggle("selected", tab.dataset.view === view);
  if (view === "admin") loadAdmin();
}

// ---- upload --------------------------------------------------------------

const REJECTION_LABELS = {
  schema_invalid: "הקובץ אינו תואם את מבנה הממשק האחיד", unsafe_xml: "קובץ XML לא בטוח",
  unsupported_format: "סוג קובץ לא נתמך", header_not_found: "שורת הכותרות לא נמצאה",
  missing_id: "חסר מספר זהות", invalid_id_check_digit: "מספר זהות לא תקין",
  unsupported_id_type: "סוג מזהה לא נתמך", missing_policy_number: "חסר מספר פוליסה",
  missing_company: "חסרה חברה מנהלת", duplicate_policy: "פוליסה כפולה בקובץ (נשמרה האחרונה)",
  client_not_imported: "הלקוח של הפוליסה לא נקלט", policy_of_another_client: "הפוליסה רשומה אצל לקוח אחר",
  archive_too_large: "הארכיון גדול מדי",
};
const SOURCE_LABELS = { mislaka: "מסלקה פנסיונית", har_habituach: "הר הביטוח", unknown: "לא מזוהה" };

function kpi(label, value) {
  const box = el("div", "kpi");
  box.append(el("div", "v", String(value)), el("div", "k", label));
  return box;
}

function renderImport(fileName, summary) {
  const card = el("div", "result");
  card.append(el("div", "name", fileName));
  const kpis = el("div", "kpis");
  kpis.append(kpi("לקוחות בקובץ", summary.clients_found), kpi("לקוחות חדשים", summary.clients_new),
    kpi("פוליסות חדשות", summary.policies_new), kpi("פוליסות שעודכנו", summary.policies_updated),
    kpi("שורות שנדחו", summary.rows_rejected));
  card.append(kpis);
  if (summary.clients_assigned_to_others) {
    // A count only: these clients belong to other agents and are not listed here.
    card.append(el("div", "assigned-note",
      `${summary.clients_assigned_to_others} לקוחות חדשים שויכו לסוכנים אחרים לפי מספר המפיץ, ולכן אינם מופיעים ברשימה שלכם.`));
  }
  if (summary.rows_rejected) {
    const details = el("details");
    details.open = true;
    details.append(el("summary", null, "מה נדחה ולמה"));
    for (const file of summary.files) {
      if (!file.rejected.length) continue;
      const block = el("div", "file");
      block.append(el("b", null, file.name), document.createTextNode(" · " + (SOURCE_LABELS[file.source] || file.source)));
      const list = el("ul");
      for (const r of file.rejected.slice(0, 50)) {
        const item = el("li", null, (REJECTION_LABELS[r.reason] || r.reason) + " · ");
        item.append(ltr(r.location));
        list.append(item);
      }
      if (file.rejected.length > 50) list.append(el("li", null, `ועוד ${file.rejected.length - 50}`));
      block.append(list);
      details.append(block);
    }
    card.append(details);
  }
  return card;
}

async function uploadFiles(files) {
  const results = $("upload-results");
  for (const file of files) {
    const pending = el("div", "result");
    pending.append(el("div", "name", file.name), el("div", "empty", "מעלה ומעבד…"));
    results.prepend(pending);
    let card;
    if (file.size > 50 * 1024 * 1024) {
      card = failedCard(file.name, "הקובץ גדול מ-50MB.");
    } else {
      try {
        // Raw body, one file per request: the server keeps it in memory only.
        const response = await api("/api/import", {
          method: "POST", body: file,
          headers: { "Content-Type": "application/octet-stream", "X-Filename": encodeURIComponent(file.name) },
        });
        card = response.ok ? renderImport(file.name, await response.json())
          : failedCard(file.name, response.status === 413 ? "הקובץ גדול מ-50MB." : "הקובץ לא נקלט.");
      } catch { card = failedCard(file.name, MESSAGES.network); }
    }
    pending.replaceWith(card);
  }
  state.clients = await (await api("/api/clients")).json();
  renderClients();
}

function failedCard(name, message) {
  const card = el("div", "result failed");
  card.append(el("div", "name", name), el("div", null, message));
  return card;
}

// ---- admin ---------------------------------------------------------------

async function loadAdmin() {
  const [assignRes, distRes] = await Promise.all([api("/api/admin/assignments"), api("/api/admin/distributors")]);
  if (!assignRes.ok || !distRes.ok) return;
  const { clients, agents } = await assignRes.json();
  const options = $("agents");
  options.replaceChildren(...agents.map((a) => { const o = el("option"); o.value = a; return o; }));

  const table = $("assignments");
  const head = el("tr");
  head.append(el("th", null, "לקוח"), el("th", null, "סוכן משויך"), el("th", null, ""));
  table.replaceChildren(head);
  for (const c of clients) {
    const tr = el("tr");
    const input = el("input");
    input.value = c.agents.join(", ");
    input.dir = "ltr";
    input.setAttribute("list", "agents");
    input.setAttribute("aria-label", "מזהה סוכן עבור " + c.name);
    const save = el("button", null, "שמירה");
    save.type = "button";
    const status = el("span", "saved");
    save.addEventListener("click", async () => {
      const response = await api("/api/admin/assignments", {
        method: "PUT", body: JSON.stringify({ client_token: c.client_token, agent_user_id: input.value.trim() }),
      });
      status.textContent = response.ok ? "נשמר" : "לא נשמר: מזהה סוכן לא תקין";
    });
    const actions = el("td");
    actions.append(save, status);
    const cell = el("td");
    cell.append(input);
    if (!c.agents.length) cell.append(el("span", "badge", "לא משויך"));
    tr.append(el("td", null, c.name), cell, actions);
    table.append(tr);
  }

  const dist = $("distributors");
  const dhead = el("tr");
  dhead.append(el("th", null, "חברה מנהלת"), el("th", null, "מספר מפיץ"), el("th", null, "סוכן"), el("th", null, ""));
  dist.replaceChildren(dhead);
  for (const d of await distRes.json()) {
    const tr = el("tr");
    const remove = el("button", null, "הסרה");
    remove.type = "button";
    remove.addEventListener("click", async () => {
      await api(`/api/admin/distributors?managing_company=${encodeURIComponent(d.managing_company)}&distributor_number=${encodeURIComponent(d.distributor_number)}`, { method: "DELETE" });
      loadAdmin();
    });
    const number = el("td"); number.append(ltr(d.distributor_number));
    const agent = el("td"); agent.append(ltr(d.agent_user_id));
    const actions = el("td"); actions.append(remove);
    tr.append(el("td", null, d.managing_company), number, agent, actions);
    dist.append(tr);
  }
}

// ---- start ---------------------------------------------------------------

async function start() {
  // Dev sign-in: a token in the URL fragment (never sent to the server in the URL).
  // Production gets the token from the Formaly SSO session.
  const fromHash = new URLSearchParams(location.hash.slice(1)).get("token");
  if (fromHash) {
    sessionStorage.setItem("formaly_token", fromHash);
    history.replaceState(null, "", location.pathname);
  }
  state.token = sessionStorage.getItem("formaly_token");
  if (!state.token) { showNotice(MESSAGES.auth, true); return; }

  const me = await (await api("/api/me")).json();
  $("user").textContent = `${me.user_id} · ${me.role === "agency_admin" ? "מנהל סוכנות" : "סוכן"}`;
  state.clients = await (await api("/api/clients")).json();
  renderClients();
  resetMessages();

  $("tab-admin").hidden = me.role !== "agency_admin";
  for (const tab of document.querySelectorAll(".tab")) tab.addEventListener("click", () => showView(tab.dataset.view));
  $("files").addEventListener("change", (e) => { uploadFiles([...e.target.files]); e.target.value = ""; });
  const drop = $("drop");
  for (const type of ["dragenter", "dragover"]) drop.addEventListener(type, (e) => { e.preventDefault(); drop.classList.add("over"); });
  for (const type of ["dragleave", "drop"]) drop.addEventListener(type, (e) => { e.preventDefault(); drop.classList.remove("over"); });
  drop.addEventListener("drop", (e) => uploadFiles([...e.dataTransfer.files]));
  $("distributor-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const form = new FormData(e.target);
    const response = await api("/api/admin/distributors", { method: "PUT", body: JSON.stringify(Object.fromEntries(form)) });
    $("admin-notice").hidden = response.ok;
    $("admin-notice").textContent = response.ok ? "" : "לא נשמר: בדקו את מספר המפיץ ומזהה הסוכן.";
    if (response.ok) { e.target.reset(); loadAdmin(); }
  });

  $("client-search").addEventListener("input", renderClients);
  $("all-clients").addEventListener("click", () => select("all"));
  $("new-chat").addEventListener("click", () => {
    if (state.busy) return;
    state.conversationId = null;
    hideNotice();
    resetMessages();
  });
  $("question").addEventListener("input", autoGrow);
  $("question").addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); $("ask").requestSubmit(); }
  });
  $("ask").addEventListener("submit", (e) => {
    e.preventDefault();
    const question = $("question").value.trim();
    if (question && !state.busy && state.scope) ask(question, false);
  });
}

start();
