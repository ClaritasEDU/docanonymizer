"use strict";
/* The document workspace. Every text from a document, a model or the server is
   placed with textContent: nothing is ever parsed as HTML. */
(() => {
  const $ = id => document.getElementById(id), main = $("main");
  const S = { ses: null, info: null, cid: null, c: null, tab: "files", rv: null, did: null, sec: 0, page: 0, find: "", type: "", check: {}, pv: {}, sel: null, jobs: {} };
  const ROWS = 200;
  const TYPE = { PERSON: "person", SID: "ID number", ID: "ID", DOB: "birth date", FINANCIAL: "account or card", DEMO: "ethnicity", ORG: "organization", URL: "link" };
  const word = t => TYPE[t] || (t || "").toLowerCase();

  function el(tag, attrs, ...kids) {
    const n = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs || {})) {
      if (v === undefined || v === null || v === false) continue;
      if (k.startsWith("on")) n.addEventListener(k.slice(2), v);
      else if (k === "class") n.className = v;
      else if (k === "value") n.value = v;
      else n.setAttribute(k, v === true ? "" : v);
    }
    n.append(...kids.flat(9).filter(x => x !== null && x !== undefined && x !== false));
    return n;
  }
  const btn = (text, fn, cls, more) => el("button", { type: "button", class: cls, onclick: act(fn), ...(more || {}) }, `[ ${text} ]`);
  const act = fn => async ev => {
    const b = ev && ev.currentTarget;
    if (b && b.disabled) return;
    if (b && b.tagName === "BUTTON") b.disabled = true;
    try { await fn(ev); } catch (e) { fail(e); } finally { if (b && b.tagName === "BUTTON") b.disabled = false; }
  };
  function say(text, cls) {
    $("say").replaceChildren(text ? el("div", {}, el("span", { class: cls || "" }, text), el("span", { class: "grow" }), btn("CLOSE", () => say(""))) : "");
  }
  function fail(e) {
    if (e && e.code === "sign_in_required") { S.ses = null; signIn(); return; }
    say((e && e.message) || "Something went wrong.", "bad");
  }

  async function api(method, path, body, headers) {
    const h = { ...(headers || {}) };
    if (S.ses && method !== "GET") h[S.ses.csrf_header || "X-CSRF"] = S.ses.csrf;
    let send = body;
    if (body !== undefined && !(body instanceof Blob)) { h["Content-Type"] = "application/json"; send = JSON.stringify(body); }
    let r;
    try { r = await fetch("/v1" + path, { method, headers: h, body: send, credentials: "same-origin" }); }
    catch { throw new Error("The service does not answer."); }
    const json = (r.headers.get("Content-Type") || "").includes("json");
    if (r.ok) return json ? r.json() : r;
    const e = json ? (await r.json()).error || {} : {};
    const x = new Error(typeof e === "string" ? e : cap(e.message || "The request failed.")); x.code = e.code;
    throw x;
  }
  const cap = s => s.charAt(0).toUpperCase() + s.slice(1);
  async function save(path, method = "GET", body) {
    const r = await api(method, path, body);
    const a = el("a", { href: URL.createObjectURL(await r.blob()), download: (/filename="([^"]+)"/.exec(r.headers.get("Content-Disposition") || "") || [])[1] || "file" });
    a.click(); setTimeout(() => URL.revokeObjectURL(a.href), 10000);
  }
  async function wait(jid, show) {
    for (let ms = 300; ; ms = Math.min(ms * 1.3, 2500)) {
      const j = await api("GET", "/jobs/" + jid);
      if (show) show(j);
      if (j.status === "done") return j;
      if (j.status !== "queued" && j.status !== "running") { const x = new Error(cap((j.error && j.error.message) || "It was stopped.")); x.job = j; throw x; }
      await new Promise(f => setTimeout(f, ms));
    }
  }
  const may = role => S.info.roles.some(r => r === role || (role === "review" && ["operator", "reviewer"].includes(r)) || (role === "restore" && ["operator", "restorer"].includes(r)));

  function ask(title, fields, go, cls) {
    return new Promise(done => {
      const d = $("dlg"), ins = {};
      const f = el("form", { method: "dialog", onsubmit: ev => { ev.preventDefault(); const o = {}; for (const k in ins) o[k] = ins[k].type === "checkbox" ? ins[k].checked : ins[k].value; d.close(); done(o); } },
        el("h2", {}, title),
        fields.map(x => typeof x === "string" ? el("p", {}, x) : el("label", {}, x.label,
          ins[x.name] = x.options ? el("select", {}, x.options.map(([v, t]) => el("option", { value: v }, t)))
            : x.type === "area" ? el("textarea", { value: x.value || "" }) : el("input", { type: x.type || "text", value: x.value || "", required: !x.optional, minlength: x.min, autocomplete: "off" }))),
        el("div", { class: "row" }, el("button", { class: cls || "main" }, `[ ${go} ]`), el("button", { type: "button", onclick: () => d.close() }, "[ CANCEL ]")));
      d.replaceChildren(f);
      d.onclose = () => done(null);
      d.showModal();
    });
  }

  // ------------------------------------------------------------- sign in
  function signIn() {
    $("out").hidden = $("admin").hidden = $("words").hidden = true; $("who").textContent = "";
    const u = el("input", { autocomplete: "username", required: true }), p = el("input", { type: "password", autocomplete: "current-password", required: true });
    main.replaceChildren(el("form", { class: "box", onsubmit: act(async ev => { ev.preventDefault(); await api("POST", "/session", { user: u.value, password: p.value }); say(""); await start(); }) },
      el("h1", {}, "Sign in"), el("div", { class: "row" }, el("label", {}, "User", u), el("label", {}, "Password", p), el("button", { class: "main" }, "[ SIGN IN ]"))));
    u.focus();
  }
  async function start() {
    S.ses = await api("GET", "/session");
    S.info = await api("GET", "/info");
    $("mode").textContent = S.info.mode === "desktop" ? "this computer only" : "private service";
    $("who").textContent = S.ses.user;
    $("out").hidden = S.info.mode === "desktop"; $("admin").hidden = !may("administrator"); $("words").hidden = !may("review");
    const m = /^#(c[0-9a-f]{32})$/.exec(location.hash);
    if (m) return open(m[1]);
    return home();
  }

  // ------------------------------------------------------------- home
  async function home() {
    Object.assign(S, { cid: null, c: null, rv: null, did: null, check: {}, pv: {}, tab: "files" });
    history.replaceState(null, "", location.pathname);
    const cs = (await api("GET", "/cases")).cases;
    const prof = el("select", {}, S.info.profiles.map(p => el("option", { value: p.name }, p.title + (p.local_only ? " (stays here)" : ""))));
    const label = el("input", { maxlength: 80, placeholder: "a safe label, no names" });
    const begin = async files => {
      const c = await api("POST", "/cases", { profile: prof.value, label: label.value });
      await open(c.id); if (files.length) await add(files);
    };
    main.replaceChildren(
      !S.info.model && el("p", { class: "warn" }, "No local model is set up. " + (S.info.model_required ? "Files cannot be read until one is." : "Rules only. Every file will ask you to read it through.")),
      may("operator") && el("section", { class: "box" }, el("h1", {}, "New private case"),
        el("p", { class: "dim" }, "Files in one case share codes, so the same person gets the same code in each. Nothing leaves until you approve it."),
        el("div", { class: "row" }, el("label", {}, "What is it?", prof), el("label", {}, "Label", label)),
        dropZone(begin)),
      el("section", { class: "box" }, el("h2", {}, "Cases"), cs.length ? el("table", {}, el("tr", {}, ["Label", "Kind", "Files", "Status", "Deleted on"].map(x => el("th", {}, x))),
        cs.map(c => el("tr", {}, el("td", {}, el("button", { type: "button", class: "link", onclick: act(() => open(c.id)) }, c.label || c.id.slice(0, 9))), el("td", {}, c.profile), el("td", { class: "n" }, String(c.documents.length)),
          el("td", {}, summary(c)), el("td", {}, c.expires_at.slice(0, 10))))) : el("p", { class: "dim" }, "No cases yet.")));
  }
  const summary = c => { const n = s => c.documents.filter(d => d.status === s).length; return [["approved", "approved"], ["review", "to review"], ["processing", "reading"], ["queued", "waiting"], ["error", "failed"]].filter(([s]) => n(s)).map(([s, t]) => `${n(s)} ${t}`).join(", ") || "empty"; };

  function dropZone(go) {
    const inp = el("input", { type: "file", multiple: true, hidden: true, accept: S.info.formats.map(f => "." + f).join(","), onchange: act(() => go([...inp.files])) });
    const z = el("div", { class: "drop" }, el("p", {}, "Drop files here"), el("div", {}, btn("CHOOSE FILES", () => inp.click(), "main"), " ", btn("PASTE TEXT", async () => {
      const r = await ask("Paste text", [{ name: "t", label: "Text", type: "area" }], "ADD");
      if (r && r.t.trim()) await go([new File([r.t], "pasted.txt")]);
    })), inp, el("p", { class: "dim" }, "Word, Excel, PowerPoint, PDF, scans, CSV, text, and downloaded Google files"));
    z.addEventListener("dragover", e => { e.preventDefault(); z.classList.add("over"); });
    z.addEventListener("dragleave", () => z.classList.remove("over"));
    z.addEventListener("drop", act(async e => { e.preventDefault(); z.classList.remove("over"); await go([...e.dataTransfer.files]); }));
    return z;
  }

  // ------------------------------------------------------------- case
  async function open(cid) {
    if (S.cid !== cid) Object.assign(S, { rv: null, did: null, check: {}, pv: {}, sel: null, tab: "files" });
    S.cid = cid; S.c = await api("GET", "/cases/" + cid);
    history.replaceState(null, "", "#" + cid);
    if (S.tab === "files" && S.c.documents.length && S.c.documents.every(d => ["review", "approved"].includes(d.status)) && may("review")) S.tab = "review";
    await draw();
  }
  const refresh = async () => { S.c = await api("GET", "/cases/" + S.cid); };
  const live = () => S.c.documents.filter(d => ["review", "approved"].includes(d.status));

  async function draw() {
    const cid = S.cid, tabs = [["files", "FILES"], may("review") && ["review", "1 REVIEW"], ["release", "2 RELEASE"], may("review") && ["analyze", "ANALYZE HERE"], may("restore") && ["restore", "3 RESTORE"], ["record", "RECORD"]].filter(Boolean);
    const body = el("div");
    main.replaceChildren(el("h1", {}, S.c.label || "Case " + S.c.id.slice(0, 9)),
      el("p", { class: "dim" }, `${S.c.profile}. Will be deleted on ${S.c.expires_at.slice(0, 10)}.${S.c.local_only ? " Files of this kind stay on this system." : ""}`),
      el("nav", { "aria-label": "Steps" }, tabs.map(([k, t]) => el("button", { type: "button", "aria-current": String(S.tab === k), onclick: act(async () => { S.tab = k; say(""); await draw(); }) }, t))), body);
    const kids = await ({ files, review, release, analyze, restore, record })[S.tab]();
    if (S.cid === cid) body.replaceChildren(...[kids].flat(9).filter(Boolean));
  }

  async function add(list) {
    for (const f of list) {
      try {
        const r = await api("POST", `/cases/${S.cid}/documents`, f, { "X-Document-Name": encodeURIComponent(f.name) });
        watch(r, S.cid);
      } catch (e) { say(`${f.name}: ${e.message}`, "bad"); }
    }
    S.rv = null; await refresh(); S.tab = "files"; await draw();
  }
  async function watch(r, cid) {
    S.jobs[r.document] = { id: r.job };
    try { await wait(r.job, j => { S.jobs[r.document] = j; const n = $("p-" + r.document); if (n) n.textContent = step(j); }); } catch (e) { if (!e.job) return; }
    delete S.jobs[r.document];
    if (S.cid !== cid) return;
    S.rv = null; await refresh();
    if (!Object.keys(S.jobs).length && S.tab === "files") { if (live().length === S.c.documents.length && may("review")) S.tab = "review"; await draw(); } else if (S.tab === "files") await draw();
  }
  const WHAT = { pages: "reading page", sheets: "reading sheet", slides: "reading slide", detecting: "looking for personal data", model: "local model, part", saving: "saving", reading: "reading" };
  const step = j => j.status === "queued" ? "[ ] waiting" : j.progress ? `[>] ${WHAT[j.progress.what] || j.progress.what} ${j.progress.of > 1 ? j.progress.done + "/" + j.progress.of : ""}` : "[>] reading";
  const WHY = { interrupted: "stopped by a restart - add the file again", unreadable_document: "could not be read", limit_exceeded: "too large or complex", model_required: "no local model", model_unavailable: "the local model does not answer", model_error: "the local model gave no usable answer" };

  async function files() {
    return [may("review") && dropZone(add), el("section", { class: "box" }, el("h2", {}, "Files"), S.c.documents.length ? el("table", {}, S.c.documents.map(d => el("tr", {},
      el("td", {}, d.label), el("td", {}, d.source_type),
      el("td", { id: "p-" + d.id, class: d.status === "error" ? "bad" : S.jobs[d.id] ? "busy" : "" }, S.jobs[d.id] ? step(S.jobs[d.id]) : { queued: "[ ] waiting", processing: "[>] reading", review: "[x] read, to review", approved: "[x] approved", error: "[!] " + (WHY[d.error] || "failed: " + d.error) }[d.status]),
      el("td", {}, may("review") && btn(S.jobs[d.id] ? "STOP" : "REMOVE", async () => { await api("DELETE", `/cases/${S.cid}/documents/${d.id}`); delete S.jobs[d.id]; S.rv = null; await refresh(); await draw(); }))))) : el("p", { class: "dim" }, "No files yet."))];
  }

  // ------------------------------------------------------------- review
  const order = () => S.c.documents.map(d => d.id).filter(k => S.rv.documents[k]);
  async function load() {
    if (!S.rv) { S.rv = await api("GET", `/cases/${S.cid}/review`); S.pv = {}; }
    if (!S.did || !S.rv.documents[S.did]) { S.did = order()[0] || null; S.sec = S.page = 0; }
    if (S.did && !S.pv[S.did]) S.pv[S.did] = await api("GET", `/documents/${S.did}/preview`);
  }
  async function changed() { S.rv = null; S.check = {}; S.sel = null; await refresh(); await draw(); }

  async function review() {
    await load();
    if (!S.did) return el("p", { class: "dim" }, "Nothing to review yet.");
    const d = S.rv.documents[S.did];
    return [questions(), docBar(d), coverage(d), tools(d), panes(d), peopleBox(), checkBox()];
  }
  const docBar = () => order().length > 1 && el("div", { class: "row" }, el("label", {}, "File", el("select", { onchange: act(async ev => { S.did = ev.target.value; S.sec = S.page = 0; S.sel = null; await draw(); }) },
    order().map(k => el("option", { value: k, selected: k === S.did }, `${S.rv.documents[k].label}: ${S.rv.documents[k].name}`)))));

  function place(m) {
    const d = S.rv.documents[m.document], sec = d.sections.find(s => m.loc.startsWith(s.id + "/")), b = sec && sec.blocks.find(x => x.loc === m.loc);
    const line = b ? b.text : "", a = Math.max(0, m.start - 30);
    const at = b && b.row >= 0 ? `${sec.title || "table"}, row ${b.row + 1}` : sec && sec.kind === "page" ? `page ${sec.id.slice(1)}` : sec ? sec.title || "text" : "";
    return [btn("SHOW", () => jump(m.document, m.loc)), ` ${d.label}, ${at}: `, el("span", { class: "dim" }, (a ? "..." : "") + line.slice(a, m.start)), el("strong", {}, m.text), el("span", { class: "dim" }, line.slice(m.end, m.end + 30))];
  }
  const EV = { email: "email", phone: "phone", address: "address", household: "household", relative: "with", id_number: "ID", birth_date: "born" };
  const evidence = m => Object.entries(m.evidence || {}).filter(([, v]) => v.length).map(([k, v]) => `${EV[k] || k} ${v.slice(0, 2).join(", ")}`).join("; ");

  function questions() {
    const qs = S.rv.questions, byId = Object.fromEntries(S.rv.people.map(p => [p.id, p]));
    const send = async b => { await api("POST", `/cases/${S.cid}/decisions`, b); await changed(); };
    if (!qs.length) return el("div", { class: "bar" }, el("span", { class: "good" }, "[x] "), "No open questions about who is who. ", S.rv.decisions > 0 && btn("UNDO LAST ANSWER", () => send({ action: "undo" })));
    return el("section", { class: "box" }, el("h2", {}, `[?] Who is who: ${qs.length} open`),
      el("p", { class: "dim" }, "Same name does not mean same person. Leave it open when you are not sure: each gets its own code."),
      el("div", { class: "row" }, btn("LEAVE ALL UNKNOWN", () => send({ action: "leave_unknown" })), S.rv.decisions > 0 && btn("UNDO LAST ANSWER", () => send({ action: "undo" }))),
      qs.slice(0, 25).map(q => {
        const ms = q.mentions;
        if (q.kind === "same_person") {
          const per = q.candidates.map(c => byId[c]).filter(Boolean);
          return el("div", { class: "q" }, el("strong", {}, `Is this one person? ${ms[0].text}${per.length > 2 ? ` (${per.length} entries)` : ""}`), el("div", { class: "dim" }, q.why),
            el("ul", {}, per.slice(0, 6).map(p => el("li", {}, place(p.mentions[0]), el("div", { class: "dim" }, evidence(p.mentions[0]) || "nothing else known"))), per.length > 6 && el("li", {}, `and ${per.length - 6} more`)),
            el("div", { class: "row" }, btn("SAME PERSON", () => send({ action: "same", item: q.id, target: ms[0].id, mentions: per.slice(1).map(p => p.mentions[0].id).concat(ms.slice(1).map(m => m.id)), whole_person: true }), "main"),
              btn(per.length > 2 ? "ALL DIFFERENT PEOPLE" : "DIFFERENT PEOPLE", () => send({ action: "different", item: q.id, mentions: ms.map(m => m.id) }), "main")));
        }
        return el("div", { class: "q" }, el("strong", {}, `Who is "${ms[0].text}"?`), el("div", { class: "dim" }, q.why), el("ul", {}, ms.slice(0, 4).map(m => el("li", {}, place(m))), ms.length > 4 && el("li", {}, `and ${ms.length - 4} more places`)),
          el("div", { class: "row" }, q.candidates.slice(0, 12).map(c => byId[c]).filter(Boolean).map(p => btn(`${p.display}${evidence(p.mentions[0]) ? " (" + evidence(p.mentions[0]).slice(0, 60) + ")" : ""}`, () => send({ action: "same", item: q.id, target: p.mentions[0].id, mentions: ms.map(m => m.id) }))),
            btn("SOMEONE ELSE, OR NOT SURE", () => send({ action: "unknown", item: q.id, mentions: ms.map(m => m.id) }), "main")));
      }), qs.length > 25 && el("p", { class: "dim" }, `${qs.length - 25} more after these.`));
  }

  const ST = { included: ["[x]", "good", "in the output"], removed: ["[-]", "dim", "left out"], unreadable: ["[!]", "bad", "could not be read"], low_confidence: ["[?]", "warn", "read, but check it"] };
  function coverage(d) {
    return el("details", { class: "box", open: d.coverage.some(c => ["unreadable", "low_confidence"].includes(c.status)) }, el("summary", {}, `What was read: ${d.coverage.filter(c => c.status === "included").map(c => `${c.count} ${c.what}`).join(", ") || "text"}`),
      d.coverage.map(c => el("div", { class: ST[c.status][1] }, `${ST[c.status][0]} ${c.count} ${c.what}${c.where ? " (" + c.where + ")" : ""}: ${ST[c.status][2]}${c.detail ? ". " + c.detail : ""}`)),
      el("p", { class: "dim" }, "This counts what was read. It is not a score for how well names were found."));
  }

  function tools(d) {
    const types = [...new Set(d.findings.map(f => f.type))].sort();
    return el("div", { class: "row" },
      d.sections.length > 1 && el("label", {}, d.sections[0].kind === "page" ? "Page" : d.sections[0].kind === "sheet" ? "Sheet" : "Part", el("select", { onchange: act(async ev => { S.sec = +ev.target.value; S.page = 0; await draw(); }) }, d.sections.map((s, i) => el("option", { value: i, selected: i === S.sec }, s.title || `${s.kind} ${i + 1}`)))),
      el("label", {}, "Find", el("input", { value: S.find, onchange: act(async ev => { S.find = ev.target.value; await seek(); }) })),
      el("label", {}, "Show", el("select", { onchange: act(async ev => { S.type = ev.target.value; await draw(); }) }, el("option", { value: "" }, `all ${d.findings.length} masked values`), types.map(t => el("option", { value: t, selected: S.type === t }, `${word(t)} (${d.findings.filter(f => f.type === t).length})`)))),
      btn("MASK SELECTED TEXT", async () => {
        const t = String(getSelection()).trim();
        const r = await ask("Mask this everywhere in the case", [{ name: "text", label: "Text", value: t }, { name: "type", label: "It is a", options: S.info.types.filter(x => !["SHEET", "HOUSEHOLD"].includes(x)).map(x => [x, word(x)]) }], "MASK");
        if (!r) return;
        const h = (await api("POST", `/cases/${S.cid}/masks`, r)).hits; await changed(); say(`Masked in ${h} place${h === 1 ? "" : "s"}.`, h ? "good" : "warn");
      }));
  }
  async function seek() {
    if (!S.find) return draw();
    const d = S.rv.documents[S.did], q = S.find.toLowerCase();
    for (let i = 0; i < d.sections.length; i++) { const b = d.sections[i].blocks.find(x => x.text.toLowerCase().includes(q)); if (b) return jump(S.did, b.loc); }
    say("Not found in this file.", "warn");
  }
  async function jump(did, loc) {
    if (S.tab !== "review") S.tab = "review";
    if (did !== S.did) { S.did = did; S.type = ""; }
    await load();
    const d = S.rv.documents[did];
    S.sec = Math.max(0, d.sections.findIndex(s => loc.startsWith(s.id + "/")));
    S.page = pageOf(d.sections[S.sec], loc);
    await draw();
    const n = main.querySelector(`[data-loc="${CSS.escape(loc)}"]`);
    if (n) { n.scrollIntoView({ block: "center" }); n.classList.add("found"); n.tabIndex = -1; n.focus({ preventScroll: true }); setTimeout(() => n.classList.remove("found"), 3000); }
  }
  const groups = s => { const g = []; let k = null; for (const b of s.blocks) { const key = b.row >= 0 ? `${b.table}|${b.row}` : null; if (key === null || key !== k) g.push([]); g[g.length - 1].push(b); k = key; } return g; };
  const pageOf = (s, loc) => Math.floor(Math.max(0, groups(s).findIndex(g => g.some(b => b.loc === loc))) / ROWS);

  function panes(d) {
    const s = d.sections[S.sec] || d.sections[0]; if (!s) return el("p", { class: "dim" }, "This file has no text.");
    const by = {}; for (const f of d.findings) (by[f.loc] = by[f.loc] || []).push(f);
    const g = groups(s), pages = Math.ceil(g.length / ROWS) || 1, show = g.slice(S.page * ROWS, (S.page + 1) * ROWS), pv = S.pv[S.did].blocks;
    const src = b => {
      const out = []; let at = 0;
      for (const f of (by[b.loc] || []).slice().sort((a, z) => a.start - z.start)) {
        if (f.start < at || (S.type && f.type !== S.type)) continue;
        out.push(b.text.slice(at, f.start), el("mark", { class: (f.accepted ? "kept" : "") + (S.sel === f ? " sel" : ""), role: "button", tabindex: 0, title: `${word(f.type)}, found by ${f.source}`, onclick: () => pick(f), onkeydown: e => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); pick(f); } } }, b.text.slice(f.start, f.end)));
        at = f.end;
      }
      out.push(b.text.slice(at)); return out;
    };
    const dst = b => { const t = b.loc in pv ? pv[b.loc] : b.text; return t.split(/(\[[A-Z]+(?:_[0-9A-F]{32}| REMOVED)\])/).map((x, i) => i % 2 ? el("mark", { title: x }, x.replace(/_([0-9A-F]{4})[0-9A-F]{28}\]/, "_$1...]")) : x); };
    const side = (fn, loc) => {
      const out = []; let t = null, k = null;
      for (const row of show) {
        if (row[0].row < 0) { t = null; out.push(row.map(b => el("div", { class: "b " + b.kind, "data-loc": loc && b.loc }, fn(b)))); continue; }
        if (!t || k !== row[0].table) { t = el("table"); k = row[0].table; out.push(t); }
        const cells = []; for (const b of row) { while (cells.length < b.col) cells.push(el("td")); cells.push(el("td", { "data-loc": loc && b.loc }, fn(b))); }
        t.append(el("tr", {}, cells));
      }
      return out;
    };
    const a = el("div", { class: "pane private", tabindex: 0, "aria-label": "Original" }, el("h2", {}, "ORIGINAL - private"), side(src, true)), z = el("div", { class: "pane safe", tabindex: 0, "aria-label": "Sanitized" }, el("h2", {}, "SANITIZED"), side(dst, false));
    let lock = false; const sync = (x, y) => x.addEventListener("scroll", () => { if (lock) { lock = false; return; } lock = true; y.scrollTop = x.scrollTop; y.scrollLeft = x.scrollLeft; }); sync(a, z); sync(z, a);
    return [el("div", { class: "panes" }, a, z), pages > 1 && el("div", { class: "row" }, btn("BACK", async () => { S.page--; await draw(); }, "", { disabled: S.page === 0 }), `${S.page + 1} of ${pages}`, btn("NEXT", async () => { S.page++; await draw(); }, "", { disabled: S.page >= pages - 1 })), el("p", { class: "dim" }, "Click a marked value to keep it or see why it was found.")];
  }
  async function pick(f) {
    if (f.accepted) return say("You chose to keep this value. Mask it again with [ MASK SELECTED TEXT ].");
    const r = await ask(`${cap(word(f.type))} found by ${f.source}`, [`"${f.text}"`, { name: "reason", label: "Keep it in the sanitized file because", options: Object.entries(S.rv.reasons) }], "KEEP IT", "danger");
    if (r) { await keep(S.did, f.type, f.text, r.reason); }
  }
  async function keep(did, type, text, reason) { try { await api("POST", `/documents/${did}/acceptances`, { type, text, reason }); await changed(); } catch (e) { fail(e); } }

  function peopleBox() {
    const ps = S.rv.people;
    return el("details", { class: "box" }, el("summary", {}, `People: ${ps.length}`), el("p", { class: "dim" }, "Tick places that are someone else and split them off, or join two people."),
      ps.slice(0, 200).map(p => {
        const t = p.mentions.slice(0, 50).map(m => [m, el("input", { type: "checkbox", "aria-label": "select this place" })]);
        return el("details", { class: "q" }, el("summary", {}, `${p.display} - ${p.mentions.length} place${p.mentions.length === 1 ? "" : "s"}${p.reasons.length ? " (" + p.reasons.join(", ") + ")" : ""}`),
          el("ul", {}, t.map(([m, b]) => el("li", {}, b, " ", place(m), el("span", { class: "dim" }, " " + evidence(m))))),
          el("div", { class: "row" }, btn("SPLIT OFF TICKED", async () => { const ids = t.filter(([, b]) => b.checked).map(([m]) => m.id); if (!ids.length) return say("Tick at least one place."); await api("POST", `/cases/${S.cid}/decisions`, { action: "different", mentions: ids }); await changed(); }),
            btn("JOIN WITH...", async () => {
              const r = await ask(`${p.display} is the same person as`, [{ name: "t", label: "Person", options: ps.filter(x => x !== p).map(x => [x.mentions[0].id, `${x.display} (${x.mentions.length}) ${evidence(x.mentions[0]).slice(0, 50)}`]) }], "JOIN");
              if (r && r.t) { await api("POST", `/cases/${S.cid}/decisions`, { action: "same", mentions: [p.mentions[0].id], target: r.t, whole_person: true }); await changed(); }
            })));
      }));
  }

  // ------------------------------------------------------------- check and approve
  function checkBox() {
    const d = S.c.documents.find(x => x.id === S.did); if (!d) return null;
    const c = S.check[S.did], tg = el("select", {}, (d.targets || []).map(t => el("option", { value: t, selected: (c || d).target === t }, t)));
    const run = async () => { S.check[S.did] = await api("POST", `/documents/${S.did}/build`, { target: tg.value }); await refresh(); await draw(); };
    return el("section", { class: "box" }, el("h2", {}, "Check the sanitized file"), el("div", { class: "row" }, el("label", {}, "Write it as", tg), btn(c ? "CHECK AGAIN" : "CHECK THIS FILE", run, c && c.state === "READY FOR APPROVED AI" ? "" : "main")),
      c && el("p", { class: c.issues.length ? "warn" : "good" }, c.issues.length ? `[!] ${c.state}: ${c.issues.length} open` : "[x] The finished file was opened again and nothing was found in it."),
      c && c.issues.map(i => issueRow(i)),
      c && !c.issues.length && el("div", {}, el("p", { class: "dim" }, `Fingerprint ${c.digest.slice(7, 23)}... Approval covers exactly these bytes. The file is pseudonymized, not anonymous: what it says can still point to someone.`),
        btn("I READ IT - APPROVE", async () => { await api("POST", `/releases/${S.did}/approve`, { digest: c.digest }); delete S.check[S.did]; await refresh(); S.tab = "release"; await draw(); }, "main")));
  }
  function issueRow(i) {
    const loc = /^s\d+\/[^:]+$/.test(i.loc) && i.loc, d = S.did;
    const reason = () => ask(`Keep "${i.text}"?`, [i.why, { name: "reason", label: "Because", options: Object.entries(S.rv.reasons) }], "KEEP IT", "danger");
    return el("div", { class: "q" }, el("div", {}, i.severity === "block" ? "[!] " : "[?] ", i.text ? el("strong", {}, i.text + " ") : "", i.type ? el("span", { class: "dim" }, word(i.type) + " ") : "", i.why),
      el("div", { class: "row" }, loc && btn("SHOW", () => jump(d, loc)),
        i.kind === "coverage" && btn("I COMPARED THIS WITH THE ORIGINAL", async () => { await api("POST", `/documents/${d}/coverage`, { checked: true }); await changed(); }, "main"),
        i.kind === "identity" && btn("ANSWER ABOVE", () => scrollTo(0, 0)),
        i.text && i.type && !["identity", "coverage"].includes(i.kind) && [btn("MASK", async () => { await api("POST", `/cases/${S.cid}/masks`, { text: i.text, type: S.info.types.includes(i.type) ? i.type : "PERSON" }); await changed(); }, "main"),
          btn("KEEP", async () => { const r = await reason(); if (r) await keep(d, i.type, i.text, r.reason); })]));
  }

  // ------------------------------------------------------------- release
  async function release() {
    const ds = S.c.documents.filter(d => d.status === "approved"), wait = live().filter(d => d.status !== "approved").length;
    if (!ds.length) return el("p", { class: "dim" }, "No approved files yet. Review and approve one first.");
    const out = [wait > 0 && el("p", { class: "warn" }, `${wait} more to approve.`)];
    for (const d of ds) {
      const m = await api("GET", "/releases/" + d.release);
      out.push(el("section", { class: "box safe" }, el("h2", {}, `${d.label} `, el("span", { class: "tag good" }, "SANITIZED")), el("p", {}, `${m.filename}, ${Math.ceil(m.bytes / 1024)} KB. Approval ends ${m.expires_at.slice(0, 10)}.`),
        el("p", { class: "dim" }, m.notice),
        el("div", { class: "row" }, btn("DOWNLOAD", () => save(`/releases/${d.release}/artifact`), "main"),
          !S.c.local_only && btn("COPY A SAFE PROMPT", async () => { const p = (await api("GET", `/releases/${d.release}/prompt`)).prompt; await navigator.clipboard.writeText(p); say("Copied. It explains the codes to an AI and holds no personal data.", "good"); }),
          !S.c.local_only && S.info.destinations.filter(x => x.mode !== "external").map(x => btn("HAND OFF TO " + x.title.toUpperCase(), async () => {
            if (!await ask(`Hand this file to ${x.title}?`, ["It gets the sanitized file and its signed record. No names, no codes list."], "HAND OFF")) return;
            const h = await api("POST", "/handoffs", { release: d.release, destination: x.name, digest: m.digest });
            if (h.reference) await ask("One-time reference, valid 10 minutes", [h.reference], "DONE"); else say(h.status === "delivered" ? "Delivered." : `Not delivered (${h.status}). The file is still here to download.`, h.status === "delivered" ? "good" : "bad");
          })),
          !S.c.local_only && may("operator") && S.info.destinations.filter(x => x.mode === "external").map(x => btn("ASK " + x.title.toUpperCase(), async () => {
            const r = await ask(`Send this approved file to ${x.title}`, ["This leaves the building. Your question is checked for personal data first; use the codes from the file.", { name: "q", label: "Question", type: "area" }], "SEND", "danger");
            if (!r || !r.q.trim()) return;
            say("Waiting for the answer..."); const j = await wait2((await api("POST", "/external-analyses", { release: d.release, destination: x.name, digest: m.digest, question: r.q })).job); S.answer = j.result.answer; S.tab = "restore"; say(""); await draw();
          })),
          may("review") && btn("WITHDRAW APPROVAL", async () => { await api("POST", `/releases/${d.release}/revoke`, {}); await changed(); }, "danger")),
        el("details", {}, el("summary", {}, "Signed record"), el("pre", {}, JSON.stringify(m, null, 2)))));
    }
    return out;
  }
  const wait2 = jid => wait(jid);

  // ------------------------------------------------------------- analyze
  async function analyze() {
    const ds = S.c.documents.filter(d => d.status === "approved");
    if (!ds.length) return el("p", { class: "dim" }, "Approve a file first. Analysis reads only approved, sanitized files.");
    const ts = (await api("GET", `/cases/${S.cid}/tables`)).tables, res = el("div"), q = el("textarea", { maxlength: 2000 });
    const go = async b => { res.replaceChildren(el("p", { class: "busy" }, "[>] working")); try { res.replaceChildren(answer((await wait((await api("POST", "/jobs", { intent: "analyze", case: S.cid, ...b })).job)).result)); } catch (e) { res.replaceChildren(); throw e; } };
    const parts = [el("p", {}, "This runs on this system. Answers use the codes; nothing is sent out.")];
    if (S.info.model) parts.push(el("section", { class: "box" }, el("h2", {}, "Ask"), q, el("div", { class: "row" }, btn("ASK THE LOCAL MODEL", () => go({ question: q.value }), "main"))));
    if (ts.length) {
      const t = el("select", {}, ts.map(x => el("option", { value: x.id }, `${x.document}, ${/^s\d+$/.test(x.sheet) ? "table" : x.sheet}`))), op = el("select", {}, [["sum", "total"], ["average", "average"], ["count", "count"], ["min", "smallest"], ["max", "largest"], ["distinct", "different values"], ["list", "list"]].map(([v, n]) => el("option", { value: v }, n))), col = el("select"), by = el("select"), wc = el("select"), wt = el("select", {}, ["=", "!=", ">", ">=", "<", "<=", "contains", "empty", "not_empty"].map(x => el("option", {}, x))), wv = el("input", { size: 12 });
      const fill = () => { const c = ts[+t.value].columns, o = none => [none && el("option", { value: "" }, "-")].filter(Boolean).concat(c.map(x => el("option", {}, x))); col.replaceChildren(...o()); by.replaceChildren(...o(true)); wc.replaceChildren(...o(true)); };
      t.addEventListener("change", fill); fill();
      parts.push(el("section", { class: "box" }, el("h2", {}, "Calculate"), el("div", { class: "row" }, el("label", {}, "Table", t), el("label", {}, "What", op), el("label", {}, "Column", col), el("label", {}, "For each", by)), el("div", { class: "row" }, el("label", {}, "Only where", wc), el("label", {}, "is", wt), el("label", {}, "Value", wv),
        btn("CALCULATE", () => go({ operation: { op: op.value, table: +t.value, column: col.value, ...(by.value ? { group_by: by.value } : {}), ...(wc.value ? { where: [{ column: wc.value, test: wt.value, value: wv.value }] } : {}) } }), "main"))));
      if (ts.length > 1) {
        const a = el("select", {}, ts.map(x => el("option", { value: x.id }, `${x.document}, ${/^s\d+$/.test(x.sheet) ? "table" : x.sheet}`))), b = el("select", {}, ts.map((x, i) => el("option", { value: x.id, selected: i === 1 }, `${x.document}, ${/^s\d+$/.test(x.sheet) ? "table" : x.sheet}`))), k = el("select");
        const f = () => k.replaceChildren(...ts[+a.value].columns.filter(c => ts[+b.value].columns.some(z => z.toLowerCase() === c.toLowerCase())).map(x => el("option", {}, x))); a.addEventListener("change", f); b.addEventListener("change", f); f();
        parts.push(el("section", { class: "box" }, el("h2", {}, "Compare two tables"), el("div", { class: "row" }, el("label", {}, "First", a), el("label", {}, "Second", b), el("label", {}, "Matched by", k), btn("COMPARE", () => go({ operation: { op: "compare", table: +a.value, table2: +b.value, key: k.value } }), "main"))));
      }
    }
    return [...parts, res];
  }
  const cite = x => btn(x.document + " " + x.loc.replace(/^s(\d+)\/r(\d+)\/c(\d+)$/, (_, s, r, c) => `sheet ${s} row ${+r + 1}`).replace(/^s(\d+)\/b(\d+).*$/, (_, s, b) => `part ${s} line ${+b + 1}`), () => { const d = S.c.documents.find(z => z.label === x.document); if (d && may("review")) return jump(d.id, x.loc); });
  function answer(r) {
    if (r.kind === "text") return el("section", { class: "box safe" }, el("h2", {}, "Answer"), r.statements.length ? r.statements.map(s => el("div", { class: "q" }, el("div", {}, s.text), s.supported ? "" : el("div", { class: "warn" }, "[?] No matching source for this. Do not rely on it."), el("div", { class: "row" }, s.cites.map(cite)))) : el("p", {}, "The approved files do not answer this."), r.passages_not_read > 0 && el("p", { class: "warn" }, `${r.passages_not_read} passages were too many to read and were left out.`), el("p", { class: "dim" }, r.notice));
    if (r.kind === "comparison") {
      const l = (t, xs, f) => [el("h2", {}, `${t}: ${xs.length}`), xs.slice(0, 50).map(x => el("div", { class: "row" }, f(x), (x.cites || [x]).map(cite)))];
      return el("section", { class: "box safe" }, l("Only in the first", r.only_in_first, x => x.key), l("Only in the second", r.only_in_second, x => x.key), l("Different", r.different, x => `${x.key}: ${x.column} is ${x.first || "empty"} / ${x.second || "empty"}`), r.duplicate_keys.length > 0 && l("Listed more than once", r.duplicate_keys, () => "row"));
    }
    return el("section", { class: "box safe" }, el("h2", {}, "Result"), el("table", {}, r.results.map(x => el("tr", {}, el("td", {}, x.group || "all"), el("td", { class: "n" }, Array.isArray(x.value) ? x.value.join("\n") : x.value === null ? "no numbers" : String(x.value)), el("td", {}, `${x.rows} rows `, x.cites.slice(0, 3).map(cite))))), r.not_numbers > 0 && el("p", { class: "warn" }, `${r.not_numbers} cells were not numbers and were left out.`), r.truncated && el("p", { class: "warn" }, "The list is cut at 200."), el("p", { class: "dim" }, "Calculated by code, not by a model."));
  }

  // ------------------------------------------------------------- restore
  async function restore() {
    const t = el("textarea", { "aria-label": "Answer with codes", value: S.answer || "" }), out = el("div"), inp = el("input", { type: "file", hidden: true, onchange: act(async () => {
      const f = inp.files[0]; if (!f) return; out.replaceChildren(el("p", { class: "busy" }, "[>] restoring"));
      const jid = (await api("POST", `/restorations/${S.cid}/file`, f, { "X-Document-Name": encodeURIComponent(f.name) })).job, j = await wait(jid);
      out.replaceChildren(rep(j.result.report), btn("DOWNLOAD - HOLDS REAL NAMES", ev => save(`/jobs/${jid}/output`), "danger")); inp.value = "";
    }) });
    S.answer = "";
    const rep = r => el("div", {}, el("p", { class: r.complete ? "good" : "warn" }, `${r.complete ? "[x]" : "[!]"} ${r.restored} codes restored${r.unresolved.length ? `, ${r.unresolved.length} not recognized and left as they are` : ""}.`), r.kept_short > 0 && el("p", { class: "warn" }, `[!] ${r.kept_short} shortened value${r.kept_short === 1 ? "" : "s"} (a birth year, a removed password) stay short: the row no longer shows whose they are.`), r.unresolved.slice(0, 20).map(x => el("div", { class: "dim" }, x)), r.removed.map(x => el("div", { class: "warn" }, "Left out: " + x)));
    return [el("p", {}, "Paste an answer, or choose a file the AI gave back. The names come back only here."), t, el("div", { class: "row" }, btn("RESTORE TEXT", async () => { const r = await api("POST", "/restorations", { case: S.cid, text: t.value }); out.replaceChildren(rep(r.report), el("section", { class: "box private" }, el("h2", {}, "RESTORED - private, holds real names"), el("pre", {}, r.text))); }, "main"), btn("CHOOSE A FILE", () => inp.click()), inp), out];
  }

  // ------------------------------------------------------------- record
  async function record() {
    const r = await api("GET", `/cases/${S.cid}/receipt`);
    return [el("section", { class: "box" }, el("h2", {}, "Audit receipt"), el("p", { class: "dim" }, r.notice + " It holds no names, so you can file it."), el("table", {}, r.documents.map(d => el("tr", {}, el("td", {}, d.document), el("td", {}, d.status), el("td", {}, Object.entries(d.found).map(([k, n]) => `${n} ${word(k)}`).join(", "))))), el("div", { class: "row" }, btn("DOWNLOAD RECEIPT", async () => { const a = el("a", { href: URL.createObjectURL(new Blob([JSON.stringify(r, null, 2)], { type: "application/json" })), download: "receipt.json" }); a.click(); })),
      el("details", {}, el("summary", {}, `History: ${r.events.length}`), r.events.map(e => el("div", { class: "dim" }, `${e.at} ${e.by} ${e.event.replaceAll("_", " ")}`)))),
      may("operator") && el("section", { class: "box" }, el("h2", {}, "Sealed copy"), el("p", {}, "The whole case, originals included, locked with a passphrase. For your own backup, never for an AI."), el("div", { class: "row" }, btn("EXPORT SEALED CASE", async () => { const p = await ask("Choose a passphrase", ["12 characters or more. Without it the copy cannot be opened.", { name: "p", label: "Passphrase", type: "password", min: 12 }, { name: "q", label: "Again", type: "password" }], "EXPORT"); if (!p) return; if (p.p !== p.q) return say("The two passphrases differ.", "bad"); await save(`/cases/${S.cid}/export`, "POST", { passphrase: p.p }); }),
        S.info.can_share && btn("SHARE WITH A COLLEAGUE", async () => { const r = await ask("Share this case", [{ name: "user", label: "User name" }, { name: "k", label: "They may", options: [["read,review,approve,release", "review and approve"], ["read,restore,release", "restore names"], ["release", "download approved files only"], ["", "nothing - take it back"]] }], "SHARE"); if (r) { await api("POST", `/cases/${S.cid}/grants`, { user: r.user, actions: r.k ? r.k.split(",") : [] }); say("Done.", "good"); } }))),
      may("operator") && el("section", { class: "box" }, el("h2", {}, "Delete"), el("p", {}, "Deletes the originals, the codes and the results held here. Files you already sanitized can then never be restored."), btn("DELETE THIS CASE", async () => { if (await ask("Delete this case?", ["This cannot be undone. Backups and disk remnants follow their own rules."], "DELETE", "danger")) { await api("DELETE", "/cases/" + S.cid); await home(); say("Deleted.", "good"); } }, "danger"))];
  }

  // ------------------------------------------------------------- administration
  async function admin() {
    const [u, t, m, cs] = await Promise.all(["users", "tokens", "metrics", "cases"].map(x => api("GET", "/admin/" + x)));
    const ROLE = [["operator", "operator: everything in their own cases"], ["reviewer", "reviewer: cases shared for review"], ["restorer", "restorer: cases shared for restoring"], ["administrator", "administrator: accounts, no documents"]];
    main.replaceChildren(el("h1", {}, "Administration"),
      el("section", { class: "box" }, el("h2", {}, "People"), el("table", {}, u.users.map(x => el("tr", {}, el("td", {}, x.name), el("td", {}, x.roles.join(", ")), el("td", {}, x.disabled ? "off" : "on"), el("td", {}, el("div", { class: "row" }, btn(x.disabled ? "TURN ON" : "TURN OFF", async () => { await api("POST", "/admin/users/" + encodeURIComponent(x.name), { disabled: !x.disabled }); await admin(); }), btn("NEW PASSWORD", async () => { const r = await ask("New password for " + x.name, [{ name: "p", label: "Password", type: "password", min: 12 }], "SAVE"); if (r) { await api("POST", "/admin/users/" + encodeURIComponent(x.name), { password: r.p }); say("Saved. They are signed out everywhere.", "good"); } })))))),
        btn("ADD A PERSON", async () => { const r = await ask("Add a person", [{ name: "name", label: "User name" }, { name: "password", label: "First password, 12 characters or more", type: "password", min: 12 }, { name: "role", label: "Role", options: ROLE }], "ADD"); if (r) { await api("POST", "/admin/users", { name: r.name, password: r.password, roles: [r.role] }); await admin(); } }, "main")),
      el("section", { class: "box" }, el("h2", {}, "Applications"), el("p", { class: "dim" }, "A token lets one application fetch approved files that someone shared with it. Nothing else."), el("table", {}, t.tokens.map(x => el("tr", {}, el("td", {}, x.label), el("td", {}, x.id), el("td", {}, "until " + x.expires_at.slice(0, 10)), el("td", {}, btn("REVOKE", async () => { await api("DELETE", "/admin/tokens/" + x.id); await admin(); }, "danger"))))),
        btn("NEW TOKEN", async () => { const r = await ask("New application token", [{ name: "label", label: "Application" }], "CREATE"); if (r) { const k = await api("POST", "/admin/tokens", { label: r.label }); await ask("Copy it now. It is not shown again.", [k.token], "DONE"); await admin(); } })),
      el("section", { class: "box" }, el("h2", {}, "Work"), el("p", {}, `${m.jobs.running} running, ${m.jobs.waiting} waiting. Finished: ${m.jobs.finished.done} done, ${m.jobs.finished.error} failed. Memory ${m.memory_mb} MB. Model ${m.model || "none"}.`), el("p", { class: "dim" }, `${cs.cases.length} cases on this system.`)));
  }

  $("home").addEventListener("click", act(() => S.ses ? home() : signIn()));
  $("out").addEventListener("click", act(async () => { await api("DELETE", "/session"); S.ses = null; history.replaceState(null, "", location.pathname); signIn(); }));
  $("admin").addEventListener("click", act(admin));
  $("words").addEventListener("click", act(async () => {
    const d = await api("GET", "/dictionary");
    const r = await ask("My word list", ["Always masked in files you add from now on. One per line, as type: text. Kept encrypted here.", { name: "t", label: "Words", type: "area", value: d.terms.map(([k, v]) => `${k}: ${v}`).join("\n") }], "SAVE");
    if (!r) return;
    const terms = r.t.split("\n").map(x => x.trim()).filter(Boolean).map(x => { const m = /^([A-Z]+):\s*(.+)$/.exec(x); return m && S.info.types.includes(m[1]) ? [m[1], m[2]] : ["ORG", x]; });
    await api("PUT", "/dictionary", { terms }); say("Saved.", "good");
  }));
  const dark = () => (document.documentElement.dataset.theme || (matchMedia("(prefers-color-scheme: light)").matches ? "light" : "dark")) === "dark";
  const theme = t => { if (t) document.documentElement.dataset.theme = t; $("theme").textContent = dark() ? "[ LIGHT ]" : "[ DARK ]"; };
  theme(localStorage.getItem("docanon-theme"));
  $("theme").addEventListener("click", () => { const t = dark() ? "light" : "dark"; localStorage.setItem("docanon-theme", t); theme(t); });
  start().catch(fail);
})();
