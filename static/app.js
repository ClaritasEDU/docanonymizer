// Doc Anonymizer frontend logic.
// Vanilla JS, no frameworks. Wires the single-page UI to the Flask API.

(() => {
  "use strict";

  // ----- Bootstrap data from the server -----
  const bootstrap = JSON.parse(document.getElementById("bootstrap-data").textContent);
  const VALID_TAGS = bootstrap.valid_tags;
  const OUTPUT_NOTES = bootstrap.output_notes;

  // PII metadata for the grid (sensitive flag + label + example).
  const PII_META = {
    PERSON:      ["Full Names",         "Jane Smith",                false],
    EMAIL:       ["Email Addresses",    "jane@school.org",           false],
    PHONE:       ["Phone Numbers",      "(512) 555-0198",            false],
    ADDRESS:     ["Physical Addresses", "123 Main St, Austin TX",    false],
    ID:          ["SSN / Tax IDs",      "123-45-6789",               false],
    ORG:         ["Organizations",      "St. Theresa School",        false],
    FINANCIAL:   ["Financial Data",     "Acct #4482",                false],
    DOB:         ["Dates of Birth",     "03/14/1992",                false],
    SID:         ["Student / Emp ID",   "Student ID 40021",          false],
    IP:          ["IP Addresses",       "192.168.1.100",             false],
    USERNAME:    ["Usernames",          "@jsmith",                   false],
    GRADE:       ["Grades / GPA",       "GPA 3.87",                  true],
    MEDICAL:     ["Medical / Health",   "IEP, Type 1 diabetes",      true],
    IMMIGRATION: ["Immigration",        "F-1 visa",                  true],
    DEMO:        ["Race / Ethnicity",   "Hispanic",                  true],
    RELIGION:    ["Religion",           "Catholic",                  true],
    GENDER:      ["Gender / Pronouns",  "she/her",                   true],
  };

  // ----- State -----
  const state = {
    sessionId: null,
    sanitizeAll: true,
    deselected: new Set(),
    deselectedTypes: new Set(),           // whole types kept as original text
    preview: null,
    polling: null,
    anonFile: null,                       // selected file for anonymize
    unanon: { file: null },               // file to restore
    keys: [],                             // saved keys from /api/keys
    keysSelected: new Set(),              // key names ticked in the picker
    findings: new Map(),                  // open findings answered so far
    keyName: "",
    restoredText: "",
    restoredName: "",
    finished: false,                      // current session reached verify
  };

  // Prepended by [ COPY FOR AI ]. Asking the AI to keep identifiers intact is
  // the single biggest factor in getting a restorable answer back.
  const AI_NOTE =
    "Note: this data has been anonymized. Tokens like [PERSON_3A4F9C2B1D0E] stand in for " +
    "real names, emails, phone numbers, addresses, and other personal details. Each token " +
    "is unique to one real value. Tokens like [I3A4F9C2B1D0E7F21] are one real person and " +
    "[F9B0C11D2E3F4A5B6] is one household - the same person or household has the same token " +
    "everywhere it appears. When you refer to any of them in your answer, copy the " +
    "token exactly as written, brackets included. Do not shorten, merge, or invent tokens.";

  // Plain-words labels for every review reason Family Graph can emit. An
  // unknown reason still shows, with underscores turned into spaces.
  const REVIEW_WHY = {
    // the name itself
    no_first_name: "no first name",
    placeholder_name: "a placeholder, not a name",
    initial_only: "an initial only",
    looks_like_organization: "looks like an organization, not a person",
    same_name_twice_in_household: "same name twice in this household - one person or two?",
    // matching people
    possible_match: "possible match - confirm",
    one_column_list: "a one-column list - confirm this is a person",
    several_strong_candidates: "more than one strong match",
    household_disagrees: "the household points at someone else",
    candidate_archived: "the match is an archived record",
    several_household_namesakes: "two people with this name in the household",
    role_mismatch: "child / adult mismatch",
    // links from earlier imports
    linked_record_used_twice: "two people here point to the same record",
    linked_record_archived: "the linked record is archived",
    linked_record_changed: "the linked record's name or birthdate changed",
    prior_link_used_twice: "two people here carry the same stored id",
    prior_link_disagrees: "the stored id belongs to someone who does not match",
    prior_link_unconfirmed: "nobody in the household confirms the stored id",
    same_person_as_another_record: "another record is already this person",
    same_household_as_another_record: "another record is already this household",
    // households
    members_in_several_households: "these people share more than one household",
    members_in_different_households: "the people on this row are in different households",
    household_archived: "the household is archived",
    same_address_no_known_members: "same address as an existing household",
    several_households_at_address: "more than one household with this surname at this address",
    new_adult_with_known_children: "the children are known, but this adult is new and listed at a different address",
    linked_household_archived: "the linked household is archived",
    linked_household_disagrees: "the linked household no longer matches its people",
    shared_contact_other_surname: "shares an email or phone with a different surname",
    several_households_share_contact: "this email or phone is in more than one household",
  };
  const reviewWhy = (r) => REVIEW_WHY[r] || String(r).replace(/_/g, " ");

  // ----- DOM helpers -----
  const $ = (id) => document.getElementById(id);
  const show = (el) => el.classList.remove("hidden");
  const hide = (el) => el.classList.add("hidden");
  const create = (tag, attrs = {}, children = []) => {
    const el = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) {
      if (k === "class") el.className = v;
      else if (k === "html") el.innerHTML = v;
      else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
      else el.setAttribute(k, v);
    }
    for (const c of children) el.append(c);
    return el;
  };

  // Every change carries this page's CSRF token. Shadows window.fetch on
  // purpose, so no call in this file can forget it.
  const GITHUB = !!document.getElementById("panel-github");
  const CSRF = document.querySelector("meta[name=csrf]").content;
  const fetch = (path, opts = {}) => window.fetch(path, {
    ...opts, headers: { ...(opts.headers || {}), "X-Docanon-CSRF": CSRF },
  });

  async function api(path, opts = {}) {
    const resp = await fetch(path, {
      ...opts,
      headers: { "Content-Type": "application/json", ...(opts.headers || {}) },
    });
    if (resp.status === 401) { window.location.href = "/"; throw new Error("locked"); }
    const ct = resp.headers.get("content-type") || "";
    const body = ct.includes("application/json") ? await resp.json() : await resp.text();
    if (!resp.ok) {
      const msg = (body && body.error) || resp.statusText || "request failed";
      const err = new Error(msg);
      err.status = resp.status;
      err.body = body;
      throw err;
    }
    return body;
  }

  // ----- Theme toggle -----
  function initTheme() {
    const saved = localStorage.getItem("docanon-theme");
    if (saved === "dark" || saved === "light") {
      document.documentElement.setAttribute("data-theme", saved);
    }
    updateThemeBtn();
    $("btn-toggle-theme").addEventListener("click", () => {
      const cur = document.documentElement.getAttribute("data-theme")
        || (matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light");
      const next = cur === "dark" ? "light" : "dark";
      document.documentElement.setAttribute("data-theme", next);
      localStorage.setItem("docanon-theme", next);
      updateThemeBtn();
    });
  }
  function updateThemeBtn() {
    const cur = document.documentElement.getAttribute("data-theme")
      || (matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light");
    $("btn-toggle-theme").textContent = cur === "dark" ? "[ DARK ]" : "[ LIGHT ]";
  }

  // ----- Endpoint manager -----
  async function loadEndpoints() {
    const data = await api("/api/endpoints");
    const sel = $("endpoint-select");
    sel.innerHTML = "";
    for (const ep of data.endpoints) {
      const opt = create("option", { value: ep.id });
      opt.textContent = `${ep.nickname} [${ep.model}]`;
      if (ep.id === data.active) opt.selected = true;
      sel.append(opt);
    }
    const active = data.endpoints.find((e) => e.id === data.active) || data.endpoints[0];
    if (active) {
      $("status-name").textContent = active.nickname;
      $("status-model").textContent = `[${active.model}]`;
    } else {
      $("status-name").textContent = "(none configured)";
      $("status-model").textContent = "";
    }
    renderEndpointRows(data.endpoints, data.active);
    healthCheck();
    return data;
  }

  function renderEndpointRows(endpoints, activeId) {
    const host = $("endpoints-rows");
    host.innerHTML = "";
    if (endpoints.length === 0) {
      host.append(create("div", { class: "muted", html: "no endpoints configured" }));
      return;
    }
    for (const ep of endpoints) {
      const dot = create("span", { class: "dot unk", "data-id": ep.id, "aria-label": "status" });
      const styleSpan = create("span", { class: "muted" });
      styleSpan.textContent = `[${ep.api_style} | ${ep.model}]`;
      const meta = create("div", {}, [
        create("div", {}, [document.createTextNode(`${ep.nickname} `), styleSpan]),
        create("div", { class: "meta url" }, [document.createTextNode(ep.base_url)]),
      ]);
      const setActive = create("button", {
        class: "btn secondary sm", type: "button", title: "set active",
        onclick: async () => { await api(`/api/endpoints/${ep.id}/select`, { method: "POST" }); loadEndpoints(); },
      });
      setActive.textContent = activeId === ep.id ? "[ ACTIVE ]" : "[ USE ]";
      const edit = create("button", {
        class: "btn secondary sm", type: "button",
        onclick: () => openEndpointForm(ep),
      });
      edit.textContent = "[ EDIT ]";
      const del = create("button", {
        class: "btn danger sm", type: "button",
        onclick: async () => {
          if (!confirm(`Delete endpoint "${ep.nickname}"?`)) return;
          await api(`/api/endpoints/${ep.id}`, { method: "DELETE" });
          loadEndpoints();
        },
      });
      del.textContent = "[ DEL ]";
      const row = create("div", { class: "row" }, [dot, meta, setActive,
        create("div", { class: "actions-cell" }, [edit, del])]);
      host.append(row);
    }
  }

  async function healthCheck() {
    try {
      const data = await api("/api/endpoints/health", { method: "POST", body: "{}" });
      const activeId = $("endpoint-select").value;
      const dot = $("status-dot");
      dot.classList.remove("ok", "err", "unk");
      const active = data.results.find((r) => r.id === activeId);
      if (active) dot.classList.add(active.status === "ok" ? "ok" : "err");
      else dot.classList.add("unk");
      // Per-row dots in the panel.
      for (const r of data.results) {
        const d = document.querySelector(`.dot[data-id="${r.id}"]`);
        if (d) {
          d.classList.remove("ok", "err", "unk");
          d.classList.add(r.status === "ok" ? "ok" : "err");
        }
      }
    } catch (exc) {
      // health check failure is non-fatal; show err dot.
      $("status-dot").classList.remove("ok", "unk");
      $("status-dot").classList.add("err");
    }
  }

  function openEndpointForm(ep) {
    show($("form-endpoint"));
    $("ep-id").value = ep ? ep.id : "";
    $("ep-nick").value = ep ? ep.nickname : "";
    $("ep-url").value = ep ? ep.base_url : "http://localhost:11434";
    document.querySelector(`input[name=api_style][value="${ep ? ep.api_style : "ollama"}"]`).checked = true;
    $("ep-model").value = ep ? ep.model : "llama3.2";
    $("ep-chunk").value = ep ? ep.chunk_tokens : 2000;
    hide($("ep-warn"));
  }
  function closeEndpointForm() { hide($("form-endpoint")); }

  async function checkLocalUrl(url) {
    try {
      const data = await api("/api/endpoints/check-local", {
        method: "POST", body: JSON.stringify({ base_url: url }),
      });
      return data.local;
    } catch { return false; }
  }

  // The server rejects non-local endpoints unless the payload carries an
  // explicit allow_nonlocal flag - set it only after the operator confirms.
  async function confirmNonlocal(payload) {
    const isLocal = await checkLocalUrl(payload.base_url);
    if (isLocal) return true;
    alert("Only a model on this machine, or a local network server over https, can be used. There is no override.");
    return false;
  }

  // ----- GitHub manager -----
  async function loadGithub() {
    const data = await api("/api/github");
    const host = $("github-rows");
    host.innerHTML = "";
    if (!data.connections.length) {
      host.append(create("div", { class: "muted", html: "no GitHub connections configured" }));
    } else {
      for (const c of data.connections) {
        const dot = create("span", { class: "dot unk" });
        const repoSpan = create("span", { class: "muted" });
        repoSpan.textContent = `[${c.repo}@${c.branch}]`;
        const meta = create("div", {}, [
          create("div", {}, [document.createTextNode(`${c.nickname} `), repoSpan]),
          create("div", { class: "meta" },
            [document.createTextNode(c.token_set ? "PAT set: ***" : "PAT NOT SET")]),
        ]);
        const test = create("button", {
          class: "btn secondary sm", type: "button",
          onclick: async () => {
            const r = await api(`/api/github/${c.id}/test`, { method: "POST" });
            dot.classList.remove("ok", "err", "unk");
            dot.classList.add(r.status === "ok" ? "ok" : "err");
            alert(r.status === "ok"
              ? `OK - ${r.repo} (default: ${r.default_branch})`
              : `FAIL - ${r.error || r.http_status}`);
          },
        });
        test.textContent = "[ TEST ]";
        const edit = create("button", {
          class: "btn secondary sm", type: "button",
          onclick: () => openGithubForm(c),
        });
        edit.textContent = "[ EDIT ]";
        const del = create("button", {
          class: "btn danger sm", type: "button",
          onclick: async () => {
            if (!confirm(`Delete connection "${c.nickname}"?`)) return;
            await api(`/api/github/${c.id}`, { method: "DELETE" });
            loadGithub();
          },
        });
        del.textContent = "[ DEL ]";
        host.append(create("div", { class: "row" },
          [dot, meta, test, create("div", { class: "actions-cell" }, [edit, del])]));
      }
    }
    // Also populate the push-panel select
    const pSel = $("push-conn");
    pSel.innerHTML = "";
    for (const c of data.connections) {
      const opt = create("option", { value: c.id });
      opt.textContent = `${c.nickname} - ${c.repo}@${c.branch}`;
      pSel.append(opt);
    }
    return data;
  }

  function openGithubForm(c) {
    show($("form-github"));
    $("gh-id").value = c ? c.id : "";
    $("gh-nick").value = c ? c.nickname : "";
    $("gh-repo").value = c ? c.repo : "";
    $("gh-branch").value = c ? c.branch : "main";
    $("gh-path").value = c ? c.path : "";
    $("gh-token").value = "";  // never echo PATs back
    if (c && c.token_set) {
      $("gh-token").placeholder = "PAT set; leave blank to keep";
    } else {
      $("gh-token").placeholder = "ghp_...";
    }
  }
  function closeGithubForm() { hide($("form-github")); }

  // ----- PII grid -----
  function renderPiiGrid() {
    const rows = document.querySelectorAll(".pii-row");
    rows.forEach((row) => {
      const tag = row.querySelector(".tag").textContent;
      const meta = PII_META[tag] || ["", "", false];
      const labelEl = row.querySelector(".label");
      labelEl.innerHTML = "";
      labelEl.append(document.createTextNode(meta[0]));
      labelEl.append(create("span", { class: "ex" },
        [document.createTextNode(` · ${meta[1]}`)]));
      const cell = row.querySelector(".check-cell");
      cell.innerHTML = "";
      if (meta[2]) {
        cell.append(create("span", { class: "sens-flag", html: "[SENSITIVE]" }));
      } else {
        const cb = create("input", { type: "checkbox", "data-tag": tag });
        cb.checked = true;
        cb.addEventListener("change", onPiiCheckboxChange);
        cell.append(cb);
      }
    });
    updateSanitizeAllButton();
  }
  function allTypesChecked() {
    const cbs = [...document.querySelectorAll(".pii-row input[type=checkbox]")];
    return cbs.length > 0 && cbs.every((cb) => cb.checked);
  }
  function onPiiCheckboxChange() {
    state.sanitizeAll = allTypesChecked();
    updateSanitizeAllButton();
  }
  function updateSanitizeAllButton() {
    // Solid button = everything selected (sanitize-all). Outlined = a subset
    // is selected; clicking it re-checks every type.
    const btn = $("btn-sanitize-all");
    btn.classList.toggle("secondary", !state.sanitizeAll);
    btn.textContent = "[ SANITIZE ALL ]";
  }

  function selectedTags() {
    if (state.sanitizeAll) return "ALL";
    const checked = [];
    document.querySelectorAll(".pii-row input[type=checkbox]:checked").forEach((cb) => {
      checked.push(cb.dataset.tag);
    });
    // Include sensitive-tier tags too (no checkbox; always part of ALL)
    for (const t of VALID_TAGS) {
      if (PII_META[t] && PII_META[t][2]) checked.push(t);
    }
    return checked.join(",");
  }

  // ----- File handling -----
  function bindDropzone(zoneId, inputId, onFile) {
    // Bound once per zone; listeners delegate so the hidden <input> can be
    // recreated by innerHTML rewrites without re-binding (listener-leak fix).
    const zone = $(zoneId);
    if (zone.dataset.bound) return;
    zone.dataset.bound = "1";
    // No click handler here: the zone is a <label> wrapping the file input,
    // so the browser opens the picker natively. A manual inp.click() would
    // fire a second activation and the picker opens twice per click.
    zone.addEventListener("dragover", (e) => { e.preventDefault(); zone.classList.add("dragover"); });
    zone.addEventListener("dragleave", () => zone.classList.remove("dragover"));
    zone.addEventListener("drop", (e) => {
      e.preventDefault(); zone.classList.remove("dragover");
      if (e.dataTransfer.files[0]) {
        const inp = $(inputId);
        if (inp) { try { inp.files = e.dataTransfer.files; } catch {} }
        onFile(e.dataTransfer.files[0]);
      }
    });
    // "change" bubbles from the inner file input to the zone.
    zone.addEventListener("change", (e) => {
      if (e.target && e.target.files && e.target.files[0]) onFile(e.target.files[0]);
    });
  }

  // Map: dropzone id -> id of the <input type=file> inside it.
  const ZONE_TO_INPUT = {
    "dropzone": "file-input",
    "dropzone-unanon": "unanon-file-input",
  };

  function showFileLoaded(zoneId, file) {
    const zone = $(zoneId);
    const ext = (file.name.split(".").pop() || "").toLowerCase();
    const note = OUTPUT_NOTES[ext];
    const meta = note
      ? `${formatBytes(file.size)} · ${ext.toUpperCase()} · OUTPUT: ${note[0]} (${note[1]})`
      : `${formatBytes(file.size)} · ${ext.toUpperCase()} · UNSUPPORTED`;
    const inputId = ZONE_TO_INPUT[zoneId];
    // Preserve the file already attached to the input across the rerender.
    const oldFiles = inputId ? $(inputId)?.files : null;
    zone.classList.add("loaded");
    zone.innerHTML = `<div>${escapeHtml(file.name)}</div><div class="meta">${escapeHtml(meta)}</div>`;
    if (inputId) {
      const inp = document.createElement("input");
      inp.type = "file";
      inp.id = inputId;
      inp.style.display = "none";
      zone.append(inp);
      // Re-bind so click/change still flow.
      // (inputs cannot have their FileList programmatically reassigned in
      // modern browsers from another input; the file is held in our state
      // for the unanon zones, and `showFileLoaded` is only called after
      // the file was already captured upstream.)
    }
  }

  function formatBytes(n) {
    if (n < 1024) return `${n} B`;
    if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
    return `${(n / 1024 / 1024).toFixed(1)} MB`;
  }
  function escapeHtml(s) {
    return String(s).replace(/[&<>"']/g, (c) => ({
      "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
    }[c]));
  }

  // ----- Anonymize flow -----
  // An unfinished session still holds the original upload on the server.
  // Cancel it (never a finished one - its output is the user's work product).
  function cancelUnfinished(useBeacon) {
    const sid = state.sessionId;
    if (!sid || state.finished) return;
    const url = `/api/anonymize/${sid}/cancel`;
    // keepalive survives the page closing; a beacon could not carry the token.
    fetch(url, { method: "POST", keepalive: !!useBeacon }).catch(() => {});
  }

  async function uploadAndDetect(file) {
    cancelUnfinished(false);
    resetAnonymizeFlow();
    const fd = new FormData();
    fd.append("file", file);
    fd.append("tags", selectedTags());
    fd.append("custom_terms", $("custom-terms") ? $("custom-terms").value : "");
    const epId = $("endpoint-select").value;
    if (epId) fd.append("endpoint_id", epId);

    let data;
    try {
      const resp = await fetch("/api/anonymize/upload", { method: "POST", body: fd });
      data = await resp.json();
      if (!resp.ok) throw new Error(data.error || "upload failed");
    } catch (exc) {
      alert(`Upload failed: ${exc.message}`);
      return;
    }

    state.sessionId = data.session_id;
    show($("lbl-detection"));
    show($("progress-detection"));
    renderDetectionSteps([
      { glyph: "[>]", text: "extracting document...", kind: "active", blink: true },
    ]);
    pollDetection();
  }

  async function pollDetection() {
    if (state.polling) clearInterval(state.polling);
    state.polling = setInterval(async () => {
      try {
        const data = await api(`/api/anonymize/${state.sessionId}/status`);
        if (data.error) {
          clearInterval(state.polling);
          renderDetectionSteps([{ glyph: "[!]", text: data.error, kind: "err" }]);
          return;
        }
        renderDetectionSteps(detectionSteps(data));

        if (data.detection_complete) {
          clearInterval(state.polling);
          state.preview = data.preview;
          renderPreview(data.preview);
          await refreshLog();
        }
      } catch (exc) {
        // don't kill the interval on transient errors
      }
    }, 800);
  }

  const ACTIVE = (text) => ({ glyph: "[>]", text, kind: "active", blink: true });
  const DONE = (text) => ({ glyph: "[x]", text, kind: "done" });
  const PENDING = (text) => ({ glyph: "[ ]", text, kind: "pending" });
  const ERR = (text) => ({ glyph: "[!]", text, kind: "err" });

  // Every wait shows exactly one [>] line - including a Family Graph plan,
  // which can take a minute or two on a large roster.
  function detectionSteps(data) {
    const done = !!data.detection_complete;
    const stage = data.stage || "extracting";
    const prog = data.progress || [];
    const steps = [];
    if (!done && stage === "extracting") {
      steps.push(ACTIVE("extracting document..."));
      return steps;
    }
    steps.push(DONE("extracting document..."));
    for (const p of prog) {
      steps.push({ ...DONE(`chunk ${p.index}/${p.total}: ${p.found} pii found`), ...(p.error ? { glyph: "[!]", kind: "err" } : {}) });
    }
    const total = prog[0]?.total || null;
    const lastIdx = prog.length;
    if (!done) {
      if (stage === "detecting" && !total) {
        steps.push(ACTIVE("detecting pii"));
      } else if (stage === "detecting" && lastIdx < total) {
        steps.push(ACTIVE(`chunk ${lastIdx + 1}/${total}: detecting pii`));
        for (let i = lastIdx + 2; i <= total; i++) steps.push(PENDING(`chunk ${i}/${total}: pending`));
      } else if (data.community_busy === "plan") {
        const rows = Number(data.community_rows || 0);
        steps.push(ACTIVE(`Family Graph: matching ${rows ? rows.toLocaleString() + " roster rows" : "the roster"} to community ids (a large roster can take a minute or two)`));
      } else {
        steps.push(ACTIVE("building replacement map"));
      }
      return steps;
    }
    steps.push(DONE("building replacement map"));
    const cs = (data.preview && data.preview.community && data.preview.community.status) || "off";
    if (cs === "ready") steps.push(DONE("Family Graph: community ids planned"));
    else if (cs === "none") steps.push(DONE("Family Graph: no people found for community ids"));
    else if (cs === "error") steps.push(ERR("Family Graph: unavailable - see COMMUNITY IDS below"));
    steps.push(DONE("preparing preview"));
    return steps;
  }

  function renderSteps(hostId, steps) {
    const host = $(hostId);
    host.innerHTML = "";
    for (const s of steps) {
      const div = create("div", { class: `step ${s.kind || "pending"}` });
      div.append(create("span", { class: "glyph" }, [document.createTextNode(s.glyph)]));
      const t = create("span", { class: "text" }, [document.createTextNode(s.text)]);
      if (s.blink) t.append(create("span", { class: "blink" }));
      div.append(t);
      host.append(div);
    }
  }
  function renderDetectionSteps(steps) { renderSteps("progress-detection", steps); }

  function renderPreview(prev) {
    if (!prev) return;
    show($("lbl-preview"));
    show($("block-preview"));
    hide($("confirm-error"));
    if (prev.community && prev.community.status !== "off") loadCommunity();
    else { hide($("block-community")); state.communityPending = 0; paintConfirm(); }
    $("prev-entities").textContent = prev.entities;
    renderTypeToggles(prev.counts || {});
    const kept = prev.kept_amounts || 0;
    $("prev-amounts").textContent = kept
      ? `${kept} amount-like value(s) the model tagged FINANCIAL/ID (gifts, totals, prices) are kept as original text. If any is a real account or ID number, add it under CUSTOM TERMS and detect again.`
      : "";
    $("prev-amounts").classList.toggle("hidden", !kept);

    const body = $("preview-body");
    body.innerHTML = "";
    const text = prev.text_head || "";
    let cursor = 0;
    for (const span of (prev.spans || [])) {
      if (span.start > cursor) {
        body.append(document.createTextNode(text.slice(cursor, span.start)));
      }
      const ph = create("span", {
        class: "placeholder",
        title: `Original: ${span.original}`,
        "data-original": span.original,
        "data-tag": span.placeholder.replace(/^\[|\]$/g, "").split("_")[0],
      });
      ph.textContent = span.placeholder;
      // A redraw (after ASK FAMILY GRAPH AGAIN) keeps the operator's choices visible.
      if (state.deselected.has(span.original) || state.deselectedTypes.has(ph.dataset.tag)) {
        ph.classList.add("deselected");
      }
      ph.addEventListener("click", () => {
        const orig = ph.dataset.original;
        if (state.deselected.has(orig)) {
          state.deselected.delete(orig);
          ph.classList.remove("deselected");
        } else {
          state.deselected.add(orig);
          ph.classList.add("deselected");
        }
      });
      body.append(ph);
      cursor = span.end;
    }
    if (cursor < text.length) body.append(document.createTextNode(text.slice(cursor)));
    if (prev.truncated) {
      body.append(create("div", { class: "muted", style: "margin-top:12px;" },
        [document.createTextNode(`Showing first 10,000 of ${prev.char_count} characters. All detected PII will be scrubbed regardless of scroll position.`)]));
    }
  }

  function renderTypeToggles(counts) {
    const host = $("prev-types");
    host.innerHTML = "";
    for (const tag of Object.keys(counts).sort()) {
      const b = create("button", { type: "button", class: "btn secondary sm", "data-tag": tag });
      const paint = () => {
        const on = !state.deselectedTypes.has(tag);
        b.setAttribute("aria-pressed", String(on));
        b.textContent = `[${on ? "x" : " "}] ${tag} ${counts[tag]}`;
        b.title = on ? `Click to keep every ${tag} value as original text` : `Click to replace every ${tag} value again`;
        document.querySelectorAll(`#preview-body .placeholder[data-tag="${tag}"]`).forEach((p) => {
          p.classList.toggle("deselected", !on || state.deselected.has(p.dataset.original));
        });
      };
      b.addEventListener("click", () => {
        if (state.deselectedTypes.has(tag)) state.deselectedTypes.delete(tag);
        else state.deselectedTypes.add(tag);
        paint();
      });
      host.append(b);
      paint();
    }
  }

  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

  // Buttons that start another Family Graph call or change a decision are
  // disabled while one is running (the server refuses them anyway).
  function setCommunityBusy(busy) {
    state.communityBusy = busy;
    const sel = "#btn-community-retry, #btn-community-skip, #community-review button, #community-all button";
    document.querySelectorAll(sel).forEach((b) => { b.disabled = busy; });
    if (busy) $("btn-confirm").disabled = true;
    else paintConfirm();
  }

  async function confirmScrub() {
    if (!state.sessionId) return;
    const sid = state.sessionId;
    const btn = $("btn-confirm");
    btn.disabled = true;
    btn.textContent = "[ CONFIRMING... ]";
    hide($("confirm-error"));
    // Family Graph writes the community ids first, before anything is
    // scrubbed - a large roster can take a minute or two.
    const cm = state.community;
    if (cm && (cm.status === "ready" || cm.status === "commit_unknown") && !state.deselectedTypes.has("PERSON")) {
      const rows = new Set((cm.items || []).map((i) => `${i.table}:${i.sheet_row}`)).size;
      renderSteps("confirm-progress", [
        ACTIVE(`Family Graph: writing community ids for ${rows.toLocaleString()} roster rows (a large roster can take a minute or two)`),
        PENDING("applying replacements"),
      ]);
      show($("confirm-progress"));
      setCommunityBusy(true);
    }
    const writes = cm && (cm.status === "ready" || cm.status === "commit_unknown") && !state.deselectedTypes.has("PERSON");
    if (writes && !confirm("This saves the people and households of this file to Family Graph. Matching so far was a dry run.\n\nOK saves them. Cancel changes nothing - you can also continue without community ids.")) {
      confirmFailed("Nothing was written to Family Graph and nothing was scrubbed.", null);
      return;
    }
    try {
      await api(`/api/anonymize/${sid}/confirm`, {
        method: "POST",
        body: JSON.stringify({ deselected: [...state.deselected], deselected_types: [...state.deselectedTypes],
                               approve_family_graph_write: !!writes }),
      });
    } catch (exc) {
      if (exc.status === undefined) {
        // The browser gave up waiting (some stop at 60 s) - the server may
        // still be working. Ask it what happened instead of guessing.
        await awaitConfirmOutcome(sid);
        return;
      }
      confirmFailed(exc.message, exc.body && exc.body.community);
      return;
    }
    startScrubView();
  }

  function confirmFailed(message, view) {
    const btn = $("btn-confirm");
    btn.textContent = "[ CONFIRM AND SCRUB ]";
    hide($("confirm-progress"));
    const err = $("confirm-error");
    err.textContent = `[!] ${message}`;
    show(err);
    setCommunityBusy(false);
    if (view) renderCommunity(view);
    else paintConfirm();
  }

  async function awaitConfirmOutcome(sid) {
    for (let i = 0; i < 2400; i++) {             // up to an hour; a real answer ends it sooner
      await sleep(1500);
      if (state.sessionId !== sid) return;       // cancelled / new file
      let r;
      try { r = await api(`/api/anonymize/${sid}/results`); }
      catch (exc) {
        if (exc.status === 404) { confirmFailed("This file's session ended. Upload it again.", null); return; }
        continue;                                // app briefly unreachable - keep asking
      }
      if (r.scrub_started || (r.scrub_steps || []).length || r.verify_result || r.error) {
        startScrubView();
        return;
      }
      if (r.community_busy) continue;            // Family Graph is still writing
      let view = null;
      try { view = await api(`/api/anonymize/${sid}/community`); } catch {}
      // Never tell the operator a repeat is harmless here: if a commit went
      // out, the server has locked this file's choices and says so.
      confirmFailed((view && view.commit_error)
        || "The connection dropped before this app answered. Nothing was scrubbed. Press CONFIRM AND SCRUB to ask again, or cancel the file.", view);
      return;
    }
    confirmFailed("Still no answer from Family Graph. Nothing was scrubbed - check that it is running, then try again.", null);
  }

  function startScrubView() {
    const btn = $("btn-confirm");
    btn.textContent = "[ CONFIRM AND SCRUB ]";
    hide($("confirm-progress"));
    state.communityBusy = false;
    hide($("lbl-preview"));
    hide($("block-preview"));
    show($("lbl-scrub"));
    show($("progress-scrub"));
    renderScrubSteps([{ glyph: "[>]", text: "applying replacements...", kind: "active", blink: true }]);

    // poll results
    if (state.polling) clearInterval(state.polling);
    state.polling = setInterval(async () => {
      try {
        const r = await api(`/api/anonymize/${state.sessionId}/results`);
        renderScrubSteps((r.scrub_steps || []).map(s => ({
          glyph: s.status === "done" ? "[x]" : s.status === "active" ? "[>]" : s.status === "err" ? "[!]" : "[ ]",
          text: s.step,
          kind: s.status,
          blink: s.status === "active",
        })));
        if (r.error) {
          clearInterval(state.polling);
          renderScrubSteps([{ glyph: "[!]", text: r.error, kind: "err" }]);
          return;
        }
        if (r.verify_result) {
          clearInterval(state.polling);
          if ((r.findings || []).length) { renderFindings(r); await refreshLog(); return; }
          renderResults(r);
          await refreshLog();
        }
      } catch {}
    }, 600);
  }

  function renderScrubSteps(steps) { renderSteps("progress-scrub", steps); }

  // ----- Findings: masked or kept with a reason, one by one -----
  const REASON_TEXT = {
    public_information: "already public",
    not_personal: "not personal information",
    needed_for_analysis: "needed for the analysis, and approved",
    checked_against_source: "checked against the original",
  };

  function renderFindings(r) {
    state.findings = new Map();                       // id -> {action, reason}
    const host = $("findings");
    host.innerHTML = "";
    for (const f of r.findings) {
      const coverage = f.type === "COVERAGE";
      const card = create("div", { class: "community-item" });
      const head = create("div", { class: "head" });
      head.textContent = coverage ? `COULD NOT READ: ${f.text}` : `${f.type}  ${f.text}`;
      const why = create("div", { class: "why" });
      why.textContent = f.why;
      const sel = create("select", { "aria-label": `decision for ${f.type} ${f.text}` });
      const opt = (v, t) => { const o = create("option", { value: v }); o.textContent = t; sel.append(o); };
      opt("", "- choose -");
      if (!coverage) opt("mask", "MASK IT EVERYWHERE");
      if (!f.blocking) for (const x of coverage ? ["checked_against_source"] : r.reasons) opt(x, coverage ? "LEAVE IT OUT - I read the original" : `KEEP - ${REASON_TEXT[x] || x}`);
      sel.addEventListener("change", () => {
        if (!sel.value) state.findings.delete(f.id);
        else state.findings.set(f.id, sel.value === "mask" ? { action: "mask" } : { action: "allow", reason: sel.value });
        card.classList.toggle("decided", !!sel.value);
        paintFindings(r.findings.length);
      });
      card.append(head, why, create("div", { class: "acts" }, [sel]));
      host.append(card);
    }
    hide($("findings-error"));
    show($("block-findings"));
    paintFindings(r.findings.length);
  }

  function paintFindings(total) {
    $("findings-meta").textContent = `${state.findings.size} of ${total} answered`;
    $("btn-findings-apply").disabled = state.findings.size !== total;
  }

  async function applyFindings() {
    $("btn-findings-apply").disabled = true;
    try {
      await api(`/api/anonymize/${state.sessionId}/resolve`, {
        method: "POST",
        body: JSON.stringify({ items: [...state.findings].map(([id, d]) => ({ id, ...d })) }),
      });
      hide($("block-findings"));
      startScrubView();
    } catch (exc) {
      $("findings-error").textContent = `[!] ${exc.message}`;
      show($("findings-error"));
      $("btn-findings-apply").disabled = false;
    }
  }

  function renderResults(r) {
    state.finished = true;
    show($("lbl-results"));
    show($("block-results"));
    const tbl = $("results-table");
    tbl.innerHTML = "";
    const rule = "─".repeat(40);
    const verified = !!(r.verify_result && r.verify_result.passed);
    const lines = [];
    lines.push({ text: rule, cls: "rule" });
    lines.push({ text: `COMPLETE: ${r.output_filename || "-"}` });
    if (verified) {
      lines.push({ text: "READY FOR APPROVED AI", cls: "verified" });
      lines.push({ text: "Checked, not certified anonymous. The facts that remain" });
      lines.push({ text: "can still point to someone. Read it before you share it." });
      const kept = (r.dispositions || []).filter((d) => d.action === "allow").length;
      if (kept) lines.push({ text: `[i] ${kept} value(s) kept by your decision`, cls: "warnline" });
      for (const c of r.coverage || []) {
        if (c.status === "removed") lines.push({ text: `[i] left out: ${c.count} ${c.what}${c.detail ? " - " + c.detail : ""}` });
      }
    } else if (r.verify_result) {
      const types = r.verify_result.map_match_types || [];
      lines.push({ text: `[!] VERIFICATION FAILED: ${r.verify_result.total_matches} original value(s) survived`, cls: "failed" });
      lines.push({ text: `MATCH TYPES: ${types.join(", ") || "-"}`, cls: "failed" });
      lines.push({ text: `The unsafe output file was deleted. Nothing was released.`, cls: "failed" });
    }
    lines.push({ text: rule, cls: "rule" });
    const counts = r.counts || {};
    const keys = Object.keys(counts).sort();
    for (const k of keys) {
      lines.push({ text: padRight(k, 12) + padRight(`${counts[k]} replacements`, 18) });
    }
    if (keys.length) {
      lines.push({ text: rule, cls: "rule" });
      lines.push({ text: padRight("TOTAL", 12) + `${r.totals.entities} entities    ${r.totals.replacements} replacements` });
      lines.push({ text: rule, cls: "rule" });
    }
    const cm = r.community;
    if (cm && cm.status === "committed") {
      // Counted by outcome (an id that existed, or one minted now), one per
      // distinct person - Family Graph's summary files a decided review
      // item under "review" even when it minted a new id.
      const p = cm.people || {}, f = cm.households || {};
      const num = (n) => String(n || 0).padStart(5);
      lines.push({ text: "COMMUNITY IDS (FAMILY GRAPH)" });
      lines.push({ text: padRight("PEOPLE", 12) + `${num(p.known)} known   ${num(p.new)} new   ${num(p.skipped)} skipped` });
      lines.push({ text: padRight("HOUSEHOLDS", 12) + `${num(f.known)} known   ${num(f.new)} new` });
      lines.push({ text: `IMPORT RUN: ${(cm.import_runs || []).join(", ") || "-"}`, cls: "rule" });
      lines.push({ text: rule, cls: "rule" });
    } else if (cm && cm.status === "skipped") {
      lines.push({ text: "COMMUNITY IDS: not used for this file", cls: "rule" });
      lines.push({ text: rule, cls: "rule" });
    }
    for (const l of lines) {
      const div = create("div", l.cls ? { class: l.cls } : {});
      div.textContent = l.text;
      tbl.append(div);
    }

    $("btn-dl-file").disabled = !verified;
    $("btn-dl-key").disabled = !verified;
    $("btn-view-text").disabled = !verified;
    if ($("btn-push-github")) $("btn-push-github").disabled = !verified;
    state.keyName = r.key_filename;
    // Reset the view-on-screen panel for each new run, then show the verified
    // output straight away - seeing it is the next step in the flow.
    hide($("block-screen-text"));
    $("screen-text").value = "";
    if (verified) loadScreenText(false);

    if ((r.formula_warnings || []).length) {
      const w = create("div", { class: "note" }, [document.createTextNode(
        `[!] ${r.formula_warnings.length} formula(s) reference PII strings. Review before sharing.`)]);
      $("block-results").append(w);
    }
  }

  function padRight(s, n) { return s + " ".repeat(Math.max(0, n - s.length)); }

  // ----- Community ids (Family Graph) -----
  async function loadFamilyGraph() {
    try {
      const s = await api("/api/familygraph");
      $("btn-toggle-familygraph").textContent = s.configured ? "[ FAMILY GRAPH: ON ]" : "[ FAMILY GRAPH: OFF ]";
      $("fg-url").value = s.base_url || "http://127.0.0.1:3500";
      $("fg-key").value = "";
      $("fg-key").placeholder = s.key_set ? "key saved - leave blank to keep (a new URL needs it again)" : "sk_... (from Family Graph)";
      $("fg-category").value = s.category || "other";
      $("fg-status").textContent = s.configured
        ? "Connected. Spreadsheets will get community ids."
        : "Not connected. Spreadsheets get the normal per-value tokens.";
      return s;
    } catch { return null; }
  }

  async function saveFamilyGraph() {
    const payload = { base_url: $("fg-url").value.trim(), category: $("fg-category").value };
    if ($("fg-key").value.trim()) payload.api_key = $("fg-key").value.trim();
    await api("/api/familygraph", { method: "POST", body: JSON.stringify(payload) });
    await loadFamilyGraph();
  }

  async function loadCommunity() {
    if (!state.sessionId) return;
    try {
      renderCommunity(await api(`/api/anonymize/${state.sessionId}/community`));
    } catch (exc) {
      const err = $("community-error");
      err.textContent = `[!] ${exc.message}`;
      show(err);
    }
  }

  function paintConfirm() {
    const btn = $("btn-confirm");
    const n = state.communityPending || 0;
    btn.disabled = n > 0 || !!state.communityBusy;
    btn.title = state.communityBusy ? "Family Graph is still working"
      : n > 0 ? `${n} person/household decision(s) needed above` : "";
  }

  function communityCounts(items, decisions) {
    const c = { person: { known: 0, new: 0, need: 0, decided: 0 }, family: { known: 0, new: 0, need: 0, decided: 0 } };
    for (const i of items) {
      const b = c[i.kind];
      if (i.action === "review") {
        if (decisions[i.key]) b.decided += 1; else b.need += 1;
      } else if (i.action === "matched") b.known += 1;
      else if (i.action === "new") b.new += 1;
    }
    return c;
  }

  function renderCommunity(view) {
    state.community = view;
    const block = $("block-community");
    if (!view || view.status === "off") {
      hide(block);
      state.communityPending = 0;
      paintConfirm();
      return;
    }
    show(block);
    const err = $("community-error"), note = $("community-note");
    hide(err); hide(note);
    $("community-review").innerHTML = "";
    $("community-all").innerHTML = "";
    const sum = $("community-summary");
    sum.innerHTML = "";
    const retry = $("btn-community-retry"), skip = $("btn-community-skip"), all = $("btn-community-all");

    if (view.status === "error") {
      err.textContent = `[!] ${view.error || "Family Graph unavailable"}\n    Check that Family Graph is running and ask again, or continue without community ids.`;
      show(err); show(retry); show(skip); hide(all);
      skip.textContent = "[ CONTINUE WITHOUT COMMUNITY IDS ]";
      state.communityPending = 1;          // confirm stays blocked until a choice
      paintConfirm();
      return;
    }
    if (view.status === "commit_unknown") {
      // A commit went out and no answer came back. Family Graph may have
      // written it, so the choices are locked: the only ways forward are
      // the same request again (CONFIRM) or cancelling the file.
      err.textContent = `[!] ${view.commit_error || "Family Graph may already hold this file's commit."}`;
      show(err); hide(retry); hide(skip); hide(all);
      note.textContent = "Choices locked. CONFIRM AND SCRUB sends the identical request again; nobody is written twice.";
      show(note);
      state.communityPending = 0;
      paintConfirm();
      return;
    }
    if (view.status === "none") {
      note.textContent = `No people found for community ids (${view.reason || "no name columns"}). The normal tokens apply.`;
      show(note); hide(retry); hide(skip); hide(all);
      state.communityPending = 0;
      paintConfirm();
      return;
    }
    if (view.status === "skipped") {
      note.textContent = `Continuing without community ids - ${view.reason || "operator choice"}.`;
      show(note); hide(all); show(retry);
      skip.textContent = "[ USE COMMUNITY IDS ]";
      show(skip);
      state.communityPending = 0;
      paintConfirm();
      return;
    }

    // ready
    show(retry); show(all); show(skip);
    skip.textContent = "[ CONTINUE WITHOUT COMMUNITY IDS ]";
    const items = view.items || [];
    const decisions = view.decisions || {};
    const c = communityCounts(items, decisions);
    const line = (label, b) => padRight(label, 12) +
      `${String(b.known).padStart(5)} known   ${String(b.new).padStart(5)} new   ` +
      `${String(b.need).padStart(4)} need you${b.decided ? `   ${b.decided} decided` : ""}`;
    const lines = [line("PEOPLE", c.person), line("HOUSEHOLDS", c.family)];
    // New people who share a name with someone already known, told apart by
    // Family Graph's rules without asking (a count only).
    const toldApart = Number((view.summary && view.summary.told_apart) || 0);
    if (toldApart > 0) lines.push(padRight("", 12) + `${String(toldApart).padStart(5)} told apart automatically`);
    for (const t of lines) {
      const d = create("div");
      d.textContent = t;
      sum.append(d);
    }
    const reviews = items.filter((i) => i.action === "review");
    const host = $("community-review");
    for (const item of reviews) host.append(reviewCard(item, decisions[item.key]));
    if (!reviews.length) {
      const d = create("div", { class: "note-plain" });
      d.textContent = "Every person and household was matched or is new. Nothing needs you.";
      host.append(d);
    }
    renderEveryone(items, decisions);
    state.communityPending = view.pending || 0;
    if (state.communityBusy) setCommunityBusy(true);   // freshly drawn buttons too
    else paintConfirm();
  }

  function idShort(id) { return id ? `${id.slice(0, 5)}…${id.slice(-4)}` : "(new in this file)"; }

  // "0:3:1" (Family Graph's key for an earlier person or household on this
  // upload) -> "row 5", the spreadsheet row the operator can see.
  function sheetRowOf(ref) {
    const items = (state.community && state.community.items) || [];
    const hit = items.find((i) => i.key === ref);
    return hit ? `row ${hit.sheet_row}` : "earlier in this file";
  }

  // Someone first seen earlier in this same file has no id yet (Family Graph
  // issues it on commit), so a candidate like that is named by its row.
  function newInFile(ref) {
    const items = (state.community && state.community.items) || [];
    const hit = ref ? items.find((i) => i.key === ref) : null;
    return hit ? `(new in this file, row ${hit.sheet_row})` : "(new in this file)";
  }

  function candidateText(cand, kind) {
    const who = kind === "person"
      ? [cand.given_name, cand.family_name, cand.suffix].filter(Boolean).join(" ")
      : (cand.display_name || "household");
    const bits = [];
    if (kind === "person") {
      if (cand.role) bits.push(cand.role);
      if (cand.date_of_birth) bits.push(`born ${cand.date_of_birth}`);
      if (cand.grade) bits.push(`grade ${cand.grade}`);
      if (cand.family && cand.family.display_name) bits.push(`household: ${cand.family.display_name}`);
      if (cand.status === "archived") bits.push("ARCHIVED");
      if (typeof cand.confidence === "number") bits.push(`${Math.round(cand.confidence * 100)}%`);
      if (cand.reasons && cand.reasons.length) bits.push(cand.reasons.map((x) => x.replace(/_/g, " ")).join(", "));
    } else {
      if (cand.status === "archived") bits.push("ARCHIVED");
      const names = (cand.members || []).map((m) => m.name).filter(Boolean);
      if (names.length) bits.push(`members: ${names.join(", ")}`);
    }
    return { who, rest: bits.join(" · ") };
  }

  function reviewCard(item, decision) {
    const card = create("div", { class: `community-item${decision ? " decided" : ""}`, "data-key": item.key });
    const head = create("div", { class: "head" });
    const role = item.kind === "person" ? (item.role || "person") : "household";
    head.textContent = `[${decision ? "x" : "?"}] ROW ${item.sheet_row}  ${item.kind === "person" ? "PERSON" : "HOUSEHOLD"}  ${item.label}  (${role})` +
      (item.date_of_birth ? `  born ${item.date_of_birth}` : "");
    card.append(head);
    const why = create("div", { class: "why" });
    why.textContent = (item.review_reasons || []).map(reviewWhy).join(" · ");
    card.append(why);

    if (decision) {
      const done = create("div", { class: "done" });
      const t0 = String(decision.target || "").toUpperCase();
      const target = decision.target
        ? (item.candidates || []).find((c) =>
            [c.community_id, c.sheet_ref].some((r) => r && String(r).toUpperCase() === t0))
        : null;
      done.textContent = decision.action === "attach"
        ? `-> SAME AS ${target ? candidateText(target, item.kind).who : ""} ${/^[IF]/i.test(decision.target) ? idShort(decision.target) : newInFile(decision.target)}`
        : decision.action === "create" ? `-> A DIFFERENT ${item.kind === "person" ? "PERSON" : "HOUSEHOLD"} (new id)` : "-> NOT A PERSON (no id)";
      const undo = create("button", { type: "button", class: "btn secondary sm", onclick: () => decide(item.key, "undo") });
      undo.textContent = "[ UNDO ]";
      card.append(create("div", { class: "acts" }, [done, undo]));
      return card;
    }

    for (const cand of item.candidates || []) {
      const t = candidateText(cand, item.kind);
      const desc = create("span", { class: "desc" });
      const b = create("b");
      b.textContent = t.who;
      desc.append(b, document.createTextNode(`  ${cand.community_id ? idShort(cand.community_id) : newInFile(cand.sheet_ref)}\n${t.rest}`));
      // No id yet (new earlier in this file): the decision names its row key
      // ("0:3:1" / "0:3:family") and Family Graph resolves it on commit.
      const ref = cand.community_id || cand.sheet_ref;
      const parts = [desc];
      if (ref) {
        const same = create("button", { type: "button", class: "btn sm", onclick: () => decide(item.key, "attach", ref) });
        same.textContent = item.kind === "person" ? "[ SAME PERSON ]" : "[ SAME HOUSEHOLD ]";
        parts.push(same);
      }
      card.append(create("div", { class: "cand" }, parts));
    }
    const acts = create("div", { class: "acts" });
    const neu = create("button", { type: "button", class: "btn secondary sm", onclick: () => decide(item.key, "create") });
    neu.textContent = item.kind === "person" ? "[ NEW PERSON ]" : "[ NEW HOUSEHOLD ]";
    acts.append(neu);
    if (item.kind === "person") {
      const skip = create("button", { type: "button", class: "btn secondary sm", onclick: () => decide(item.key, "skip") });
      skip.textContent = "[ NOT A PERSON ]";
      acts.append(skip);
    }
    card.append(acts);
    return card;
  }

  function renderEveryone(items, decisions) {
    const host = $("community-all");
    host.innerHTML = "";
    for (const i of items) {
      const row = create("div", { class: "community-line" });
      const d = decisions[i.key];
      const glyph = i.action === "review" ? (d ? "[x]" : "[?]") : i.action === "matched" ? "[x]" : i.action === "new" ? "[+]" : "[-]";
      let status = i.action === "matched" ? `known ${idShort(i.community_id)}`
        : i.action === "new" ? "new" : i.action === "review" ? (d ? "decided" : "needs you") : i.action;
      if (i.same_as) status = `same as ${sheetRowOf(i.same_as)}`;
      if (i.matched && i.matched.via === "household") status += " (household)";
      if (i.told_apart) status += " (told apart)";
      const text = create("span");
      text.textContent = `${glyph} ROW ${String(i.sheet_row).padEnd(5)} ${i.kind === "person" ? "   " : "HH "} ${padRight(i.label, 28)} ${status}`;
      row.append(text, create("span", { class: "grow" }));
      if (i.kind === "person" && i.action === "matched" && !i.same_as && !d) {
        const no = create("button", { type: "button", class: "btn secondary sm", onclick: () => decide(i.key, "create") });
        no.textContent = "[ NOT THE SAME ]";
        no.title = "Family Graph matched this row to an existing person. Use this if that is wrong.";
        row.append(no);
      } else if (d && i.action !== "review") {
        const undo = create("button", { type: "button", class: "btn secondary sm", onclick: () => decide(i.key, "undo") });
        undo.textContent = "[ UNDO ]";
        row.append(undo);
      }
      host.append(row);
    }
  }

  async function decide(key, action, target) {
    try {
      await api(`/api/anonymize/${state.sessionId}/community/decide`, {
        method: "POST", body: JSON.stringify({ key, action, target }),
      });
    } catch (exc) {
      alert(`Could not record that: ${exc.message}`);
    }
    const wasOpen = !$("community-all").classList.contains("hidden");
    await loadCommunity();
    if (wasOpen) show($("community-all"));
  }

  function resetAnonymizeFlow() {
    state.sessionId = null;
    state.finished = false;
    state.preview = null;
    state.community = null;
    state.communityPending = 0;
    state.communityBusy = false;
    state.deselected.clear();
    state.deselectedTypes.clear();
    hide($("block-community"));
    hide($("community-progress"));
    hide($("confirm-progress"));
    hide($("confirm-error"));
    $("btn-confirm").disabled = false;
    $("btn-confirm").textContent = "[ CONFIRM AND SCRUB ]";
    if (state.polling) clearInterval(state.polling);
    state.polling = null;
    hide($("lbl-detection"));
    hide($("progress-detection"));
    $("progress-detection").innerHTML = "";
    hide($("lbl-preview"));
    hide($("block-preview"));
    hide($("lbl-scrub"));
    hide($("progress-scrub"));
    $("progress-scrub").innerHTML = "";
    hide($("lbl-results"));
    hide($("block-results"));
    if (GITHUB) hide($("panel-push"));
    hide($("block-findings"));
    state.findings = new Map();
    hide($("block-screen-text"));
    $("screen-text").value = "";
  }

  async function cancelSession() {
    if (state.sessionId) {
      try { await api(`/api/anonymize/${state.sessionId}/cancel`, { method: "POST" }); } catch {}
    }
    resetAnonymizeFlow();
    state.anonFile = null;
    // reset drop zone
    const z = $("dropzone");
    z.classList.remove("loaded");
    z.innerHTML = `<div>&gt; DROP FILE HERE</div><div class="sub">&nbsp;&nbsp;or [ BROWSE ]</div>`;
    const inp = document.createElement("input");
    inp.type = "file"; inp.id = "file-input"; inp.style.display = "none";
    z.append(inp);
    rebindDropzones();
    $("btn-detect").disabled = true;
  }

  // ----- On-screen anonymized output -----
  async function loadScreenText(focus) {
    if (!state.sessionId) return;
    try {
      const data = await api(`/api/anonymize/${state.sessionId}/text`);
      setTabular($("screen-text"), data.filename);
      $("screen-text").value = data.text;
      $("screen-text-meta").textContent =
        `${data.char_count.toLocaleString()} chars · re-extracted from ${data.filename}`;
      show($("block-screen-text"));
      if (focus) { $("screen-text").focus(); $("screen-text").select(); }
    } catch (exc) {
      alert(`Could not load text: ${exc.message}`);
    }
  }

  // Spreadsheet output reads as one row per line; wrapping splits rows.
  function setTabular(textarea, filename) {
    const tabular = /\.(xlsx|xls|ods|csv)$/i.test(filename || "");
    textarea.setAttribute("wrap", tabular ? "off" : "soft");
    textarea.classList.toggle("tabular", tabular);
  }

  async function copyText(text, btn) {
    let ok = false;
    try {
      await navigator.clipboard.writeText(text);
      ok = true;
    } catch {
      // Fallback for browsers that block the async clipboard API.
      const ta = document.createElement("textarea");
      ta.value = text;
      ta.setAttribute("readonly", "");
      ta.style.position = "fixed"; ta.style.opacity = "0";
      document.body.append(ta);
      ta.select();
      try { ok = document.execCommand("copy"); } catch { ok = false; }
      ta.remove();
    }
    const original = btn.textContent;
    btn.textContent = ok ? "[ COPIED ]" : "[ COPY FAILED ]";
    setTimeout(() => { btn.textContent = original; }, 1200);
  }

  // ----- Unanonymize flow -----
  async function loadKeys() {
    let data;
    try {
      data = await api("/api/keys");
    } catch (exc) {
      $("key-list").textContent = `could not load keys: ${exc.message}`;
      return;
    }
    state.keys = data.keys || [];
    const names = new Set(state.keys.map((k) => k.name));
    // Nothing is preselected: a key opens real names, so picking it is a choice.
    for (const n of [...state.keysSelected]) if (!names.has(n)) state.keysSelected.delete(n);
    const old = state.keys.filter((k) => !k.encrypted).length;
    const backups = data.plaintext_backups || 0;
    $("keys-migrate").classList.toggle("hidden", !(old || backups));
    $("btn-keys-migrate").classList.toggle("hidden", !old);
    $("btn-keys-delete-old").classList.toggle("hidden", !backups);
    $("keys-migrate-text").textContent = old
      ? `[!] ${old} key(s) from an older version are stored unencrypted.`
      : backups ? `[!] ${backups} unencrypted original(s) are kept in keys/plaintext-backup. Try a restore first, then delete them.` : "";
    if (data.locked) $("key-list").textContent = "The vault is locked.";
    else renderKeys();
  }

  function renderKeys() {
    const host = $("key-list");
    host.innerHTML = "";
    if (!state.keys.length) {
      host.append(create("div", { class: "empty" }, [document.createTextNode(
        "No keys yet. Anonymize a file first, or [ IMPORT KEY FILE ] from another machine.")]));
    }
    for (const k of state.keys) {
      const cb = create("input", { type: "checkbox", "data-name": k.name, "aria-label": `use key ${k.name}` });
      cb.checked = state.keysSelected.has(k.name);
      cb.addEventListener("change", () => {
        if (cb.checked) state.keysSelected.add(k.name); else state.keysSelected.delete(k.name);
        updateKeysMeta();
      });
      const info = create("div", {}, [
        create("div", { class: "file" }, [document.createTextNode(k.original_filename || k.name)]),
        create("div", { class: "meta" }, [document.createTextNode(
          `${(k.created_at || k.modified || "").replace("T", " ").replace("Z", "")} · ${k.name}`)]),
      ]);
      const count = create("div", { class: "count" }, [document.createTextNode(
        `${Number(k.ids).toLocaleString()} ids`)]);
      if (k.format === "legacy") {
        count.append(create("span", { class: "legacy" }, [document.createTextNode("[LEGACY 4-CHAR]")]));
      }
      if (!k.encrypted) {
        count.append(create("span", { class: "legacy" }, [document.createTextNode("[UNENCRYPTED]")]));
      }
      const row = create("label", { class: "key-row" }, [cb, info, count]);
      host.append(row);
    }
    updateKeysMeta();
  }

  function updateKeysMeta() {
    const n = state.keysSelected.size;
    $("keys-meta").textContent = `${n} of ${state.keys.length} selected`;
    maybeEnableUnanon();
  }

  function maybeEnableUnanon() {
    const haveKeys = state.keysSelected.size > 0;
    $("btn-restore-text").disabled = !(haveKeys && $("restore-input").value.trim());
    $("btn-unanonymize").disabled = !(haveKeys && state.unanon.file);
  }

  function bindUnanonymize() {
    bindDropzone("dropzone-unanon", "unanon-file-input", (file) => {
      state.unanon.file = file;
      showFileLoaded("dropzone-unanon", file);
      rebindDropzones();
      maybeEnableUnanon();
    });
    $("restore-input").addEventListener("input", maybeEnableUnanon);
    $("btn-restore-text").addEventListener("click", runRestoreText);
    $("btn-unanonymize").addEventListener("click", runUnanonymize);
    $("btn-keys-all").addEventListener("click", () => {
      for (const k of state.keys) state.keysSelected.add(k.name);
      renderKeys();
    });
    $("btn-keys-none").addEventListener("click", () => {
      state.keysSelected.clear();
      renderKeys();
    });
    $("btn-key-import").addEventListener("keydown", (e) => {
      if (e.key === "Enter" || e.key === " ") { e.preventDefault(); $("key-import-input").click(); }
    });
    $("key-import-input").addEventListener("change", async (e) => {
      const f = e.target.files && e.target.files[0];
      e.target.value = "";
      if (!f) return;
      const fd = new FormData();
      fd.append("key", f);
      if ((await f.slice(0, 4096).text()).includes("docanon-export")) {
        const p = await askPassphrase("[ IMPORT KEY ]", "This export is encrypted. Enter the passphrase it was made with.");
        if (p === null) return;
        fd.append("passphrase", p);
      }
      try {
        const resp = await fetch("/api/keys/import", { method: "POST", body: fd });
        const data = await resp.json();
        if (!resp.ok) throw new Error(data.error || "import failed");
        state.keysSelected.add(data.imported);   // an import is an explicit choice
        await loadKeys();
      } catch (exc) {
        showUnanonError(`Import failed: ${exc.message}`);
      }
      refreshLog();
    });
    $("btn-copy-restored").addEventListener("click", () =>
      copyText($("restored-text").value, $("btn-copy-restored")));
    $("btn-dl-restored-text").addEventListener("click", () => {
      const blob = new Blob([state.restoredText], { type: "text/plain;charset=utf-8" });
      const a = create("a", { href: URL.createObjectURL(blob), download: state.restoredName || "restored.txt" });
      document.body.append(a);
      a.click();
      setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 0);
    });
  }

  // More than one key opens several files at once. Ask, every time.
  function keysApproved() {
    const n = state.keysSelected.size;
    return n < 2 || confirm(`${n} keys are selected. Restoring opens the real names of all ${n} files. Does this answer really draw on more than one?`);
  }

  function showUnanonError(msg) {
    const el = $("unanon-result");
    el.textContent = `[!] ${msg}`;
    show(el);
  }

  function clearRestoreOutput() {
    hide($("unanon-result"));
    hide($("lbl-restore"));
    hide($("block-restore"));
    hide($("btn-dl-restored-file"));
    $("restore-report").innerHTML = "";
    $("restored-text").value = "";
  }

  async function runRestoreText() {
    if (!keysApproved()) return;
    clearRestoreOutput();
    const btn = $("btn-restore-text");
    btn.disabled = true;
    try {
      const data = await api("/api/unanonymize/text", {
        method: "POST",
        body: JSON.stringify({ text: $("restore-input").value, keys: [...state.keysSelected], approve_multiple: state.keysSelected.size > 1 }),
      });
      showRestored(data.text, data.report, "restored.txt", null);
    } catch (exc) {
      showUnanonError(exc.message);
    }
    maybeEnableUnanon();
    refreshLog();
  }

  async function runUnanonymize() {
    if (!keysApproved()) return;
    clearRestoreOutput();
    const fd = new FormData();
    fd.append("file", state.unanon.file);
    fd.append("keys", JSON.stringify([...state.keysSelected]));
    fd.append("approve_multiple", String(state.keysSelected.size > 1));
    const btn = $("btn-unanonymize");
    btn.disabled = true;
    try {
      const resp = await fetch("/api/unanonymize", { method: "POST", body: fd });
      const data = await resp.json();
      if (!resp.ok) throw new Error(data.error || "failed");
      const txtName = data.download_name.replace(/\.[^.]+$/, "") + ".txt";
      showRestored(data.text, data.report, txtName, data);
    } catch (exc) {
      showUnanonError(exc.message);
    }
    maybeEnableUnanon();
    refreshLog();
  }

  function showRestored(text, report, txtName, fileData) {
    state.restoredText = text || "";
    state.restoredName = txtName;
    renderRestoreReport(report, fileData);
    setTabular($("restored-text"), fileData ? fileData.download_name : "");
    $("restored-text").value = state.restoredText;
    $("restored-meta").textContent = `${state.restoredText.length.toLocaleString()} chars`;
    const link = $("btn-dl-restored-file");
    if (fileData) {
      link.href = fileData.download_url;
      link.setAttribute("download", fileData.download_name);
      link.textContent = `[ DOWNLOAD ${fileData.download_name.split(".").pop().toUpperCase()} ]`;
      show(link);
    }
    show($("lbl-restore"));
    show($("block-restore"));
    $("lbl-restore").scrollIntoView({ behavior: "smooth", block: "start" });
  }

  function renderRestoreReport(r, fileData) {
    const tbl = $("restore-report");
    tbl.innerHTML = "";
    const rule = "─".repeat(44);
    const lines = [];
    const W = 14, N = 8;
    lines.push({ text: rule, cls: "rule" });
    if (fileData) lines.push({ text: `FILE: ${fileData.download_name}` });
    const clean = r.unresolved_count === 0 && r.residual === 0;
    lines.push({
      text: `RESTORED: ${r.restored.toLocaleString()} identifier(s) -> original values`,
      cls: r.restored > 0 && clean ? "verified" : "",
    });
    lines.push({ text: `KEYS USED: ${r.keys_used.length}` });
    lines.push({ text: rule, cls: "rule" });
    const tags = Object.keys(r.by_tag || {}).sort();
    for (const t of tags) {
      lines.push({ text: padRight(t, W) + String(r.by_tag[t].toLocaleString()).padStart(N) });
    }
    if (tags.length) lines.push({ text: rule, cls: "rule" });
    if (r.restored === 0 && r.unresolved_count === 0) {
      lines.push({ text: "No identifiers found in this input.", cls: "unresolved" });
    }
    if (r.relabeled) {
      lines.push({ text: `[i] ${r.relabeled} had a different label from the AI - restored by ID`, cls: "" });
    }
    if (r.untagged) {
      lines.push({ text: `[i] ${r.untagged} appeared as a bare ID - restored by ID`, cls: "" });
    }
    if (r.legacy_ambiguous) {
      lines.push({ text: `[!] ${r.legacy_ambiguous} old 4-char ID(s) pointed at more than one value;`, cls: "unresolved" });
      lines.push({ text: `    restored to the longest. Check those names.`, cls: "unresolved" });
    }
    if (r.community_variants) {
      lines.push({ text: `[i] ${r.community_variants} person(s) are spelled differently in two keys;`, cls: "" });
      lines.push({ text: `    the newest key's spelling was used. Same person either way.`, cls: "" });
    }
    if (r.unresolved_count) {
      lines.push({ text: `[!] ${r.unresolved_count} NOT RESTORED - not in the selected keys, left as-is:`, cls: "failed" });
      const shown = r.unresolved.slice(0, 20);
      for (const tok of shown) lines.push({ text: `    ${tok}`, cls: "failed" });
      if (r.unresolved.length > shown.length) {
        lines.push({ text: `    (+${r.unresolved.length - shown.length} more)`, cls: "failed" });
      }
      lines.push({ text: `    Select more keys, or check the AI did not alter these.`, cls: "failed" });
    }
    if (r.active_content_removed) {
      lines.push({ text: "[!] The AI's file had formulas or links that reach outside. They were", cls: "unresolved" });
      lines.push({ text: "    removed, so opening it cannot send the real names anywhere.", cls: "unresolved" });
    }
    if (r.residual) {
      lines.push({ text: `[!] ${r.residual} identifier(s) could not be written back into the file.`, cls: "failed" });
      lines.push({ text: `    Use the text below, or paste the content instead.`, cls: "failed" });
    }
    if (r.unresolved_count || r.residual) lines.push({ text: rule, cls: "rule" });
    for (const l of lines) {
      const div = create("div", l.cls ? { class: l.cls } : {});
      div.textContent = l.text;
      tbl.append(div);
    }
  }

  // Re-attach dropzones after innerHTML rewrites.
  function rebindDropzones() {
    bindDropzone("dropzone", "file-input", (file) => {
      state.anonFile = file;
      showFileLoaded("dropzone", file);
      rebindDropzones();
      $("btn-detect").disabled = false;
    });
    bindDropzone("dropzone-unanon", "unanon-file-input", (file) => {
      state.unanon.file = file;
      showFileLoaded("dropzone-unanon", file);
      rebindDropzones();
      maybeEnableUnanon();
    });
  }

  // ----- Log -----
  async function refreshLog() {
    try {
      const data = await api("/api/log/tail?n=80");
      $("log-body").textContent = data.lines.join("\n");
      $("log-body").scrollTop = $("log-body").scrollHeight;
    } catch {}
  }

  // ----- Wire everything up -----
  document.addEventListener("DOMContentLoaded", async () => {
    initTheme();
    renderPiiGrid();
    rebindDropzones();
    bindUnanonymize();
    await ensureUnlocked();
    loadKeys();

    await loadEndpoints();
    if (GITHUB) await loadGithub();
    await loadFamilyGraph();
    await refreshLog();

    // Status bar buttons
    $("btn-toggle-endpoints").addEventListener("click", () => {
      $("panel-endpoints").classList.toggle("hidden");
      if (GITHUB) hide($("panel-github"));
      hide($("panel-familygraph"));
    });
    if (GITHUB) $("btn-toggle-github").addEventListener("click", () => {
      $("panel-github").classList.toggle("hidden");
      hide($("panel-endpoints"));
      hide($("panel-familygraph"));
    });
    $("btn-toggle-familygraph").addEventListener("click", () => {
      $("panel-familygraph").classList.toggle("hidden");
      hide($("panel-endpoints"));
      if (GITHUB) hide($("panel-github"));
    });

    // Family Graph connection
    $("form-familygraph").addEventListener("submit", async (e) => {
      e.preventDefault();
      try {
        await saveFamilyGraph();
        $("fg-status").textContent = "Saved. Press [ TEST ] to check the connection.";
      } catch (exc) { $("fg-status").textContent = `[!] ${exc.message}`; }
      refreshLog();
    });
    $("btn-test-fg").addEventListener("click", async () => {
      $("fg-status").textContent = "testing...";
      try {
        // Save first when anything was typed: a new key, or a new address
        // (which the server only accepts together with the key).
        const cur = await api("/api/familygraph");
        const urlChanged = $("fg-url").value.trim().replace(/\/+$/, "") !== (cur.base_url || "");
        if ($("fg-key").value.trim() || !cur.configured || urlChanged) await saveFamilyGraph();
        const r = await api("/api/familygraph/test", { method: "POST" });
        $("fg-status").textContent = r.status === "ok"
          ? "[x] Family Graph answered and accepted the key."
          : `[!] ${r.error}`;
      } catch (exc) { $("fg-status").textContent = `[!] ${exc.message}`; }
      refreshLog();
    });
    $("btn-disconnect-fg").addEventListener("click", async () => {
      if (!confirm("Disconnect Family Graph? Spreadsheets will get the normal per-value tokens.")) return;
      await api("/api/familygraph", { method: "DELETE" });
      await loadFamilyGraph();
    });

    // Community review
    $("btn-community-retry").addEventListener("click", async () => {
      const sid = state.sessionId;
      $("btn-community-retry").textContent = "[ ASKING... ]";
      renderSteps("community-progress", [
        ACTIVE("Family Graph: matching this roster again (a large roster can take a minute or two)"),
      ]);
      show($("community-progress"));
      setCommunityBusy(true);
      let view = null;
      try {
        view = await api(`/api/anonymize/${sid}/community/retry`, { method: "POST" });
      } catch (exc) {
        if (exc.status === undefined) {
          // The browser stopped waiting; the plan may still be running.
          for (let i = 0; i < 2400 && state.sessionId === sid; i++) {
            await sleep(1500);
            try {
              const v = await api(`/api/anonymize/${sid}/community`);
              if (!v.busy) { view = v; break; }
            } catch (e2) { if (e2.status === 404) break; }
          }
        } else {
          view = exc.body && exc.body.community;
          alert(`Family Graph: ${exc.message}`);
        }
      }
      hide($("community-progress"));
      $("btn-community-retry").textContent = "[ ASK FAMILY GRAPH AGAIN ]";
      setCommunityBusy(false);
      if (state.sessionId !== sid) return;
      if (view) renderCommunity(view);
      // A new plan can add guaranteed catches - the preview must show them.
      try {
        const s = await api(`/api/anonymize/${sid}/status`);
        if (s.preview && state.sessionId === sid) {
          state.preview = s.preview;
          renderPreview(s.preview);
        }
      } catch {}
      refreshLog();
    });
    $("btn-community-skip").addEventListener("click", async () => {
      const resume = state.community && state.community.status === "skipped";
      if (!resume && !confirm("Continue without community ids? Names will get the normal per-value tokens and nothing is sent to Family Graph.")) return;
      try {
        renderCommunity(await api(`/api/anonymize/${state.sessionId}/community/skip`, {
          method: "POST", body: JSON.stringify({ skip: !resume }),
        }));
      } catch (exc) { alert(exc.message); }
    });
    $("btn-community-all").addEventListener("click", () => {
      const el = $("community-all");
      el.classList.toggle("hidden");
      const open = !el.classList.contains("hidden");
      $("btn-community-all").setAttribute("aria-expanded", String(open));
      $("btn-community-all").textContent = open ? "[ HIDE EVERYONE ]" : "[ SHOW EVERYONE ]";
    });
    $("endpoint-select").addEventListener("change", async (e) => {
      await api(`/api/endpoints/${e.target.value}/select`, { method: "POST" });
      loadEndpoints();
    });

    // Endpoint manager form
    $("btn-add-endpoint").addEventListener("click", () => openEndpointForm(null));
    $("btn-cancel-endpoint").addEventListener("click", closeEndpointForm);
    $("btn-recheck-endpoints").addEventListener("click", healthCheck);
    $("ep-url").addEventListener("change", async () => {
      const isLocal = await checkLocalUrl($("ep-url").value);
      isLocal ? hide($("ep-warn")) : show($("ep-warn"));
    });
    $("btn-test-endpoint").addEventListener("click", async () => {
      const tmp = collectEndpointForm();
      if (!(await confirmNonlocal(tmp))) return;
      // Save/test flow: do a synthetic health check via the endpoint.
      try {
        const resp = await fetch("/api/endpoints", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ ...tmp, id: tmp.id || "test-temp" }),
        });
        const data = await resp.json();
        if (!resp.ok) throw new Error(data.error || "test failed");
        const r = await api("/api/endpoints/health", {
          method: "POST",
          body: JSON.stringify({ id: data.endpoint.id }),
        });
        const status = r.results[0];
        alert(status.status === "ok"
          ? `OK - ${status.model_count} models in ${status.elapsed_ms}ms`
          : `FAIL - ${status.error || status.http_status || "unreachable"}`);
        loadEndpoints();
      } catch (exc) {
        alert(`Test failed: ${exc.message}`);
      }
    });
    $("form-endpoint").addEventListener("submit", async (e) => {
      e.preventDefault();
      const payload = collectEndpointForm();
      if (!(await confirmNonlocal(payload))) return;
      try {
        await api("/api/endpoints", { method: "POST", body: JSON.stringify(payload) });
        closeEndpointForm();
        loadEndpoints();
      } catch (exc) { alert(`Save failed: ${exc.message}`); }
    });

    // GitHub manager form (developer start only)
    if (GITHUB) {
    $("btn-add-github").addEventListener("click", () => openGithubForm(null));
    $("btn-cancel-github").addEventListener("click", closeGithubForm);
    $("btn-test-github").addEventListener("click", async () => {
      const payload = collectGithubForm();
      try {
        const saved = await api("/api/github", { method: "POST", body: JSON.stringify(payload) });
        const r = await api(`/api/github/${saved.connection.id}/test`, { method: "POST" });
        alert(r.status === "ok"
          ? `OK - ${r.repo} (default: ${r.default_branch})`
          : `FAIL - ${r.error || r.http_status}`);
        loadGithub();
      } catch (exc) { alert(`Test failed: ${exc.message}`); }
    });
    $("form-github").addEventListener("submit", async (e) => {
      e.preventDefault();
      try {
        await api("/api/github", { method: "POST", body: JSON.stringify(collectGithubForm()) });
        closeGithubForm();
        loadGithub();
      } catch (exc) { alert(`Save failed: ${exc.message}`); }
    });
    }

    // SANITIZE ALL re-selects every PII type.
    $("btn-sanitize-all").addEventListener("click", () => {
      document.querySelectorAll(".pii-row input[type=checkbox]").forEach((cb) => { cb.checked = true; });
      state.sanitizeAll = true;
      updateSanitizeAllButton();
    });

    // Anonymize buttons
    $("btn-detect").addEventListener("click", () => {
      const f = state.anonFile || $("file-input")?.files?.[0];
      if (f) uploadAndDetect(f);
    });
    $("btn-confirm").addEventListener("click", confirmScrub);
    $("btn-cancel").addEventListener("click", cancelSession);
    $("btn-dl-file").addEventListener("click", () => {
      window.location.href = `/api/anonymize/${state.sessionId}/download/file`;
    });
    $("btn-dl-key").addEventListener("click", () => {
      exportKey();
    });
    $("btn-view-text").addEventListener("click", () => loadScreenText(true));
    $("btn-hide-text").addEventListener("click", () => hide($("block-screen-text")));
    $("btn-copy-text").addEventListener("click", () =>
      copyText($("screen-text").value, $("btn-copy-text")));
    $("btn-copy-ai").addEventListener("click", () =>
      copyText(`${AI_NOTE}\n\n${$("screen-text").value}`, $("btn-copy-ai")));
    if (GITHUB) {
    $("btn-push-github").addEventListener("click", () => {
      show($("panel-push"));
      const sel = $("push-conn");
      const opt = sel.options[sel.selectedIndex];
      $("push-branch").value = opt ? (opt.textContent.split("@").pop() || "main") : "main";
    });
    $("btn-close-push").addEventListener("click", () => hide($("panel-push")));
    $("btn-do-push").addEventListener("click", async () => {
      const result = $("push-result");
      result.textContent = "pushing...";
      try {
        const r = await api("/api/github/push", {
          method: "POST",
          body: JSON.stringify({
            session_id: state.sessionId,
            connection_id: $("push-conn").value,
            branch: $("push-branch").value,
            path: $("push-path").value,
            synthetic: confirm("Developer export. Does this file hold SYNTHETIC test data only?"),
          }),
        });
        result.innerHTML = `pushed - <a href="${r.html_url}" target="_blank" rel="noopener">${escapeHtml(r.path)}</a> (${r.sha?.slice(0, 7) || ""})`;
      } catch (exc) {
        result.textContent = `failed: ${exc.message}`;
      }
      refreshLog();
    });
    }
    $("btn-findings-apply").addEventListener("click", applyFindings);
    $("btn-findings-mask").addEventListener("click", () => {
      document.querySelectorAll("#findings select").forEach((s) => {
        if (s.querySelector("option[value=mask]")) { s.value = "mask"; s.dispatchEvent(new Event("change")); }
      });
    });
    $("btn-findings-cancel").addEventListener("click", cancelSession);
    $("btn-lock").addEventListener("click", async () => {
      await api("/api/vault/lock", { method: "POST" });
      window.location.href = "/";
    });
    $("btn-keys-migrate").addEventListener("click", async () => {
      if (!confirm("Encrypt the old keys? Each new copy is read back and compared first. The originals move to keys/plaintext-backup and are not deleted.")) return;
      try {
        const r = await api("/api/keys/migrate", { method: "POST", body: JSON.stringify({ consent: true }) });
        if (r.failed) showUnanonError(`${r.failed} key(s) could not be encrypted and were left as they were.`);
      } catch (exc) { showUnanonError(exc.message); }
      loadKeys();
    });
    $("btn-keys-delete-old").addEventListener("click", async () => {
      if (!confirm("Delete the unencrypted originals for good? Do this only after a restore with the encrypted keys has worked.")) return;
      await api("/api/keys/delete-plaintext", { method: "POST", body: JSON.stringify({ confirm: true }) });
      loadKeys();
    });

    // Tabs
    $("tab-anonymize").addEventListener("click", () => switchTab("anonymize"));
    $("tab-unanonymize").addEventListener("click", () => switchTab("unanonymize"));

    // Log panel buttons
    $("btn-refresh-log").addEventListener("click", refreshLog);
    $("btn-copy-log").addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText($("log-body").textContent);
      } catch {
        // fallback: select the text
        const range = document.createRange();
        range.selectNodeContents($("log-body"));
        const sel = window.getSelection();
        sel.removeAllRanges();
        sel.addRange(range);
        document.execCommand("copy");
      }
    });

    // Periodic light health check.
    setInterval(healthCheck, 30000);

    // Closing or reloading the tab mid-run must not strand the upload.
    window.addEventListener("pagehide", () => cancelUnfinished(true));
  });

  // A masked passphrase field. Resolves to null when closed.
  function askPassphrase(title, note, twice) {
    const dlg = $("dlg-pass");
    $("pass-title").textContent = title;
    $("pass-note").textContent = note;
    $("pass-1").value = $("pass-2").value = "";
    $("pass-repeat").classList.toggle("hidden", !twice);
    $("pass-1").autocomplete = twice ? "new-password" : "current-password";
    hide($("pass-error"));
    return new Promise((resolve) => {
      $("form-pass").onsubmit = (e) => {
        e.preventDefault();
        const v = $("pass-1").value;
        const bad = twice && v.length < 12 ? "Use 12 characters or more."
          : twice && v !== $("pass-2").value ? "The two entries differ." : !v ? "Enter the passphrase." : "";
        if (bad) { $("pass-error").textContent = `[!] ${bad}`; show($("pass-error")); return; }
        dlg.onclose = null;
        dlg.close();
        $("pass-1").value = $("pass-2").value = "";
        resolve(v);
      };
      $("btn-pass-cancel").onclick = () => dlg.close();
      dlg.onclose = () => resolve(null);
      dlg.showModal();
    });
  }

  // Only when a passphrase protects the vault. Everything else unlocks itself.
  async function ensureUnlocked() {
    let v = await api("/api/vault");
    let note = v.needs_setup ? "This protects the real names behind your identifiers. It cannot be recovered."
      : "Enter the passphrase to open your keys.";
    while (v.locked) {
      const pass = await askPassphrase(v.needs_setup ? "[ SET A VAULT PASSPHRASE ]" : "[ UNLOCK THE VAULT ]", note, v.needs_setup);
      if (pass === null) { note = "The app needs the vault. Enter the passphrase to go on."; continue; }
      try { v = await api("/api/vault/unlock", { method: "POST", body: JSON.stringify({ passphrase: pass }) }); }
      catch (exc) { note = `[!] ${exc.message}`; }
    }
  }

  async function exportKey() {
    const pass = await askPassphrase("[ EXPORT ENCRYPTED KEY ]", "Choose a passphrase for this export (12 characters or more). It cannot be recovered. The key opens the real names, so never give it to an AI tool.", true);
    if (pass === null) return;
    try {
      const resp = await fetch("/api/keys/export", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name: state.keyName, passphrase: pass }),
      });
      if (!resp.ok) throw new Error((await resp.json()).error || "export failed");
      const a = create("a", { href: URL.createObjectURL(await resp.blob()), download: "key-export.docanon.json" });
      document.body.append(a);
      a.click();
      setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 0);
    } catch (exc) { alert(exc.message); }
  }

  function switchTab(which) {
    if (which === "unanonymize") loadKeys();   // pick up keys from recent runs
    if (which === "anonymize") {
      $("tab-anonymize").classList.add("active");
      $("tab-anonymize").setAttribute("aria-selected", "true");
      $("tab-unanonymize").classList.remove("active");
      $("tab-unanonymize").setAttribute("aria-selected", "false");
      show($("mode-anonymize"));
      hide($("mode-unanonymize"));
    } else {
      $("tab-unanonymize").classList.add("active");
      $("tab-unanonymize").setAttribute("aria-selected", "true");
      $("tab-anonymize").classList.remove("active");
      $("tab-anonymize").setAttribute("aria-selected", "false");
      show($("mode-unanonymize"));
      hide($("mode-anonymize"));
    }
  }

  function collectEndpointForm() {
    return {
      id: $("ep-id").value || undefined,
      nickname: $("ep-nick").value,
      base_url: $("ep-url").value,
      api_style: document.querySelector("input[name=api_style]:checked").value,
      model: $("ep-model").value,
      chunk_tokens: parseInt($("ep-chunk").value || "2000", 10),
    };
  }
  function collectGithubForm() {
    return {
      id: $("gh-id").value || undefined,
      nickname: $("gh-nick").value,
      repo: $("gh-repo").value,
      branch: $("gh-branch").value,
      path: $("gh-path").value,
      token: $("gh-token").value || undefined,
    };
  }
})();
