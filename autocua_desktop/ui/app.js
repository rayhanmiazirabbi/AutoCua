"use strict";
// The page. It draws what api.state() says every two seconds, and only the parts whose facts changed. Everything that is
// shown goes in as text, never as HTML: names of programs, clients and tasks come from outside.

const $ = id => document.getElementById(id);
function h(tag, given, ...inside) {
  const [name, ...classes] = tag.split(".");
  const made = document.createElement(name);
  if (classes.length) made.className = classes.join(" ");
  if (given != null && (typeof given !== "object" || given instanceof Node || Array.isArray(given))) { inside.unshift(given); given = null; }
  for (const [key, value] of Object.entries(given || {})) {
    if (value == null || value === false) continue;
    if (key.startsWith("on")) made.addEventListener(key.slice(2), value);
    else if (key === "class") made.className += " " + value;
    else if (key === "value") made.value = value;
    else made.setAttribute(key, value === true ? "" : value);
  }
  made.append(...inside.flat(9).filter(x => x != null && x !== false).map(x => x instanceof Node ? x : String(x)));
  return made;
}

// ---- talking to the app

let S = { ready: false };           // what is so now
const bridge = new Promise(ready => window.pywebview?.api ? ready() : addEventListener("pywebviewready", ready));
async function ask(name, ...given) {
  await bridge;
  const told = await window.pywebview.api[name](...given);
  if (!told.ok) throw new Error(told.error);
  return told;
}
function toast(text, bad) {
  const one = h("div", { class: bad ? "bad" : "" }, text);
  $("toasts").append(one);
  setTimeout(() => one.remove(), bad ? 9000 : 3500);
}
const complain = e => toast(e.message || String(e), true);

/** A button that shows it is busy until its work is done, and says what went wrong. */
function btn(text, work, kind = "", given = {}) {
  const made = h("button.btn", { type: "button", class: kind, "data-k": text, ...given, onclick: async () => {
    if (made.getAttribute("aria-busy")) return;
    made.setAttribute("aria-busy", "true"); made.disabled = true;
    try { await work(made); } catch (e) { complain(e); } finally { made.removeAttribute("aria-busy"); made.disabled = !!given.disabled; }
    refresh();
  } }, text);
  return made;
}
const toggle = (label, on, work) => h("button.switch", { type: "button", role: "switch", "aria-label": label, "aria-checked": String(!!on), "data-k": label,
  onclick: async e => {
    const me = e.currentTarget, now = me.getAttribute("aria-checked") !== "true";
    me.setAttribute("aria-checked", String(now));
    try { await work(now); } catch (x) { me.setAttribute("aria-checked", String(!now)); complain(x); }
    refresh();
  } });
const pick = (label, choices, now, work) => h("div.pick", { role: "group", "aria-label": label }, choices.map(([value, text]) =>
  h("button", { type: "button", "aria-pressed": String(value === now), class: value, "data-k": label + value, onclick: async e => {
    const before = [...e.currentTarget.parentNode.children], was = before.find(b => b.ariaPressed === "true"), me = e.currentTarget;
    before.forEach(b => b.ariaPressed = String(b === me));
    try { await work(value); } catch (x) { before.forEach(b => b.ariaPressed = String(b === was)); complain(x); }
    refresh();
  } }, text)));
const row = (title, hint, ...controls) => h("div.row", h("div.grow", h("b", title), hint && h("div.hint", hint)), ...controls);
const tag = (text, kind = "", dot = false) => h("span.tag", { class: kind }, dot && h("span.dot", { class: kind }), text);
const copyable = (text, what = "Copied") => h("div.copy", h("code", { title: text }, text), btn("Copy", async () => { await ask("copy", text); toast(what); }));
const card = (title, hint, ...inside) => h("section.card", title && h("h2", title), hint && h("p.hint", hint), ...inside);
const head = (title, hint, ...controls) => h("div.head", h("div", h("h1", title), hint && h("p", hint)), h("div.actions", ...controls));

/** A part that is drawn again when what `facts` gives has changed. The keyboard's place in it is kept. */
let parts = [];
function live(facts, draw) {
  const box = h("div");
  box.follow = () => {
    const key = JSON.stringify(facts() ?? null);
    if (key === box.key) return;
    box.key = key;
    const focus = box.contains(document.activeElement) ? document.activeElement.dataset.k : null;
    box.replaceChildren(...[draw()].flat(9).filter(x => x != null && x !== false));
    if (focus) box.querySelector(`[data-k="${CSS.escape(focus)}"]`)?.focus();
  };
  box.follow();
  parts.push(box);
  return box;
}

function dialog(wide, ...inside) {
  const d = $("dialog");
  d.className = wide ? "wide" : "";
  d.replaceChildren(...inside.flat(9).filter(Boolean));
  if (!d.open) d.showModal();
  return new Promise(done => d.addEventListener("close", () => done(d.returnValue), { once: true }));
}
const shut = (said = "") => $("dialog").close(said);
async function sure(title, text, yes, kind = "danger") {
  $("dialog").returnValue = "";
  return await dialog(false, h("h2", title), h("p", text), h("div.actions",
    h("button.btn", { type: "button", onclick: () => shut(""), autofocus: true }, "Cancel"), h("button.btn", { type: "button", class: kind, onclick: () => shut("yes") }, yes))) === "yes";
}

// ---- how things are said

const clock = at => new Date(at * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", hourCycle: "h23" });
const day = at => new Date(at * 1000).toLocaleDateString([], { day: "numeric", month: "short", year: "numeric" });
function span(seconds) {
  const s = Math.max(0, Math.round(seconds));
  if (s < 60) return `${s} s`;
  if (s < 3600) return `${Math.floor(s / 60)} min`;
  if (s < 86400) return `${Math.floor(s / 3600)} h ${Math.floor(s % 3600 / 60)} min`;
  return `${Math.floor(s / 86400)} d ${Math.floor(s % 86400 / 3600)} h`;
}
const ago = at => Date.now() / 1000 - at < 45 ? "just now" : span(Date.now() / 1000 - at) + " ago";
const program = path => String(path || "").split("\\").pop();
const many = (n, one, more = one + "s") => `${n.toLocaleString()} ${n === 1 ? one : more}`;
const STATUS = { success: ["Done", "live"], error: ["Failed", "bad"], refused: ["Refused", "warn"], stopped: ["Stopped", "warn"], timeout: ["Timed out", "warn"], running: ["Running", "live"], ended: ["Ended", ""], "stopped by the user": ["Stopped", "warn"] };
const status = s => tag(...(STATUS[s] || [s, ""]));
const SERVER = { on: ["Running", "live"], off: ["Off", ""], starting: ["Starting", "warn"], busy: ["Not answering", "warn"], taken: ["Port in use", "bad"] };
const TUNNEL = { on: ["On", "live"], off: ["Off", ""], starting: ["Connecting", "warn"] };
const on = () => S.server?.state === "on";
const going = () => (S.control?.runs || []).filter(r => r.status === "running");

// ---- acts that more than one page has

async function stopServer(restart) {
  const runs = going().length, screen = screens().some(x => x.pid === S.control?.pid);
  const lost = [runs && many(runs, "agent run") + " will end", screen && "the Agent Screen and the apps on it will close"].filter(Boolean).join(", and ");
  if (lost && !await sure(restart ? "Restart the server?" : "Stop the server?", lost[0].toUpperCase() + lost.slice(1) + ".", restart ? "Restart" : "Stop")) return;
  await ask(restart ? "server_restart" : "server_stop");
  toast(restart ? "The server is running again" : "The server has stopped");
}
const startServer = async () => { const told = await ask("server_start"); toast(told.note || "The server is running", !!told.note); };
const serverButtons = () => on() ? [btn("Restart", () => stopServer(true)), btn("Stop server", () => stopServer(false), "danger")]
  : [btn("Start server", startServer, "main", { disabled: S.server?.state === "taken" })];
const tunnelButton = () => S.tunnel?.state === "off" ? btn("Start tunnel", async () => { await ask("tunnel_start"); toast("The server has a public address"); }, "main", { disabled: !on() })
  : btn("Stop tunnel", async () => { if (await sure("Stop the tunnel?", "Clients that use the public address lose their connection.", "Stop tunnel")) await ask("tunnel_stop"); }, "danger");
const older = () => on() && S.server.older && h("p.hint", S.server.older);

// ---- the pages

const PAGES = {
  overview: { name: "Overview", draw: overview, dot: () => null },
  server: { name: "MCP server", draw: server, dot: () => SERVER[S.server?.state]?.[1] },
  tunnel: { name: "Public address", draw: tunnel, dot: () => TUNNEL[S.tunnel?.state]?.[1] },
  tokens: { name: "Tokens", draw: tokensPage },
  connect: { name: "Connect a client", draw: connectPage, gap: true },
  screen: { name: "Agent Screen", draw: screen, dot: () => screens().some(x => x.turn === "user") ? "warn" : screens().length ? "live" : null },
  voice: { name: "Voice", draw: voice, dot: () => S.voice?.state === "on" ? "live" : null },
  runs: { name: "Runs", draw: runs, dot: () => going().length ? "live" : null },
  activity: { name: "Activity", draw: activity },
  rules: { name: "Rules", draw: rules, gap: true },
  keys: { name: "Model keys", draw: keys },
  logs: { name: "Logs", draw: logs },
  settings: { name: "Settings", draw: settings },
};
let page = "overview", leave = [], around = [];

function go(name) {
  leave.forEach(f => f()); leave = []; parts = [];
  page = name;
  const root = $("page");
  root.replaceChildren();
  root.append(...[PAGES[name].draw()].flat(9).filter(Boolean));
  root.classList.toggle("wide", name === "screen");
  root.scrollTop = 0;
  for (const b of $("nav").querySelectorAll("button")) b.dataset.page === name ? b.setAttribute("aria-current", "page") : b.removeAttribute("aria-current");
  around.forEach(part => part.follow());
}
/** Repeat something as long as this page is open. */
function every(ms, work) {
  let over = false;
  leave.push(() => over = true);
  (async () => { while (!over) { try { await work(() => over); } catch (e) { if (!over) console.warn(e); } await new Promise(r => setTimeout(r, ms)); } })();
}

function overview() {
  const link = (to, kind, title, text) => h("button", { type: "button", class: kind, onclick: () => go(to), "data-k": to }, h("span.wire"), h("h3", title), h("p", { title: text }, text));
  const chart = h("div", h("div.empty", "Reading the action log")), callers = h("div"), latest = h("div");
  let seen = "";
  every(5000, async over => {
    const [told, last] = await Promise.all([ask("hours"), ask("activity", "", "", "", null)]);
    const key = JSON.stringify([told, last.actions[0]]);
    if (over() || key === seen) return;
    seen = key;
    chart.replaceChildren(...calls(told.hours));
    callers.replaceChildren(...(told.callers.length ? told.callers.map(c => row(c.name, ago(c.at), h("span.num.hint", many(c.calls, "call")))) : [h("p.empty", "No client has called in 24 hours")]));
    latest.replaceChildren(actionTable(last.actions.slice(0, 8)));
  });
  return [
    head("Overview", "What an AI client reaches on this computer, and how.", live(() => [S.server?.state], serverButtons)),
    live(() => [S.server?.state, S.server?.auth, S.tunnel, S.safety?.stopped, screens().length, going().length, S.url], () => {
      const s = S.server?.state, open = screens().length;
      return h("div.path", { role: "group", "aria-label": "The way of a request" },
        link("tunnel", TUNNEL[S.tunnel?.state]?.[1], "Public address", S.tunnel?.url ? S.tunnel.url.replace("https://", "") : S.tunnel?.state === "starting" ? "Connecting" : "Off: only this computer"),
        link("tokens", !on() ? "" : S.server.auth ? "live" : "bad", "Token check", !on() ? "Waits for the server" : S.server.auth ? "Only with a token" : "Open to everyone"),
        link("server", SERVER[s]?.[1], "MCP server", s === "on" ? S.url.replace("http://", "").replace("/mcp", "") : SERVER[s]?.[0] || "Looking"),
        link("screen", S.safety?.stopped ? "bad" : on() ? "live" : "", "This computer", S.safety?.stopped ? "Agents are stopped" : going().length ? many(going().length, "agent run") + " going" : open ? (open > 1 ? many(open, "Agent Screen") + " are open" : "Agent Screen is open") : "Agents may act"));
    }),
    h("div.two", card("Calls in the last 24 hours", null, chart), card("Clients", null, callers)),
    card("Latest actions", null, latest, h("div.actions", btn("Show all", () => go("activity"), "quiet"))),
  ];
}

function calls(hours) {
  const sum = key => hours.reduce((n, x) => n + x[key], 0), most = Math.max(1, ...hours.map(x => x.calls));
  let tip = null;
  const hide = () => { tip?.remove(); tip = null; };
  leave.push(hide);
  const show = (e, x) => {
    hide();
    tip = h("div.tip", `${clock(x.at)} to ${clock(x.at + 3600)}`, h("br"), many(x.calls, "call"), x.failed ? `, ${x.failed} failed` : "", x.refused ? `, ${x.refused} refused` : "");
    document.body.append(tip);
    const box = e.currentTarget.getBoundingClientRect();
    tip.style.left = Math.min(innerWidth - tip.offsetWidth - 8, Math.max(8, box.left + box.width / 2 - tip.offsetWidth / 2)) + "px";
    tip.style.top = box.top - tip.offsetHeight - 6 + "px";
  };
  return [
    h("div.sum", h("div", h("strong.num", sum("calls").toLocaleString()), "calls"), h("div", h("strong.num", sum("failed").toLocaleString()), "failed"), h("div", h("strong.num", sum("refused").toLocaleString()), "refused")),
    h("div.bars", { role: "img", "aria-label": `Calls by hour. The most in one hour: ${most}.` }, hours.map(x => {
      const bar = h("i"); bar.style.height = x.calls ? Math.max(3, x.calls / most * 100) + "%" : "0";
      return h("div", { onmouseenter: e => show(e, x), onmouseleave: hide }, bar);
    })),
    h("div.axis", h("span", clock(hours[0].at)), h("span", clock(hours[12].at)), h("span", "Now")),
  ];
}

function actionTable(actions) {
  if (!actions.length) return h("p.empty", "Nothing here yet");
  const today = new Date().toLocaleDateString("sv");
  const cols = h("colgroup", ["86px", "24%", "22%", "", "88px", "68px"].map(w => { const c = h("col"); if (w) c.style.width = w; return c; }));
  return h("table", cols, h("thead", h("tr", ["Time", "Tool", "Program", "Client", "Result", "Took"].map(t => h("th", { scope: "col" }, t)))), h("tbody", actions.map(a => {
    const more = () => {
      if (line.nextSibling?.classList.contains("more")) return line.nextSibling.remove();
      const facts = [a.error && `Error: ${a.error}`, a.app && `Program: ${a.app}`, a.verification && `Check: ${a.verification}`, a.arguments && JSON.stringify(a.arguments, null, 1), `At: ${a.at}`].filter(Boolean);
      line.after(h("tr.more", h("td.wrap", { colspan: 6 }, h("pre", facts.join("\n")))));
    };
    const line = h("tr.open", { tabindex: 0, title: "Show more", onclick: more, onkeydown: e => { if (e.key === "Enter") more(); } },
      h("td.num", a.at.startsWith(today) ? a.at.slice(11) : a.at.slice(5, 16)), h("td", a.tool + (a.action ? ` (${a.action.replaceAll("_", " ")})` : "")), h("td", program(a.app)), h("td", a.caller || ""), h("td", status(a.status)), h("td.num", a.ms == null ? "" : a.ms < 1000 ? `${Math.round(a.ms)} ms` : `${(a.ms / 1000).toFixed(1)} s`));
    return line;
  })));
}

function server() {
  const list = h("div"), find = h("input", { type: "text", placeholder: "Find a tool", "aria-label": "Find a tool", oninput: () => drawTools() });
  let tools = null;
  const drawTools = () => {
    const want = find.value.trim().toLowerCase(), found = (tools || []).filter(t => (t.name + " " + t.about).toLowerCase().includes(want));
    list.replaceChildren(...(tools ? found.length ? found.map(t => h("details.tool", h("summary", t.name), h("p", t.about), t.takes.length ? h("p", "Takes: ", h("code", t.takes.join(", "))) : null)) : [h("p.empty", "No tool has that in its name or description")] : [h("p.empty", "Start the server to see its tools")]));
  };
  const load = async again => { if (on()) { tools = (await ask("tools", !!again)).tools; } drawTools(); };
  const setting = name => S.server_settings?.[name];
  const set = (name, value) => ask("set_server", name, value);
  const port = h("input", { type: "number", min: 1024, max: 65535, value: setting("AUTOCUA_MCP_PORT") || "", "aria-label": "Port" }); port.style.width = "96px";
  return [
    head("MCP server", "Gives AI clients the tools to use this computer.", live(() => [S.server?.state], serverButtons)),
    card(null, null, live(() => { const s = S.server || {}; return [s.state, s.pid, s.older, s.by, s.folder, Math.round((s.memory || 0) / 1e6), s.cpu, Math.floor((S.at - s.started) / 30), S.control?.refused]; }, () => {
      const s = S.server || {}, [text, kind] = SERVER[s.state] || ["Looking", ""];
      const elsewhere = s.folder && S.home && s.folder.toLowerCase().replace(/\\$/, "") !== S.home.toLowerCase();
      return [h("div.row", h("div.grow", tag(text, kind, true)), s.started && h("span.hint.num", `Up ${span(S.at - s.started)}`), s.memory && h("span.hint.num", `${Math.round(s.memory / 1e6)} MB`), s.cpu != null && h("span.hint.num", `${s.cpu}% CPU`)),
        s.state === "taken" && h("p.hint", `Another program, ${s.by} (process ${s.pid}), uses this port. Choose another port below.`),
        s.state === "busy" && h("p.hint", "Its process is there but does not answer. If that lasts, stop it and start it again."),
        elsewhere && h("p.hint", `This server was started from ${s.folder}, not from this app's folder ${S.home}. Tokens and settings here may not be its own.`),
        older(), S.control?.refused ? h("p.hint", `${many(S.control.refused, "request")} without a valid token since it started, the last ${ago(S.control.refused_at)}.`) : null];
    }), row("Local address", null, copyable(S.url || "")), row("Test", "Asks for the tools as a client does", btn("Test local address", async () => { const t = await ask("test", false); toast(`It works: ${t.tools} tools in ${t.ms} ms`); }))),
    card("Settings", "They are kept in .env and count with the server's next start.",
      row("Port", "Clients need the new address after a change. The server must be off.", port, btn("Save", async () => { await set("AUTOCUA_MCP_PORT", port.value); toast("Saved"); })),
      live(() => S.server_settings, () => [
        row("Who can reach it", "This computer is right for almost everyone: the tunnel works with it.", pick("Who can reach it", [["127.0.0.1", "This computer"], ["0.0.0.0", "Local network"]], setting("AUTOCUA_MCP_HOST"), async v => {
          if (v === "0.0.0.0" && !await sure("Open it to your network?", "Every device on your network could then send requests, without encryption. They still need a token.", "Open it")) throw new Error("Nothing was changed");
          await set("AUTOCUA_MCP_HOST", v); })),
        row("Fast file search", "Keeps an index of file names on this computer's drives", toggle("Fast file search", setting("AUTOCUA_FILE_INDEX") !== "0", v => set("AUTOCUA_FILE_INDEX", v ? "1" : "0"))),
        row("Keep sessions", "Only for clients that need a session kept between calls", toggle("Keep sessions", setting("AUTOCUA_MCP_STATEFUL") === "1", v => set("AUTOCUA_MCP_STATEFUL", v ? "1" : "0"))),
        row("Log", "How much the server writes down", pick("Log", [["ERROR", "Errors"], ["WARNING", "Warnings"], ["INFO", "Normal"], ["DEBUG", "Everything"]], setting("AUTOCUA_MCP_LOG_LEVEL"), v => set("AUTOCUA_MCP_LOG_LEVEL", v)))])),
    h("section.card", h("div.row", h("div.grow", h("h2", "Tools"), live(() => [S.server?.state, S.server?.pid], () => { load(true).catch(complain); return h("p.hint", "What a client can call. Rules decide what is allowed."); })), find), list),
  ];
}

function tunnel() {
  const domain = h("input", { type: "text", placeholder: "my-name.ngrok-free.app", value: S.settings?.domain || "", "aria-label": "Domain", spellcheck: "false" }); domain.style.width = "260px";
  const auth = h("input", { type: "password", placeholder: "Paste the authtoken", "aria-label": "ngrok authtoken", autocomplete: "off" }); auth.style.width = "260px";
  let programs = {};
  const about = live(() => [S.settings?.tunnel, programs], () => {
    const name = S.settings?.tunnel;
    return [
      row("Service", name === "ngrok" ? "Keeps one address when you give it a domain. Needs a free account." : "No account needed, but the address is new with each start.",
        pick("Service", [["ngrok", "ngrok"], ["cloudflared", "Cloudflare"]], name, v => ask("set", "tunnel", v))),
      programs[name] === false && row(`${name} is not installed`, "Install it, then come back here.", btn("Get it", () => ask("open", name))),
      name === "ngrok" && row("Domain", "Your fixed address, so that clients need no change after a restart", domain, btn("Save", async () => { await ask("set", "domain", domain.value); toast("Saved. It counts with the tunnel's next start."); }), btn("My domains", () => ask("open", "ngrok-domains"), "quiet")),
      name === "ngrok" && row("Authtoken", "Needed once. It goes to ngrok's own settings and is not kept here.", auth, btn("Save", async () => { await ask("authtoken", auth.value); auth.value = ""; toast("ngrok has it"); }), btn("Find it", () => ask("open", "ngrok-token"), "quiet")),
    ];
  });
  ask("tunnel_programs").then(t => { programs = t.found; about.follow(); }).catch(complain);
  return [
    head("Public address", "A tunnel lets clients outside this computer, such as claude.ai, reach the server.", live(() => [S.tunnel?.state, S.server?.state], tunnelButton)),
    card(null, null, live(() => [S.tunnel?.state, S.public, S.tunnel?.provider, S.server?.state, Math.floor((S.at - S.tunnel?.started) / 30)], () => {
      const t = S.tunnel || {}, [text, kind] = TUNNEL[t.state] || ["Looking", ""];
      return [h("div.row", h("div.grow", tag(text, kind, true)), t.provider && h("span.hint", t.provider), t.started && h("span.hint.num", `Up ${span(S.at - t.started)}`)),
        S.public && row("Address for clients", null, copyable(S.public)),
        t.state === "on" && row("Test", "Goes out to the internet and back in, with your main token", btn("Test public address", async () => { const r = await ask("test", true); toast(`It works: ${r.tools} tools in ${r.ms} ms`); })),
        t.state === "off" && !on() && h("p.hint", "Start the server first: the tunnel would lead nowhere."),
        t.state === "off" && on() && h("p.hint", "Off. Only programs on this computer reach the server.")];
    })),
    card("How it is made", null, about),
    card("Keeping it up", null, live(() => S.settings, () => [
      row("Start it with the server", null, toggle("Start the tunnel with the server", S.settings?.tunnel_with_server, v => ask("set", "tunnel_with_server", v))),
      row("Start it again when it ends by itself", "Only a tunnel that was started here", toggle("Keep the tunnel up", S.settings?.keep_tunnel, v => ask("set", "keep_tunnel", v)))])),
  ];
}

function tokensPage() {
  const list = h("div");
  const load = async () => {
    const { tokens } = await ask("token_list");
    list.replaceChildren(...tokens.map(t => {
      const main = t.id === "main", used = t.last_used ? `Used ${ago(t.last_used)}, ${many(t.calls, "request")}` : "Never used";
      const facts = [t.hint && `ends in ${t.hint}`, t.created && `made ${day(t.created)}`, t.expires && !t.expired && `until ${day(t.expires)}`].filter(Boolean).join(", ");
      return h("div.row", h("div.grow", h("b", t.name), " ", t.expired && tag("Expired", "warn"), h("div.hint", [facts, used].filter(Boolean).join(". "))),
        main ? [btn("Copy", async () => { await ask("copy", (await ask("main_show")).token); toast("Main token copied"); }), btn("Show", showMain), btn("Replace", replaceMain, "danger")]
          : btn("Revoke", async () => { if (await sure(`Revoke ${t.name}?`, "Clients that use it are refused from now on. This cannot be undone.", "Revoke")) { await ask("token_revoke", t.id); await load(); toast("Revoked"); } }, "danger"));
    }));
  };
  const showMain = async () => { const { token } = await ask("main_show"); await dialog(false, h("h2", "Main token"), h("p", "Whoever has it can use this computer through the server."), copyable(token), h("div.actions", h("button.btn", { type: "button", onclick: () => shut() }, "Close"))); };
  const replaceMain = async () => {
    if (!await sure("Replace the main token?", "Every client that uses the main token stops working until you give it the new one. Named tokens are not affected.", "Replace")) return;
    const told = await ask("main_new"); await load();
    toast(told.restart ? "Replaced. Restart the server to make it count." : "Replaced. The old one no longer works.");
  };
  const make = async () => {
    const name = h("input", { type: "text", maxlength: 60, placeholder: "Claude on my laptop", autofocus: true }), days = h("select", [["", "Never"], ["1", "1 day"], ["7", "7 days"], ["30", "30 days"], ["90", "90 days"], ["365", "1 year"]].map(([v, t]) => h("option", { value: v }, t)));
    const create = btn("Create token", async () => {
      const told = await ask("token_create", name.value, days.value ? Number(days.value) : null);
      await load();
      dialog(false, h("h2", told.row.name), h("p", "Copy it now. Only a fingerprint of it is kept, so it cannot be shown again."), copyable(told.token, "Token copied"), h("div.actions", h("button.btn.main", { type: "button", onclick: () => shut() }, "Done")));
    }, "main");
    name.addEventListener("keydown", e => { if (e.key === "Enter") create.click(); });
    dialog(false, h("h2", "New token"), h("label.field", h("span", "Name, to know it by later"), name), h("label.field", h("span", "Expires"), days), h("div.actions", h("button.btn", { type: "button", onclick: () => shut() }, "Cancel"), create));
  };
  every(15000, load);
  return [
    head("Tokens", "Give each client its own, so that you can revoke one without touching the others.", btn("New token", make, "main")),
    live(() => [on() && !!S.server.older], () => on() && S.server.older ? card("The running server knows only the main token", "It is an older version. Named tokens count once a newer one runs.") : null),
    card(null, null, list),
    card("What a token allows", null, h("p.hint", "Every token gives access to all tools, within your rules. There are no limited tokens: to hold agents back, use Rules.")),
  ];
}

function connectPage() {
  let isPublic = !!S.public, client = "claude-code", found = {};
  const box = h("div");
  const draw = () => {
    const one = found[client];
    box.replaceChildren(...[h("div.actions.tabs", pick("Client", Object.entries(found).map(([k, v]) => [k, v.name]), client, v => { client = v; draw(); })),
      one && h("p.hint", one.where), one && h("pre", one.text), one && h("div.actions", btn("Copy with main token", async () => { await ask("copy_snippet", client, isPublic); toast("Copied with your main token in it"); }, "main"), btn("Copy without token", async () => { await ask("copy", one.text); toast("Copied"); }))].filter(Boolean));
    box.querySelector("pre")?.style.setProperty("margin", "8px 0 14px");
  };
  const load = async () => { try { found = (await ask("snippets", isPublic)).snippets; draw(); } catch (e) { found = {}; box.replaceChildren(h("p.empty", e.message)); } };
  load();
  return [
    head("Connect a client", "Paste this into the program that should use this computer."),
    card(null, null, row("Where the client runs", "Outside this computer it needs the public address.", pick("Where the client runs", [["here", "On this computer"], ["away", "Elsewhere"]], isPublic ? "away" : "here", v => { isPublic = v === "away"; return load(); }))),
    h("section.card", box),
  ];
}

const TURN = { user: ["You have it", "warn"], taking: ["Handing over to you", "warn"], working: ["Agent is working", "live"], idle: ["Agent is not acting", ""] };
const screens = () => S.screens || [];
const calls_it = x => x.who || `Agent Screen ${screens().indexOf(x) + 1}`;
const turnOf = x => tag(...(TURN[x.turn] || [x.turn, ""]), true);
const mine = x => x?.turn === "user" && x.here;
let chosen = null, drawn = "";      // the Agent Screen that is open, by its process; what the page was drawn for
let wanted = null;                  // the one a click on a notice asked for, till it is on the list

/** Which view the page is to show: one screen, a grid of them, or that there is none. */
function screenView() {
  const all = screens();
  if (chosen && !all.some(x => x.pid === chosen)) { if (S.ready) chosen = null; }
  if (all.length === 1) chosen = all[0].pid;
  return JSON.stringify(chosen || all.map(x => x.pid));
}

function screen() {
  drawn = screenView();
  return chosen ? oneScreen(chosen) : screens().length ? allScreens() : noScreen();
}

const whenStarted = () => card("When an agent starts one", "Counts with the server's next start.", live(() => S.server_settings, () =>
  row("Tell me by", null, pick("Tell me by", [["", "A silent notice"], ["1", "Opening it here"], ["0", "Nothing"]], S.server_settings?.AUTOCUA_AGENT_SCREEN_VIEWER, v => ask("set_server", "AUTOCUA_AGENT_SCREEN_VIEWER", v)))));

function noScreen() {
  return [
    head("Agent Screen", "A desktop of the agents' own. What they do there does not touch your mouse, keyboard or windows.", live(() => [S.server?.state, S.server?.older], () =>
      btn("Start it", () => ask("screen_start"), "main", { disabled: !on() || !!S.server.older }))),
    h("div.screen", live(() => [S.ready, on(), S.server?.older], () => !S.ready ? "Looking" : !on() ? "The server is off" : S.server.older ? "Restart the server to use its Agent Screen here" : "No Agent Screen is open")),
    whenStarted(),
  ];
}

function allScreens() {
  const all = screens().map(x => x.pid), pictures = new Map(all.map(pid => [pid, h("img", { alt: "" })]));
  const now = pid => screens().find(x => x.pid === pid);
  for (const pid of all) every(1000, async over => {
    const { jpeg } = await ask("screen_small", pid, Math.round(420 * devicePixelRatio));
    if (!over() && jpeg) pictures.get(pid).src = "data:image/jpeg;base64," + jpeg;
  });
  return [
    head("Agent Screens", `${many(all.length, "screen")} at work. Open one to watch it closely or take it over.`),
    h("div.tiles", all.map(pid => h("button.tile", { type: "button", "data-k": "tile" + pid, onclick: () => { chosen = pid; go("screen"); } },
      h("span.screen", { style: `aspect-ratio:${now(pid).size.join("/")}` }, pictures.get(pid)),
      live(() => { const x = now(pid); return x && [x.who, x.purpose, x.doing, x.turn]; }, () => { const x = now(pid); return x && [h("span.name", h("b", calls_it(x)), turnOf(x)), h("span.hint", x.purpose || x.doing || "Nothing was said about what it is for")]; })))),
    whenStarted(),
  ];
}

function oneScreen(pid) {
  const now = () => screens().find(x => x.pid === pid), size = now()?.size || [16, 9];
  const picture = h("img", { alt: "What is on this Agent Screen now", draggable: "false" });
  const frame = h("div.screen.big", { style: `aspect-ratio:${size.join("/")};--shape:${size[0] / size[1]}`, role: "application", tabindex: "-1", "aria-label": "Agent Screen" }, "Looking");
  let seen = 0;
  every(5, async over => {
    const edge = Math.min(2560, Math.max(640, Math.ceil(frame.clientWidth * devicePixelRatio / 160) * 160));
    const told = await ask("screen_film", pid, edge, seen).catch(() => ({ hidden: true }));
    if (over()) return;
    if (told.hidden) return new Promise(r => setTimeout(r, 700));
    seen = told.seen;
    if (!told.jpeg) return;
    picture.src = "data:image/jpeg;base64," + told.jpeg;
    await picture.decode().catch(() => {});
    if (frame.firstChild !== picture) frame.replaceChildren(picture);
  });
  const send = hands(pid, frame, picture, () => mine(now()));
  const give = async () => { await ask("screen_give"); toast("Handed back. The agent goes on."); };
  frame.give = () => give().catch(complain).finally(refresh);
  const take = async () => { await ask("screen_take", pid); frame.focus(); };
  const whole = async () => {
    if (await sure("Take the whole screen?", "Your own screen changes to this Agent Screen, on all monitors, with your real mouse and keyboard. Click the white button at the bottom there to come back.", "Take it", "main")) await ask("screen_whole", pid);
  };
  const close = async () => { if (await sure("Close this Agent Screen?", "The apps on it end, and unsaved work in them is lost.", "Close it")) { await ask("screen_close", pid); toast("The Agent Screen is closed"); } };
  return [
    live(() => { const x = now(); return x && [x.who, x.purpose, x.turn, x.here, screens().length]; }, () => {
      const x = now();
      if (!x) return null;
      const free = x.turn === "working" || x.turn === "idle";
      return head(calls_it(x), x.purpose || "A desktop of the agent's own. What it does there does not touch your mouse, keyboard or windows.",
        screens().length > 1 && btn("All screens", () => { chosen = null; go("screen"); }),
        mine(x) ? btn("Hand back", give, "main") : btn("Take over", take, "main", { disabled: !free }),
        btn("Whole screen", whole, "", { disabled: !free && !mine(x) }), btn("Close it", close, "danger", { disabled: !free && !mine(x) }));
    }),
    frame,
    live(() => { const x = now(); return x && [x.turn, x.here, x.windows]; }, () => {
      const x = now(), has = mine(x);
      frame.classList.toggle("mine", !!has);
      frame.setAttribute("tabindex", has ? "0" : "-1");
      return x && h("div.windows", { role: "group", "aria-label": "Open windows" }, x.windows.map(w => h("button", { type: "button", "aria-pressed": String(w.front), class: w.minimized ? "small" : "", disabled: !has, title: has ? w.title : "Take over to change windows",
        "data-k": "w" + w.id, onclick: () => { send({ do: "bring", id: w.id }); frame.focus(); } }, w.title)),
        h("span.hint", has ? "Click, drag, scroll and type on the picture. Ctrl+Alt+Backspace hands it back." : x.windows.length ? "" : "No window is open there"));
    }),
    live(() => { const x = now(); return x && [x.turn, x.doing, x.opened, Math.floor((x.quiet || 0) / 15)]; }, () => {
      const x = now();
      return x && card(null, null, row("Agent", null, turnOf(x)), row("Doing", null, h("span.hint", (x.doing || "Nothing") + (x.quiet > 60 ? `, ${span(x.quiet)} ago` : ""))), row("Open apps", null, h("span.hint", x.opened.join(", ") || "None")));
    }),
    whenStarted(),
  ];
}

/** The user's mouse and keyboard over the picture, sent on while they have the screen. Gives what sends one more thing. */
function hands(pid, frame, picture, may) {
  let queue = [], sending = false, press = null;
  async function flush() {
    if (sending) return;
    sending = true;
    try {
      while (queue.length) for (const why of new Set((await ask("screen_act", pid, queue.splice(0))).failed)) toast(why, true);
    } catch (e) { queue = []; complain(e); } finally { sending = false; }
  }
  function send(event) {              // what waits is put together, so that a slow app is not run after
    const last = queue[queue.length - 1];
    if (event.do === "move" && last?.do === "move") queue[queue.length - 1] = event;
    else if (event.do === "wheel" && last?.do === "wheel") { last.dy += event.dy; last.dx += event.dx; }
    else if (event.do === "text" && last?.do === "text") last.text += event.text;
    else queue.push(event);
    flush();
  }
  const at = e => { const box = picture.getBoundingClientRect(); return { x: (e.clientX - box.left) / box.width, y: (e.clientY - box.top) / box.height, shift: e.shiftKey, ctrl: e.ctrlKey }; };
  const listen = (to, name, work, more) => { to.addEventListener(name, work, more); leave.push(() => to.removeEventListener(name, work, more)); };
  listen(frame, "mousedown", e => {
    if (!may() || !picture.isConnected || (e.button !== 0 && e.button !== 2)) return;
    e.preventDefault();
    frame.focus({ preventScroll: true });
    press = { at: at(e), from: [e.clientX, e.clientY], button: e.button, count: e.detail % 2 ? 1 : 2, drags: false };
  });
  listen(window, "mousemove", e => {
    if (!press || press.button !== 0) return;
    if (!press.drags && Math.hypot(e.clientX - press.from[0], e.clientY - press.from[1]) > 4) { press.drags = true; send({ do: "down", ...press.at }); }
    if (press.drags) send({ do: "move", ...at(e) });
  });
  listen(window, "mouseup", e => {
    if (!press || e.button !== press.button) return;
    const { drags, at: place, button, count } = press;
    press = null;
    send(drags ? { do: "up", ...at(e) } : { do: "click", ...place, button, count });
  });
  listen(frame, "contextmenu", e => { if (may()) e.preventDefault(); });
  listen(frame, "wheel", e => {
    if (!may()) return;
    e.preventDefault();
    const unit = e.deltaMode ? 40 : 1.2;    // a notch is 100 pixels or 3 lines here, and 120 there
    send({ do: "wheel", ...at(e), dy: Math.round(e.deltaY * unit), dx: Math.round(e.deltaX * unit) });
  }, { passive: false });
  listen(frame, "keydown", e => {
    if (!may() || e.isComposing || e.metaKey || /^(Shift|Control|Alt|AltGraph|Meta|CapsLock|NumLock|ScrollLock|Dead|Process|Unidentified)$/.test(e.key)) return;
    e.preventDefault();
    if (e.ctrlKey && e.altKey && e.key === "Backspace") return frame.give();
    if (e.repeat && queue.length > 3) return;
    const types = [...e.key].length === 1;
    if (types && ((!e.ctrlKey && !e.altKey) || e.getModifierState("AltGraph"))) return send({ do: "text", text: e.key });
    const plain = /^(?:Key|Digit)(.)$/.exec(e.code)?.[1] || { " ": "space", "+": "plus", ContextMenu: "menu" }[e.key] || e.key;
    send({ do: "key", key: [e.ctrlKey && "ctrl", e.altKey && "alt", e.shiftKey && "shift", plain.toLowerCase()].filter(Boolean).join("+") });
  });
  return send;
}

function runs() {
  const list = h("div", h("p.empty", "Looking"));
  let seen = "";
  const log = async r => {
    const text = h("pre", "Reading"), read = async () => { const told = await ask("run_log", r.job_id, r.kind), end = text.scrollHeight - text.scrollTop - text.clientHeight < 30; text.textContent = told.text || "It wrote nothing."; if (end) text.scrollTop = text.scrollHeight; };
    const timer = r.status === "running" && setInterval(() => read().catch(() => {}), 1500);
    const done = dialog(true, h("h2", r.kind === "agent" ? r.mode || "Agent run" : "Command"), h("p", r.task), text, h("div.actions", h("button.btn", { type: "button", onclick: () => shut() }, "Close")));
    read().catch(complain);
    await done; clearInterval(timer);
  };
  every(2000, async over => {
    const told = (await ask("runs")).runs, key = JSON.stringify(told.map(r => [r.job_id, r.status, r.status === "running" && Math.floor(r.elapsed_seconds / 5)]));
    if (over() || key === seen) return;
    seen = key;
    list.replaceChildren(...(told.length ? told.map(r => h("div.row", h("div.grow", h("b", r.task || "Without a task"), h("div.hint", [r.kind === "agent" ? r.mode : "Command", r.model, r.began && `${day(r.began)}, ${clock(r.began)}`, r.elapsed_seconds != null && `took ${span(r.elapsed_seconds)}`].filter(Boolean).join(" · "))),
      status(r.status), btn("Log", () => log(r)), r.status === "running" && btn("Stop", async () => { if (await sure("Stop it?", r.task, "Stop")) await ask("run_stop", r.job_id, r.kind); }, "danger"))) : [h("p.empty", "No agent run or long command yet. Clients start them with agent_run_start and shell_job_start.")]));
  });
  return [head("Runs", "Agents that work by themselves, and commands that take long."), live(() => [on() && !!S.server.older], () => on() && S.server.older ? h("p.hint", "The running server is an older version: only finished runs are shown.") : null), card(null, null, list)];
}

function activity() {
  const list = h("div"), tool = h("input", { type: "text", placeholder: "Tool, exact name" }), app = h("input", { type: "text", placeholder: "Program, part of its name" });
  let result = "", minutes = "1440", timer;
  const load = async () => list.replaceChildren(actionTable((await ask("activity", tool.value.trim(), app.value.trim(), result, minutes ? Number(minutes) : null)).actions));
  for (const field of [tool, app]) { field.setAttribute("aria-label", field.placeholder); field.addEventListener("input", () => { clearTimeout(timer); timer = setTimeout(() => load().catch(complain), 250); }); }
  load().catch(complain);
  return [
    head("Activity", "What agents did here in the last 30 days. What they typed is never kept.", btn("Refresh", load)),
    h("div.actions.tabs", pick("Since", [["60", "Hour"], ["1440", "Day"], ["10080", "Week"], ["", "All"]], minutes, v => { minutes = v; return load(); }), pick("Result", [["", "All"], ["error", "Failed"], ["refused", "Refused"]], result, v => { result = v; return load(); }), tool, app),
    card(null, null, list, h("p.hint", "Up to 300 actions. Click one for its details.")),
  ];
}

const ANSWERS = [["allow", "Allow"], ["ask", "Ask me"], ["block", "Block"]];
function rules() {
  const box = h("div");
  const ABOUT = { shell: ["Commands", "PowerShell, and starting programs that run commands"], adb: ["Android", "Phones and emulators by adb"], browser: ["Browser", "Chrome tools"], agent_run: ["Agent runs", "Starting an agent that works by itself"], files: ["Changing files", "Writing, moving and deleting. Reading is always allowed"], clipboard: ["Clipboard", "Reading it, and putting something on it"], print: ["Printing", "Sending files to a printer"] };
  const set = async (...given) => draw(await ask("rule_set", ...given));
  const name = h("input", { type: "text", list: "programs", placeholder: "notepad.exe", "aria-label": "Program", spellcheck: "false" }), names = h("datalist", { id: "programs" });
  name.style.flex = "1";
  ask("programs").then(t => names.append(...t.programs.map(p => h("option", { value: p })))).catch(() => {});
  const add = async answer => { await set("apps", name.value, answer); name.value = ""; };
  const draw = told => {
    if (told.bad) return box.replaceChildren(card("The rules file has a mistake in it, so everything is blocked", told.bad, h("div.actions", btn("Open the file", () => ask("open", "rules"), "main"), btn("Look again", load))));
    const r = told.rules, apps = Object.entries(r.apps);
    box.replaceChildren(
      card("Kinds of tools", null, told.names.map(n => row((ABOUT[n] || [n])[0], (ABOUT[n] || [])[1], pick(n, ANSWERS, r.tools[n], v => set("tools", n, v))))),
      card("Programs", null, row("Programs without a rule of their own", "Block here, and allow below, to let agents use only some programs", pick("Default", ANSWERS, r.default, v => set("default", "", v))),
        apps.map(([n, answer]) => row(program(n), n.includes("\\") ? n : null, pick(n, ANSWERS, answer, v => set("apps", n, v)), btn("Remove", () => set("apps", n, null), "quiet"))),
        h("div.row", name, names, btn("Choose", async () => { const { path } = await ask("pick_program"); if (path) name.value = path; }, "quiet"), btn("Block it", () => add("block")), btn("Ask me", () => add("ask")), btn("Allow it", () => add("allow")))),
      card("Windows", null, row("Windows' administrator prompt", "Whether an agent may say yes to it. Leave this to yourself.", pick("Administrator prompt", [["allow", "Allow"], ["block", "Leave it to me"]], r.uac, async v => {
        if (v === "allow" && !await sure("Let agents approve administrator prompts?", "An agent that errs, or was talked into something, could then change anything on this computer.", "Allow")) throw new Error("Nothing was changed");
        await set("uac", "", v); }))));
  };
  const load = async () => draw(await ask("rules"));
  load().catch(complain);
  return [head("Rules", "What agents may do. Changes count at once.", btn("Open the file", () => ask("open", "rules"), "quiet")), box,
    h("p.hint", "Rules hold back an agent that errs. They are no sandbox: with commands allowed, a command can do whatever you can. Ask me shows a question for 45 seconds, and no answer means no.")];
}

const PROVIDERS = { anthropic: "Anthropic", cerebras: "Cerebras", google: "Google Gemini", groq: "Groq", hcompany: "H Company", openai: "OpenAI", openrouter: "OpenRouter", perplexity: "Perplexity", requesty: "Requesty", together: "Together AI", aws: "AWS Bedrock", ollama: "Ollama address" };
function keys() {
  const box = h("div"), NAMES = PROVIDERS;
  const OTHER = { AWS_BEDROCK_REGION: "Bedrock region", VERTEX_PROJECT_ID: "Vertex project", VERTEX_LOCATION: "Vertex location", OLLAMA_API_KEY: "Ollama key", SPECSTREAM_API_KEY: "SpecStream search", SOFYA_API_KEY: "Sofya search", TELEGRAM_BOT_TOKEN: "Telegram bot", IOS_BUNDLE_ID_PREFIX: "iPhone bundle prefix" };
  const edit = k => {
    const title = NAMES[k.provider] || OTHER[k.name] || k.name, field = h("input", { type: k.secret ? "password" : "text", autocomplete: "off", spellcheck: "false", autofocus: true, value: k.secret ? "" : k.shown });
    const save = btn("Save", async () => { if (!field.value.trim()) throw new Error("Enter a value first."); await ask("key_set", k.name, field.value); shut(); await load(); toast("Saved"); }, "main");
    field.addEventListener("keydown", e => { if (e.key === "Enter") save.click(); });
    dialog(false, h("h2", title), h("p", `Kept in .env on this computer as ${k.name}.`), h("label.field", h("span", k.secret ? "Key" : "Value"), field), h("div.actions", h("button.btn", { type: "button", onclick: () => shut() }, "Cancel"), save));
  };
  const line = k => { const title = NAMES[k.provider] || OTHER[k.name] || k.name;
    return row(title, k.set ? k.secret ? `Set${k.shown ? `, ends in ${k.shown}` : ""}` : k.shown : "Not set", k.set && btn("Remove", async () => { if (await sure(`Remove ${title}?`, "It is deleted from .env and cannot be brought back from here.", "Remove")) { await ask("key_set", k.name, ""); await load(); } }, "quiet"), btn(k.set ? "Change" : "Add", () => edit(k))); };
  const load = async () => { const all = (await ask("keys")).keys; box.replaceChildren(card("Model providers", null, all.filter(k => k.provider).map(line)), card("Other", null, all.filter(k => !k.provider).map(line))); };
  load().catch(complain);
  return [head("Model keys", "Only for agents that run by themselves on this computer. Clients like Claude bring their own model."), box];
}

function voice() {
  const v = () => S.voice || {}, set = (name, value) => ask("voice_set", name, value), given = name => v().settings?.[name], busy = () => v().work?.state === "going";
  let mics = null, models = {};
  const mic = h("select", { "aria-label": "Microphone", "data-k": "Microphone", onchange: async () => { try { await set("mic", mic.value); toast("Voice uses this microphone now"); } catch (e) { complain(e); } drawMics(); refresh(); } });
  const drawMics = () => {
    const now = given("mic") || "", names = (mics || []).map(m => m.name), usual = mics?.find(m => m.default);
    mic.replaceChildren(h("option", { value: "" }, "Windows' default" + (usual ? `: ${usual.name}` : "")), ...names.map(n => h("option", { value: n }, n)));
    if (now && !names.includes(now)) mic.append(h("option", { value: now }, `${now} (${mics ? "not connected" : "looking"})`));
    mic.value = now;
  };
  const loadMics = async () => { mics = (await ask("voice_mics")).mics; drawMics(); };
  const heard = h("div.hint", { role: "status" }, "Speak for three seconds, and see whether it hears you");
  const LEVEL = { silent: ["No sound. Is it plugged in, switched on and not muted?", "bad"], quiet: ["Very quiet. Speak nearer, or turn it up in Windows.", "warn"], loud: ["Too loud. Turn it down in Windows.", "warn"], good: ["It hears you well.", "live"] };
  const test = async () => { heard.replaceChildren("Speak now"); try { const t = await ask("voice_level"), [text, kind] = LEVEL[t.said]; heard.replaceChildren(tag(text, kind, true)); } catch (e) { heard.replaceChildren("It could not be tested"); throw e; } };

  const newShortcut = (which = "shortcut") => {
    let keys = "";
    const field = h("input", { type: "text", readonly: true, autofocus: true, placeholder: "Press the keys", "aria-label": "New shortcut" });
    field.addEventListener("keydown", e => {
      if (e.key === "Tab" || (e.key === "Escape" && !e.ctrlKey && !e.altKey)) return;
      e.preventDefault();
      const last = e.code === "Space" ? "Space" : /^Key[A-Z]$/.test(e.code) ? e.code[3] : /^Digit\d$/.test(e.code) ? e.code[5] : /^F\d+$/.test(e.code) ? e.code : "";
      const held = [e.ctrlKey && "Ctrl", e.altKey && "Alt", e.shiftKey && "Shift", e.metaKey && "Win"].filter(Boolean);
      keys = last ? [...held, last].join("+") : "";
      field.value = keys || [...held, ""].join("+");
    });
    dialog(false, h("h2", "New shortcut"), h("p", "Ctrl, Alt or Win, and then Space, a letter, a digit or an F key."), h("label.field", h("span", "Shortcut"), field),
      h("div.actions", h("button.btn", { type: "button", onclick: () => shut() }, "Cancel"), btn("Save", async () => {
        if (!keys) throw new Error("Press the keys first.");
        const told = await set(which, keys); shut();
        toast(told.taken ? `Another program uses ${keys} too. It does not get it while Voice is on.` : `${keys} is the shortcut now`, told.taken);
      }, "main")));
  };

  const enroll = async () => {
    const LAST = { nothing: "Nothing was heard. Read it once more.", short: "That was too short. Read it once more.", good: "Good. The next one:", odd: "Some sentences sounded unlike the others. Read these again." };
    const count = h("p", "Starting"), sentence = h("div.read", { "aria-live": "assertive" }), last = h("p.hint", { role: "status" });
    if (!await sure("Have Voice know you", "You read eight sentences aloud, in a quiet room and with the microphone you will use. Begin when a sentence is shown; the next one comes by itself. Only numbers that describe your voice are kept, on this computer. No sound is.", "Begin", "main")) return;
    await ask("voice_enroll");
    const leaveIt = h("button.btn", { type: "button", onclick: () => shut() }, "Cancel");
    let open = true;
    dialog(false, h("h2", "Read aloud"), count, sentence, last, h("div.actions", leaveIt)).then(() => { open = false; return ask("voice_cancel"); }).then(refresh, complain);
    while (open) {
      const { work: w } = await ask("voice_work");
      if (w.number) count.textContent = `Sentence ${w.number} of ${w.of}`;
      if (sentence.textContent !== (w.sentence || "")) sentence.textContent = w.sentence || "";
      last.textContent = w.last === "other" ? `Heard: ${w.heard} Read the sentence above.` : LAST[w.last] || "";
      if (w.state !== "going") {
        count.textContent = w.state === "done" ? "Voice knows you now, and does what you say." : "It did not work, and nothing was saved.";
        sentence.textContent = ""; last.textContent = w.error || ""; leaveIt.textContent = "Close";
        break;
      }
      await new Promise(r => setTimeout(r, 250));
    }
  };

  const install = () => {
    const w = v().work?.kind === "install" ? v().work : null, tools = Object.entries(v().tools || {}).filter(([, there]) => !there).map(([n]) => n === "cargo" ? "Rust" : "Git");
    return card("Voice is not installed yet", "It fetches the speech recognition TinyASR (75 MB with its models for English and Bengali, GPL-3.0) from GitHub and builds it here, a speaker model (28 MB), and Python packages for sound. All of it goes into AutoCua's data folder.",
      tools.length > 0 && h("p", `First install ${tools.join(" and ")}, then start this app again.`),
      w?.state === "failed" && h("pre", w.error), w?.state === "going" && h("p", { role: "status" }, `${w.step || "Starting"}...`),
      h("div.actions", w?.state === "going" ? btn("Cancel", () => ask("voice_cancel")) : btn("Install", () => ask("voice_install"), "main", { disabled: tools.length > 0 })));
  };

  // The user's own commands
  const DOES = { open: ["Open", "Program, file, folder or web address", "https://www.youtube.com"], keys: ["Press keys", "Keys", "Ctrl+Shift+T, Volume Up, Play"], type: ["Type a text", "Text", "Best regards"],
    run: ["Run a command line", "Command line", "shutdown /s /t 60"], agent: ["Give an agent a task", "Task", "Write the daily report"],
    dictate: ["Start dictating", "", ""] };
  const command = (at = -1) => {
    const all = given("commands") || [], was = all[at] || { say: "", do: "open", what: "", ask: false };
    const say = h("input", { type: "text", value: was.say, autofocus: true, placeholder: "play music, music please", spellcheck: "false" });
    const does = h("select", { onchange: () => label() }, Object.entries(DOES).map(([value, [text]]) => h("option", { value }, text)));
    const name = h("span"), what = h("input", { type: "text", value: was.what, spellcheck: "false" }), first = h("input", { type: "checkbox" });
    const field = h("label.field", name, what);
    const label = () => { name.textContent = DOES[does.value][1]; what.placeholder = DOES[does.value][2]; field.hidden = does.value === "dictate"; };
    does.value = was.do; first.checked = was.ask; label();
    dialog(false, h("h2", at < 0 ? "New command" : "Change the command"), h("label.field", h("span", "When you say"), say),
      h("p.hint", "Separate several ways to say it by commas. A * stands for any words, and a * below takes them: \"search for *\" with https://www.google.com/search?q=*"),
      h("label.field", h("span", "Voice will"), does), field, h("label.check", first, "Ask me first"),
      h("div.actions", h("button.btn", { type: "button", onclick: () => shut() }, "Cancel"), btn("Save", async () => {
        const made = { say: say.value, do: does.value, what: what.value, ask: first.checked };
        await set("commands", at < 0 ? [...all, made] : all.map((one, i) => i === at ? made : one)); shut(); toast("Saved");
      }, "main")));
  };
  const commands = () => {
    const all = given("commands") || [];
    return [all.length ? all.map((one, i) => row(one.say, `${DOES[one.do][0]}${one.what ? `: ${one.what}` : ""}${one.ask ? " (asks first)" : ""}`, btn("Change", () => command(i), "quiet", { "aria-label": `Change ${one.say}`, "data-k": `Change ${one.say}` }),
      btn("Remove", async () => { await set("commands", all.filter((_, n) => n !== i)); toast("Removed"); }, "quiet", { "aria-label": `Remove ${one.say}`, "data-k": `Remove ${one.say}` }))) : h("p.empty", "None yet"),
      h("div.actions", btn("Add a command", () => command()))];
  };

  const wakeWord = () => {
    const word = h("input", { type: "text", value: given("wake_word"), "aria-label": "Wake word", "data-k": "Wake word", spellcheck: "false", onchange: async () => { try { await set("wake_word", word.value); toast("Saved"); } catch (e) { complain(e); word.value = given("wake_word"); } refresh(); } });
    return row("Listen for a wake word", `Say it, then what to do, in one go: "${given("wake_word")}, open Chrome". Common words are heard best. The microphone is open all the time for it; the sound stays on this computer and is not kept.${v().enrolled ? "" : " Until your voice is enrolled, anyone in the room, or a television, can say it."}`,
      word, toggle("Listen for a wake word", given("wake"), x => set("wake", x)));
  };
  const choose = (label, name, options) => {
    const box = h("select", { "aria-label": label, "data-k": label, onchange: async () => { try { await set(name, box.value); toast("Saved"); } catch (e) { complain(e); box.value = given(name); } refresh(); } }, options.map(([value, text]) => h("option", { value }, text)));
    box.value = given(name);
    return box;
  };
  const language = () => {
    const now = given("language"), missing = !v().languages && ["auto", "bn"].includes(now), w = v().work?.kind === "languages" ? v().work : null;
    return [row("You speak", now === "auto" ? "It hears which one it is, phrase by phrase, and uses the model for it. What you say stays on this computer." : "Only this language is recognized",
        choose("Language", "language", [["auto", "English or Bengali"], ["en", "English"], ["bn", "Bengali"], ["ru", "Russian"], ["uk", "Ukrainian"]])),
      (missing || w?.state === "going" || w?.state === "failed") && row("Bengali is not installed yet", w?.state === "going" ? `${w.step || "Starting"}...` : w?.state === "failed" ? w.error : now === "auto" ? "Until then only English is recognized. It is 40 MB, from GitHub." : "Voice cannot start in Bengali without it. It is 40 MB, from GitHub.",
        w?.state === "going" ? btn("Cancel", () => ask("voice_cancel")) : btn("Install Bengali", () => ask("voice_languages"), "main"))];
  };

  const same = name => JSON.stringify(given(name)) === JSON.stringify(v().usual?.[name]);
  const bringBack = (text, name) => btn(text, async () => { if (await sure(`${text}?`, "Yours are replaced.", "Bring back")) { await set(name, v().usual[name]); toast("Saved"); } }, "quiet");

  // Lists of "written = said, or said"
  const pairs = (name, title, hint, example) => {
    const all = given(name) || [], area = h("textarea", { rows: 12, spellcheck: "false", placeholder: example, "aria-label": title, autofocus: true });
    area.value = all.map(one => one.write + (one.say ? ` = ${one.say}` : "")).join("\n");
    dialog(false, h("h2", title), h("p.hint", hint), area, h("div.actions", h("button.btn", { type: "button", onclick: () => shut() }, "Cancel"), btn("Save", async () => {
      await set(name, area.value.split("\n").filter(line => line.trim()).map(line => { const at = line.indexOf("="); return at < 0 ? { write: line.trim(), say: "" } : { write: line.slice(0, at).trim(), say: line.slice(at + 1).trim() }; }));
      shut(); toast("Saved");
    }, "main")));
  };
  const wordings = () => {
    const names = given("dictate_names") || [], signs = given("dictate_signs") || [];
    return [row("Names and special words", names.length ? names.slice(0, 8).map(one => one.write).join(", ") + (names.length > 8 ? ` and ${names.length - 8} more` : "") : "People, places and terms that Voice mishears. It listens for them, and writes them your way.",
        btn(names.length ? "Change" : "Add", () => pairs("dictate_names", "Names and special words", "One on each line, as you write it. After = what Voice hears instead, if you have seen that.", "Rayhan\nAutoCua = auto cua, otto qua"), "", { "data-k": "Names", "aria-label": "Names and special words" })),
      row("Spoken signs and emoji", signs.length ? `${signs.length} of them: say "comma", "question mark" or "smiley emoji". Say "the word comma" to get the word.` : "None",
        !same("dictate_signs") && bringBack("Bring back the usual signs", "dictate_signs"), btn("Change", () => pairs("dictate_signs", "Spoken signs and emoji", "One on each line: the sign, then = and what you say for it. Several ways are separated by commas.", ", = comma"), "", { "data-k": "Signs", "aria-label": "Spoken signs and emoji" })),
      row("Correct by voice", "\"Replace Tom with Jim\", \"change five to six\", \"delete the last two words\", \"capitalize that\". Only for what you dictated just now; anything else is typed.", toggle("Correct by voice", given("dictate_edits"), x => set("dictate_edits", x)))];
  };
  const rewriting = () => [
    row("Before each text is sent", given("model") && v().key ? "The text goes to your model's provider. If that fails, nothing is sent until you say it again. You can also say \"fix that\" or \"translate to English\" at any time." : "This needs a model and its key, under Agents, and the MCP server. Until then \"fix that\" and the like only tell you so.",
      choose("Before each text is sent", "dictate_polish", [["off", "Leave it as it is"], ...Object.entries(HOW)]))];
  const program = (at = -1) => {
    const all = given("dictate_programs") || [], was = all[at] || { app: "", send: "Enter", line: "Shift+Enter", when: "", polish: "" };
    const app = h("input", { type: "text", value: was.app, autofocus: true, placeholder: "slack, teams", spellcheck: "false" }), send = h("input", { type: "text", value: was.send, placeholder: "Enter", spellcheck: "false" }), line = h("input", { type: "text", value: was.line, placeholder: "Shift+Enter", spellcheck: "false" });
    const when = h("select", null, [["", "As everywhere"], ["release", "After a phrase"], ["live", "While I speak"]].map(([value, text]) => h("option", { value }, text)));
    const polish = h("select", null, [["", "As everywhere"], ["off", "Leave it as it is"], ...Object.entries(HOW)].map(([value, text]) => h("option", { value }, text)));
    when.value = was.when; polish.value = was.polish;
    dialog(false, h("h2", at < 0 ? "New program" : "Change the program"), h("label.field", h("span", "Program"), app), h("p.hint", "The name of its file, as Task Manager shows it: winword.exe, chrome.exe. Several are separated by commas."),
      h("label.field", h("span", "\"Send\" presses"), send), h("label.field", h("span", "\"New line\" presses"), line), h("label.field", h("span", "It types"), when), h("label.field", h("span", "Before a text is sent"), polish),
      h("div.actions", h("button.btn", { type: "button", onclick: () => shut() }, "Cancel"), btn("Save", async () => {
        const made = { app: app.value, send: send.value, line: line.value, when: when.value, polish: polish.value };
        await set("dictate_programs", at < 0 ? [...all, made] : all.map((one, i) => i === at ? made : one)); shut(); toast("Saved");
      }, "main")));
  };
  const programs = () => {
    const all = given("dictate_programs") || [];
    return [all.length ? all.map((one, i) => row(one.app, [`Send: ${one.send || "Enter"}`, `new line: ${one.line || "Shift+Enter"}`, one.when && (one.when === "live" ? "types while you speak" : "types after a phrase"), one.polish && (HOW[one.polish] || "no rewriting")].filter(Boolean).join(", "),
        btn("Change", () => program(i), "quiet", { "aria-label": `Change ${one.app}`, "data-k": `Change program ${one.app}` }), btn("Remove", async () => { await set("dictate_programs", all.filter((_, n) => n !== i)); toast("Removed"); }, "quiet", { "aria-label": `Remove ${one.app}`, "data-k": `Remove program ${one.app}` }))) : h("p.empty", "None. It is the same everywhere."),
      h("div.actions", !same("dictate_programs") && bringBack("Bring back the usual programs", "dictate_programs"), btn("Add a program", () => program()))];
  };
  const texts = () => {
    const list = h("div"), kept = given("history") !== "off";
    const load = async () => {
      const all = (await ask("voice_texts")).texts;
      list.replaceChildren(...(all.length ? [...all.slice(0, 20).map(one => row(one.text.length > 160 ? one.text.slice(0, 160) + "..." : one.text, [new Date(one.at * 1000).toLocaleString([], { dateStyle: "medium", timeStyle: "short" }), one.program].filter(Boolean).join(", "),
        btn("Copy", async () => { await ask("copy", one.text); toast("Copied"); }, "quiet"))), h("div.actions", btn("Delete all", async () => { if (await sure("Delete what you dictated?", "The texts kept here are deleted. What you typed with them elsewhere stays.", "Delete")) { await ask("voice_forget_texts"); await load(); } }, "quiet"), btn("Look again", load))] : [h("p.empty", "Nothing yet"), h("div.actions", btn("Look again", load))]));
    };
    if (kept) load().catch(complain);
    return [row("Keep my texts", "So that a text that got lost can be had again. They are in a plain file on this computer, with anything private you dictated. Off deletes them.", choose("Keep my texts", "history", [["off", "Off"], ["day", "For a day"], ["week", "For a week"], ["month", "For a month"]])), kept && list];
  };

  // Words that do something while dictating
  const WORD = { send: "Send: press Enter", undo: "Take back the last phrase", clear: "Take back all that was dictated", line: "New line", paragraph: "New paragraph", copy: "Copy all that was dictated", close: "Stop listening", keys: "Press keys", type: "Type a text", rewrite: "Rewrite with a model" };
  const HOW = { fix: "Correct grammar and spelling", formal: "Make it formal", friendly: "Make it friendly", shorter: "Make it shorter", english: "Translate to English", bengali: "Translate to Bengali" };
  const word = (at = -1) => {
    const all = given("dictate_words") || [], was = all[at] || { say: "", do: "send", what: "" };
    const say = h("input", { type: "text", value: was.say, autofocus: true, placeholder: "send, send it", spellcheck: "false" });
    const does = h("select", { onchange: () => label() }, Object.entries(WORD).map(([value, text]) => h("option", { value }, text)));
    const name = h("span"), what = h("textarea", { rows: 3, spellcheck: "false" }), more = h("label.field", name, what), tip = h("p.hint");
    what.value = HOW[was.what] && was.do === "rewrite" ? HOW[was.what] : was.what;
    const TELL = { keys: ["Keys", "Tab, Ctrl+B", ""], type: ["Text", "Hi {name}, thank you for your order of {date}.", "Voice asks for each {blank}: say its text. {date}, {time} and {clipboard} fill themselves."],
      rewrite: ["What the model shall do", "Make it sound like a news headline", "All you dictated since the last send goes to the model chosen under Agents. \"Undo\" brings the old text back."] };
    const label = () => { const [title, example, hint] = TELL[does.value] || []; more.hidden = tip.hidden = !title; name.textContent = title || ""; what.placeholder = example || ""; tip.textContent = hint || ""; };
    does.value = was.do; label();
    dialog(false, h("h2", at < 0 ? "New word" : "Change the word"), h("label.field", h("span", "When you say"), say),
      h("p.hint", "Separate several ways to say it by commas, in any language. It counts when you say it alone or as a sentence of its own, so \"send the file\" is still typed."),
      h("label.field", h("span", "Voice will"), does), more, tip,
      h("div.actions", h("button.btn", { type: "button", onclick: () => shut() }, "Cancel"), btn("Save", async () => {
        const made = { say: say.value, do: does.value, what: does.value === "rewrite" ? Object.keys(HOW).find(k => HOW[k] === what.value.trim()) || what.value : what.value };
        await set("dictate_words", at < 0 ? [...all, made] : all.map((one, i) => i === at ? made : one)); shut(); toast("Saved");
      }, "main")));
  };
  const words = () => {
    const all = given("dictate_words") || [], usual = same("dictate_words");
    return [all.length ? all.map((one, i) => row(one.say, WORD[one.do] + (one.what ? `: ${one.do === "rewrite" && HOW[one.what] || one.what}` : ""), btn("Change", () => word(i), "quiet", { "aria-label": `Change ${one.say}`, "data-k": `Change word ${one.say}` }),
      btn("Remove", async () => { await set("dictate_words", all.filter((_, n) => n !== i)); toast("Removed"); }, "quiet", { "aria-label": `Remove ${one.say}`, "data-k": `Remove word ${one.say}` }))) : h("p.empty", "None. Everything you say is typed."),
      h("div.actions", !usual && bringBack("Bring back the usual words", "dictate_words"), btn("Add a word", () => word()))];
  };

  const dictation = () => {
    const keys = given("dictate_shortcut");
    return [row(keys || "Off", !keys ? "Choose a shortcut to turn it on" : v().running?.dictate_taken ? "Another program uses it too, and does not get it while Voice is on" : "Hold it while you speak. Or tap it: then it stays open, and you can speak phrase after phrase.",
      keys && btn("Turn off", async () => { await set("dictate_shortcut", ""); }, "quiet"), btn(keys ? "Change" : "Choose", () => newShortcut("dictate_shortcut"), "", { "data-k": "Change dictation" })),
      row("When it types", given("dictate_when") === "live" ? "Words appear as you speak, and are corrected when they were misheard" : "Each phrase when you have finished it", pick("When it types", [["release", "After a phrase"], ["live", "While I speak"]], given("dictate_when"), x => set("dictate_when", x))),
      row("When it stops listening, after a tap", `${given("dictate_close") === "never" ? "It listens" : "It listens until you have been quiet for so long, or"} until you say a word for it, press Esc or press ${keys || "the shortcut"} again. The microphone is open until then.`,
        choose("When it stops listening", "dictate_close", [["never", "Only when I say so"], ["3", "3 seconds quiet"], ["10", "10 seconds quiet"], ["30", "30 seconds quiet"], ["60", "1 minute quiet"], ["300", "5 minutes quiet"]])),
      row("Press Enter at the end", "When it stops listening, not after each phrase", toggle("Press Enter at the end", given("dictate_enter"), x => set("dictate_enter", x))),
      row("Copy the text too", "It replaces what is on the clipboard", toggle("Copy the text too", given("dictate_copy"), x => set("dictate_copy", x))),
      row("Type a space after it", "So that the next words do not stick to these.", toggle("Type a space after it", given("dictate_space"), x => set("dictate_space", x)))];
  };

  const provider = () => {
    const none = !given("model"), now = none ? "" : given("provider"), list = h("datalist", { id: "voice-models" }, (models[now] || []).map(m => h("option", { value: m })));
    const who = h("select", { "aria-label": "Provider", "data-k": "Provider", onchange: async () => { try { await (who.value ? ask("voice_model", who.value, models[who.value]?.[0] || given("model") || "model") : set("model", "")); } catch (e) { complain(e); } refresh(); } },
      h("option", { value: "" }, "None, only commands"), Object.entries(PROVIDERS).map(([key, name]) => h("option", { value: key }, key === "ollama" ? "Ollama" : name)));
    who.value = now;
    const which = h("input", { type: "text", list: "voice-models", value: given("model"), "aria-label": "Model", "data-k": "Model", spellcheck: "false", onchange: async () => { try { await set("model", which.value); toast("Saved"); } catch (e) { complain(e); which.value = given("model"); } refresh(); } });
    return [row("Model", none ? "Without a model Voice does only what is a command. Nothing leaves this computer." : v().key ? "The text of a task goes to it. Your speech stays on this computer." : "There is no key for this provider, so only commands work.", !none && !v().key && btn("Add a key", () => go("keys")), who, !none && which, list),
      !none && row("What kind of agent", null, pick("Agent", [["computer use", "Whole computer"], ["browser", "Browser"], ["coder", "Coder"]], given("mode"), x => set("mode", x))),
      !none && row("Ask before an agent starts", "By certain words, like send, delete, buy or install. It can miss another way to say it.", pick("Ask first", [["risky", "For risky tasks"], ["always", "Always"]], given("ask_first"), x => set("ask_first", x))),
      !none && row("Say the answer aloud", "When an agent has finished, by a voice of Windows. It is quiet as soon as you speak to it.", toggle("Say the answer aloud", given("aloud"), x => set("aloud", x)))];
  };

  const drawn = live(() => [v().state === "missing", v().installed, !v().installed && [v().work, v().tools]], () => {
    if (v().state === "missing") return h("p.empty", "This installation has no voice package.");
    if (!v().state) return h("p.empty", "Looking");
    if (!v().installed) return install();
    drawMics();
    loadMics().catch(complain);
    ask("voice_models").then(t => { models = t.models; }).catch(complain);
    return [
      card("Your voice", null, live(() => v().enrolled, () => {
        const e = v().enrolled;
        return row(!e ? "Any voice counts" : e.bad ? "The enrolled voice cannot be read" : "Voice knows you", !e ? "Enroll yours, and another one is asked about first" : e.bad ? "Enroll again. Until then it does not start." : `Enrolled ${e.made} with ${e.mic}`,
          e && btn("Forget", async () => { if (await sure("Forget your voice?", "Then any voice can give commands and start agents, until you enroll again.", "Forget")) { await ask("voice_forget"); toast("Your voice is forgotten"); } }, "quiet"), btn(e ? "Enroll again" : "Enroll", enroll, e ? "" : "main"));
      }), live(() => given("strictness"), () => row("How much a voice must be like yours", "Another voice is shown with a question, and Enter uses it. No setting makes this a lock: a recording of you can pass.",
        pick("Strictness", [["relaxed", "Relaxed"], ["normal", "Normal"], ["strict", "Strict"]], given("strictness"), x => set("strictness", x))))),
      card("Microphone and shortcut", null, live(() => given("wake"), () => h("p.hint", given("wake") ? "Open all the time, for the wake word" : "Open only while it listens")), row("Microphone", null, mic, btn("Look again", loadMics, "quiet")),
        h("div.row", h("div.grow", h("b", "Test"), heard), btn("Test", test)),
        live(() => [given("shortcut"), v().running?.taken], () => row(given("shortcut"), v().running?.taken ? "Another program uses it too, and does not get it while Voice is on" : "Hold it and speak, or tap it and speak. Esc cancels.", btn("Change", () => newShortcut()))),
        live(() => given("accept_programs"), () => row("Take the shortcut from programs", "Some remote desktops need it. Agents can then press it too, and answer Voice's questions.", toggle("Take the shortcut from programs", given("accept_programs"), async on => {
          if (on && !await sure("Let programs press the shortcut?", "An agent could then open the microphone, and say yes to what Voice asks you.", "Allow")) throw new Error("Nothing was changed");
          await set("accept_programs", on); })))),
      card("Language", null, live(() => [given("language"), v().languages, v().work?.kind === "languages" && v().work], language)),
      card("Glow and sounds", null, live(() => given("glow"), () => row("Light up the edges of the screen", "While it listens, moving with your voice. Blue for commands, green for dictation, orange for a question. Screenshots do not show it.", pick("Glow", [["off", "Off"], ["slight", "Slight"], ["strong", "Strong"]], given("glow"), x => set("glow", x)))),
        live(() => given("sounds"), () => row("Play a sound when it starts and stops listening", "Two rising notes, then two falling ones. For commands and dictation.", toggle("Play a sound when it starts and stops listening", given("sounds"), x => set("sounds", x))))),
      card("Wake word", null, live(() => [given("wake"), given("wake_word"), !!v().enrolled], wakeWord)),
      card("Dictation", "Types what you say where the cursor is, in any program.", live(() => [given("dictate_shortcut"), given("dictate_when"), given("dictate_enter"), given("dictate_copy"), given("dictate_space"), given("dictate_close"), v().running?.dictate_taken], dictation)),
      card("Words while you dictate", "Say one alone, or as a sentence of its own, and it is done and not typed.", live(() => given("dictate_words"), words)),
      card("Names and signs", "How words are written that you say.", live(() => [given("dictate_names"), given("dictate_signs"), given("dictate_edits")], wordings)),
      card("Rewriting", "A model corrects, changes or translates what you dictated.", live(() => [given("dictate_polish"), given("model"), v().key], rewriting)),
      card("Programs", "What dictation does differently in some of them.", live(() => given("dictate_programs"), programs)),
      card("What you dictated", null, live(() => given("history"), texts)),
      card("Your commands", "Your words, and what they do. They work without a model.", live(() => given("commands"), commands)),
      card("Agents", "What is not a command goes to an agent, which needs the MCP server to run.", live(() => [on(), S.control?.voice], () => !on() ? row("The server is off", null, btn("Start server", startServer)) : !S.control?.voice ? row("The server that runs is an older version", "It cannot start agents by voice. Restart it.", btn("Restart", () => stopServer(true))) : null),
        live(() => [given("provider"), given("model"), given("mode"), given("ask_first"), given("aloud"), v().key, Object.keys(models).length], provider)),
      card("What you can say", null, [["Stop", "Stops every agent, from any voice. Only you can let them act again, here or at the icon by the clock."], ["Status", "What is at work"], ["Cancel", "Ends the agent that voice started"], ["Open Chrome", "Opens a program of the Start menu"], ["Find the newest invoice on my desktop", "Anything else: an agent does it, if a model is set"]].map(([a, b]) => row(a, b))),
      card("Start", null, live(() => S.settings?.voice_with_app, () => row("Start Voice with this app", "It goes on when this app ends", toggle("Start Voice with this app", S.settings?.voice_with_app, x => ask("set", "voice_with_app", x))))),
    ];
  });
  return [head("Voice", "Speak, and AutoCua does it.", live(() => [v().state, v().installed, busy()], () => v().state === "on" ? [tag("On", "live", true), btn("Stop voice", async () => { await ask("voice_stop"); toast("Voice is off"); }, "danger")]
    : v().installed && btn("Start voice", async () => { await ask("voice_start"); toast(`Voice is on: ${given("shortcut")}`); }, "main", { disabled: busy() }))), drawn];
}

function logs() {
  let which = "server";
  const text = h("pre.log", "Reading"), where = h("p.hint");
  const load = async () => { const told = await ask("log", which), end = text.scrollHeight - text.scrollTop - text.clientHeight < 40; const said = told.text || (which === "server" ? "Empty. A server that was not started here writes its log elsewhere." : which === "voice" ? "Empty. Only trouble is written here, never what you said." : "Empty."); if (text.textContent !== said) { text.textContent = said; if (end) text.scrollTop = text.scrollHeight; } where.textContent = told.path; };
  every(2000, load);
  return [head("Logs", null, pick("Log", [["server", "Server"], ["tunnel", "Tunnel"], ["voice", "Voice"], ["app", "This app"]], which, async v => { which = v; text.textContent = ""; await load(); text.scrollTop = text.scrollHeight; }), btn("Copy", async () => { await ask("copy", text.textContent); toast("Copied"); }), btn("Open folder", () => ask("open", "logs"))), text, where];
}

function settings() {
  const auto = h("div"), checks = h("div", h("p.empty", "Checking"));
  const drawAuto = ({ autostart: a }) => auto.replaceChildren(row("Start with Windows", a.off_in_windows ? "It was switched off in Windows' settings. Switch it on here to undo that." : a.other ? "Another copy of this app starts now. Switch it off and on to start this one." : "Only the icon by the clock comes up", toggle("Start with Windows", a.on, async v => drawAuto(await ask("set_autostart", v)))));
  ask("startup").then(drawAuto).catch(complain);
  const check = async () => { const told = (await ask("checks")).checks; checks.replaceChildren(...told.map(c => row(c.name, c.told, c.good === null ? tag("Optional") : c.good ? tag("Good", "live") : tag("Needs a look", "bad")))); };
  check().catch(complain);
  const set = name => v => ask("set", name, v);
  return [
    head("Settings"),
    card("Start", null, auto, live(() => S.settings, () => [
      row("Start the server with this app", "With the switch above: a server that is there after each sign-in", toggle("Start the server with this app", S.settings?.server_with_app, set("server_with_app"))),
      row("Start the tunnel with the server", null, toggle("Start the tunnel with the server", S.settings?.tunnel_with_server, set("tunnel_with_server"))),
      row("Start the server again when it ends by itself", "Only a server that was started here", toggle("Keep the server up", S.settings?.keep_server, set("keep_server")))])),
    card("Window", null, live(() => S.settings, () => [
      row("Closing it leaves the icon by the clock", "Off: closing it ends this app. The server goes on either way.", toggle("Closing leaves the icon", S.settings?.close_to_tray, set("close_to_tray"))),
      row("Colors", null, pick("Colors", [["system", "As Windows"], ["light", "Light"], ["dark", "Dark"]], S.settings?.theme, set("theme")))]),
      row("Shortcut", null, btn("Add to Start menu", async () => { await ask("shortcut", "Programs"); toast("It is in the Start menu"); }), btn("Add to desktop", async () => { await ask("shortcut", "Desktop"); toast("It is on the desktop"); }))),
    card("Checks", null, checks, h("div.actions", btn("Check again", check, "quiet"))),
    card("Folders", null, live(() => [S.home, S.version], () => row("This installation", `${S.home}, version ${S.version}`, btn("Open", () => ask("open", "home")), btn("Data", () => ask("open", "data")))), row("Quit", "The server and the tunnel go on running.", btn("Quit AutoCua Control", () => ask("quit")))),
  ];
}

// ---- around the pages

function frame() {
  $("nav").append(...Object.entries(PAGES).flatMap(([key, p]) => [h("button", { type: "button", "data-page": key, onclick: () => go(key) }, p.name, p.dot && h("span.dot", { hidden: true })), p.gap && h("hr")].filter(Boolean)));
  const keep = parts; parts = [];
  $("halt").append(live(() => [S.safety?.stopped, S.hotkey], () => S.safety?.stopped ? btn("Let agents act again", async () => { await ask("resume"); toast("Agents may act again"); }, "main")
    : [btn("Stop all agents", async () => { const t = await ask("stop_all"); toast(t.ended ? `Stopped. ${many(t.ended, "process", "processes")} ended.` : "Stopped. Agents can do nothing now."); }, "danger"), S.hotkey && h("p", `or press ${S.hotkey}`)]));
  $("banner").append(live(() => [S.safety?.stopped, S.safety?.by, S.server?.restart, on() && S.server.auth === false, page === "screen" && chosen, screens().find(mine)?.pid], () => S.safety?.stopped ? h("div.bad", h("span", `Agents are stopped${S.safety.by ? ` by ${S.safety.by}` : ""}. Every tool call is refused until you let them act again.`))
    : on() && S.server.auth === false ? h("div.bad", h("span", "The server asks for no token. Anyone who reaches it can use this computer."))
    : screens().some(x => mine(x) && !(page === "screen" && chosen === x.pid)) ? h("div", h("span", "You still have an Agent Screen. Its agent waits for you."), btn("Go to it", () => { chosen = screens().find(mine).pid; go("screen"); }), btn("Hand it back", () => ask("screen_give")))
    : S.server?.restart ? h("div", h("span", "Settings or keys changed since the server started."), btn("Restart it now", () => stopServer(true))) : null));
  around = parts; parts = keep;
}
const dark = matchMedia("(prefers-color-scheme: dark)");
function paint() {
  const theme = S.settings?.theme || "system";
  document.documentElement.dataset.theme = theme === "system" ? dark.matches ? "dark" : "light" : theme;
}
dark.addEventListener("change", paint);

let asking = false;
async function refresh() {
  if (asking) return;
  asking = true;
  try {
    S = await ask("state");
    if (!S.ready) return setTimeout(refresh, 120);
    paint();
    if (S.open) wanted = S.open;
    if (wanted && screens().some(x => x.pid === wanted)) { chosen = wanted; wanted = null; go("screen"); }
    else if (S.open || (page === "screen" && drawn !== screenView())) go("screen");
    for (const part of [...around, ...parts]) part.follow();
    for (const b of $("nav").querySelectorAll("button")) { const dot = b.querySelector(".dot"), kind = PAGES[b.dataset.page].dot?.(); if (dot) { dot.hidden = !kind; dot.className = "dot " + (kind || ""); } }
  } catch (e) { console.error(e); } finally { asking = false; }
}
frame();                            // at once: the app's answers fill it in
go("overview");
bridge.then(() => { refresh(); setInterval(refresh, 2000); });
