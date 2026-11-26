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

const money = (n) => n == null ? "—" : "₪" + Number(n).toLocaleString("he-IL", { maximumFractionDigits: 2 });
const pct = (n) => n == null ? "—" : Number(n).toLocaleString("he-IL", { maximumFractionDigits: 2 }) + "%";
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
      ["דמי ניהול מהפקדה", pct(p.deposit_fee_pct)], ["דמי ניהול מצבירה", pct(p.accumulation_fee_pct)],
      ["מסלול השקעה", p.investment_track || "—"], ["סטטוס", p.status || "—"],
      ["הצטרפות", p.join_year ? `${String(p.join_month || "").padStart(2, "0")}/${p.join_year}` : "—"],
      ...p.coverages.map((c) => [`כיסוי: ${c.coverage_type}`, money(c.amount)]),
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
