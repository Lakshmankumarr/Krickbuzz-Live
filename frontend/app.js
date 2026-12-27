(() => {
  const MATCH_ID = "demo";
  const STORAGE_TOKEN = "krikbuzz_token";
  const STORAGE_USER = "krikbuzz_user";
  const STORAGE_SEQ = "krikbuzz_last_seq";
  const STORAGE_SNAPSHOT = "krikbuzz_cached_snapshot";

  const state = {
    token: localStorage.getItem(STORAGE_TOKEN) || null,
    user: JSON.parse(localStorage.getItem(STORAGE_USER) || "null"),
    lastSeq: parseInt(localStorage.getItem(STORAGE_SEQ) || "0", 10) || 0,
    ballsBySeq: new Map(),
    snapshot: null,
    ws: null,
    reconnectDelay: 800,
    authMode: "login",
    wicketNotifs: false,
    simPaused: false,
  };

  const $ = (id) => document.getElementById(id);

  function showToast(text, duration = 2800) {
    const el = $("toast");
    el.textContent = text;
    el.classList.remove("hidden");
    clearTimeout(el._timer);
    el._timer = setTimeout(() => el.classList.add("hidden"), duration);
  }

  function announceSR(text) {
    const el = $("sr-announcer");
    el.textContent = "";
    setTimeout(() => (el.textContent = text), 50);
  }

  function setConnStatus(status, label) {
    const badge = $("conn-badge");
    badge.className = `conn-badge ${status}`;
    badge.textContent = label;
    $("offline-banner").classList.toggle("hidden", status !== "offline");
  }

  function pillClass(label) {
    if (label === "W") return "wicket";
    if (label === "6") return "six";
    if (label === "4") return "four";
    if (label.includes("wd") || label.includes("nb")) return "extra";
    return "";
  }

  function authHeaders() {
    const h = { "Content-Type": "application/json" };
    if (state.token) h["Authorization"] = `Bearer ${state.token}`;
    return h;
  }

  // ------------------------------------------------------------------
  // Render helpers
  // ------------------------------------------------------------------
  function updateAuthUI() {
    const btn = $("auth-btn");
    const adminBar = $("admin-controls");
    if (state.user) {
      btn.textContent = `${state.user.name.split(" ")[0]} · Out`;
      adminBar.classList.toggle("hidden", state.user.role !== "admin");
    } else {
      btn.textContent = "Sign in";
      adminBar.classList.add("hidden");
    }
  }

  function renderScoreboard(snap) {
    if (!snap) return;
    const { match, scoreboard, innings_scores, active_batters, summaries } = snap;
    $("match-title").textContent = match.title;
    $("match-venue").textContent = match.venue;
    $("bat-team").textContent = scoreboard.batting_team;
    $("score-digits").textContent = `${scoreboard.runs}/${scoreboard.wickets}`;
    $("score-overs").textContent = `(${scoreboard.overs} ov)`;
    $("crr").textContent = Number(scoreboard.run_rate).toFixed(2);
    $("last-seq").textContent = String(state.lastSeq || scoreboard.last_seq || 0);

    const chase = $("chase-info");
    if (scoreboard.target && scoreboard.innings === 2) {
      chase.classList.remove("hidden");
      $("target").textContent = String(scoreboard.target);
      $("rrr").textContent = Number(scoreboard.required_run_rate || 0).toFixed(2);
    } else {
      chase.classList.add("hidden");
    }

    const i1 = innings_scores["1"];
    const i2 = innings_scores["2"];
    $("inn1-pill").textContent = `${i1.team}: ${i1.runs}/${i1.wickets} (${i1.overs})`;
    $("inn2-pill").textContent =
      i2.overs === "0.0" && scoreboard.innings === 1
        ? `${i2.team}: Yet to bat`
        : `${i2.team}: ${i2.runs}/${i2.wickets} (${i2.overs})`;
    $("inn2-pill").classList.toggle("muted", scoreboard.innings === 1 && i2.overs === "0.0");

    if (active_batters && active_batters.length) {
      $("crease-batters").textContent = active_batters
        .map((b) => `${b.name}${b.name === scoreboard.striker ? "*" : ""} ${b.runs}(${b.balls})`)
        .join(" · ");
    } else {
      $("crease-batters").textContent = `${scoreboard.striker}* · ${scoreboard.non_striker}`;
    }
    $("crease-bowler").textContent = scoreboard.bowler || "—";

    const pills = $("over-pills");
    pills.innerHTML = "";
    (scoreboard.current_over_balls || []).forEach((lbl) => {
      const span = document.createElement("span");
      span.className = `pill ${pillClass(lbl)}`;
      span.textContent = lbl;
      pills.appendChild(span);
    });

    const nextOv = scoreboard.next_predictable_over;
    const ovLbl = $("predict-over-label");
    if (nextOv) {
      ovLbl.textContent = `Inn ${scoreboard.innings} · Over ${nextOv}`;
      ovLbl.dataset.innings = String(scoreboard.innings);
      ovLbl.dataset.over = String(nextOv);
    } else {
      ovLbl.textContent = "Innings concluding…";
      delete ovLbl.dataset.over;
    }

    if (summaries && summaries.length) {
      const latest = summaries[0];
      let hl = latest.highlights;
      if (!hl && latest.highlights_json) {
        try { hl = JSON.parse(latest.highlights_json); } catch { hl = []; }
      }
      renderSummary({
        summary_text: latest.summary_text,
        highlights: hl || [],
        source: latest.source || "AI Summary",
      });
    }
  }

  function renderSummary(data) {
    const card = $("summary-card");
    card.classList.remove("hidden");
    $("summary-text").textContent = data.summary_text;
    $("summary-source").textContent = data.source || "AI Summary";
    const list = $("summary-list");
    list.innerHTML = "";
    (data.highlights || []).forEach((h) => {
      const li = document.createElement("li");
      li.textContent = h;
      list.appendChild(li);
    });
  }

  function renderBallFeed() {
    const container = $("ball-feed");
    const balls = Array.from(state.ballsBySeq.values()).sort((a, b) => b.seq - a.seq).slice(0, 40);
    $("feed-count").textContent = `${state.ballsBySeq.size} balls`;
    if (!balls.length) {
      container.innerHTML = `<div class="empty-state">Waiting for live deliveries…</div>`;
      return;
    }
    container.innerHTML = "";
    balls.forEach((b) => {
      const row = document.createElement("article");
      row.className = "ball-item";
      if (b.is_wicket) row.classList.add("wicket");
      else if (b.runs_off_bat === 4 || b.runs_off_bat === 6) row.classList.add("boundary");

      const meta = document.createElement("div");
      meta.className = "ball-meta";
      const ov = document.createElement("span");
      ov.className = "ball-ov tabular";
      ov.textContent = b.over_display || `${b.over - 1}.${b.ball_in_over}`;
      const p = document.createElement("span");
      p.className = `pill ${pillClass(b.outcome_label)}`;
      p.textContent = b.outcome_label;
      meta.append(ov, p);

      const body = document.createElement("div");
      const title = document.createElement("div");
      title.className = "ball-title";
      title.textContent = `${b.bowler} to ${b.batter} · ${b.batting_team} ${b.score.runs}/${b.score.wickets}`;
      const comm = document.createElement("div");
      comm.className = "ball-comm";
      comm.textContent = b.commentary || "Generating commentary…";
      const src = document.createElement("div");
      src.className = "ball-src";
      src.textContent = `seq #${b.seq} · ${b.commentary_source || "live"}`;
      body.append(title, comm, src);

      row.append(meta, body);
      container.appendChild(row);
    });
  }

  function renderLeaderboard(entries) {
    const el = $("leaderboard-list");
    if (!entries || !entries.length) {
      el.innerHTML = `<div class="empty-state">No scored predictions yet. Be the first!</div>`;
      return;
    }
    el.innerHTML = "";
    entries.forEach((e) => {
      const row = document.createElement("div");
      row.className = "mini-row";
      row.innerHTML = `<span><strong>#${e.rank}</strong> ${escapeHtml(e.name)} <small style="color:#94a3b8">(${e.exact_hits} exact)</small></span><span class="pts-pos tabular">${e.points} pts</span>`;
      el.appendChild(row);
    });
  }

  function renderMyPredictions(preds) {
    const el = $("my-predictions");
    if (!state.user) {
      el.innerHTML = `<div class="empty-state">Sign in to lock predictions and earn points.</div>`;
      return;
    }
    if (!preds || !preds.length) {
      el.innerHTML = `<div class="empty-state">No predictions submitted yet.</div>`;
      return;
    }
    el.innerHTML = "";
    preds.slice(0, 6).forEach((p) => {
      const row = document.createElement("div");
      row.className = "mini-row";
      const badge =
        p.status === "scored"
          ? `<span class="pts-pos">+${p.points} pts</span> <small style="color:#94a3b8">(${p.actual_runs} runs)</small>`
          : `<span style="color:#fbbf24">Locked</span>`;
      row.innerHTML = `<span>Inn ${p.innings} Ov ${p.over} · <strong>${p.bucket}</strong></span><span>${badge}</span>`;
      el.appendChild(row);
    });
  }

  function appendChatMessage(msg) {
    const el = $("chat-messages");
    if (el.querySelector(".empty-state")) el.innerHTML = "";
    const div = document.createElement("div");
    div.className = "chat-msg";
    const author = document.createElement("span");
    author.className = `chat-author ${msg.user_role === "admin" ? "admin" : ""}`;
    author.textContent = `${msg.user_name}:`;
    const txt = document.createElement("span");
    txt.textContent = ` ${msg.text}`;
    div.append(author, txt);
    el.appendChild(div);
    el.scrollTop = el.scrollHeight;
  }

  function escapeHtml(str) {
    return String(str).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  }

  // ------------------------------------------------------------------
  // Data fetching
  // ------------------------------------------------------------------
  async function loadSnapshot() {
    try {
      const res = await fetch(`/api/matches/${MATCH_ID}`);
      if (!res.ok) throw new Error("Failed to load match");
      const snap = await res.json();
      state.snapshot = snap;
      localStorage.setItem(STORAGE_SNAPSHOT, JSON.stringify(snap));
      renderScoreboard(snap);
      (snap.recent_balls || []).forEach((b) => {
        state.ballsBySeq.set(b.seq, b);
        if (b.seq > state.lastSeq) state.lastSeq = b.seq;
      });
      localStorage.setItem(STORAGE_SEQ, String(state.lastSeq));
      renderBallFeed();
    } catch {
      const cached = localStorage.getItem(STORAGE_SNAPSHOT);
      if (cached) {
        state.snapshot = JSON.parse(cached);
        renderScoreboard(state.snapshot);
        setConnStatus("offline", "Offline");
      }
    }
  }

  async function loadLeaderboard() {
    try {
      const res = await fetch(`/api/matches/${MATCH_ID}/leaderboard`);
      if (res.ok) renderLeaderboard((await res.json()).leaderboard);
    } catch {}
  }

  async function loadMyPredictions() {
    if (!state.token) {
      renderMyPredictions([]);
      return;
    }
    try {
      const res = await fetch(`/api/matches/${MATCH_ID}/predictions/me`, { headers: authHeaders() });
      if (res.ok) renderMyPredictions((await res.json()).predictions);
    } catch {}
  }

  async function loadChat() {
    try {
      const res = await fetch(`/api/matches/${MATCH_ID}/chat?limit=40`);
      if (res.ok) {
        const msgs = (await res.json()).messages || [];
        $("chat-messages").innerHTML = "";
        if (!msgs.length) {
          $("chat-messages").innerHTML = `<div class="empty-state">No chat messages yet. Say hello!</div>`;
        } else {
          msgs.forEach(appendChatMessage);
        }
      }
    } catch {}
  }

  // ------------------------------------------------------------------
  // WebSocket with Reconnect Replay (since=<lastSeq>)
  // ------------------------------------------------------------------
  function connectWS() {
    const proto = location.protocol === "https:" ? "wss" : "ws";
    const url = `${proto}://${location.host}/ws?matchId=${MATCH_ID}&since=${state.lastSeq}`;
    setConnStatus("connecting", "Syncing…");

    const ws = new WebSocket(url);
    state.ws = ws;

    ws.onopen = () => {
      state.reconnectDelay = 800;
      setConnStatus("live", "Live");
    };

    ws.onmessage = (event) => {
      let msg;
      try { msg = JSON.parse(event.data); } catch { return; }

      if (msg.type === "ball") {
        const isNew = !state.ballsBySeq.has(msg.seq);
        state.ballsBySeq.set(msg.seq, msg);
        if (msg.seq > state.lastSeq) {
          state.lastSeq = msg.seq;
          localStorage.setItem(STORAGE_SEQ, String(state.lastSeq));
        }
        renderBallFeed();
        $("last-seq").textContent = String(state.lastSeq);
        $("bat-team").textContent = msg.batting_team;
        $("score-digits").textContent = `${msg.score.runs}/${msg.score.wickets}`;
        $("score-overs").textContent = `(${msg.score.overs} ov)`;
        $("crr").textContent = Number(msg.score.run_rate).toFixed(2);

        if (isNew && msg.is_wicket) {
          announceSR(`Wicket! ${msg.batter} is ${msg.wicket_type}. Score ${msg.score.runs} for ${msg.score.wickets}`);
          if (state.wicketNotifs && Notification.permission === "granted") {
            new Notification("WICKET! · Krikbuzz Live", {
              body: `${msg.batter} (${msg.wicket_type}) b ${msg.bowler} — ${msg.batting_team} ${msg.score.runs}/${msg.score.wickets}`,
            });
          }
        }
        loadSnapshot();
      } else if (msg.type === "replay_complete") {
        if (msg.replayed > 0) {
          showToast(`Caught up! Replayed ${msg.replayed} missed ball(s).`);
        }
      } else if (msg.type === "commentary") {
        const existing = state.ballsBySeq.get(msg.seq);
        if (existing) {
          existing.commentary = msg.commentary;
          existing.commentary_source = msg.commentary_source;
          renderBallFeed();
        }
      } else if (msg.type === "chat") {
        appendChatMessage(msg);
      } else if (msg.type === "leaderboard") {
        renderLeaderboard(msg.leaderboard);
        loadMyPredictions();
      } else if (msg.type === "summary") {
        renderSummary(msg);
        showToast(`Innings ${msg.innings} AI Summary ready!`);
      } else if (msg.type === "innings_change") {
        loadSnapshot();
      }
    };

    ws.onclose = () => {
      setConnStatus("offline", "Reconnecting…");
      const delay = Math.min(state.reconnectDelay, 10000);
      state.reconnectDelay = Math.min(delay * 1.5, 10000);
      setTimeout(connectWS, delay);
    };

    ws.onerror = () => ws.close();
  }

  // ------------------------------------------------------------------
  // Event handlers
  // ------------------------------------------------------------------
  document.querySelectorAll(".tabs .tab").forEach((btn) => {
    btn.addEventListener("click", () => {
      const target = btn.dataset.tab;
      document.querySelectorAll(".tabs .tab").forEach((t) => {
        t.classList.toggle("active", t === btn);
        t.setAttribute("aria-selected", t === btn ? "true" : "false");
      });
      document.querySelectorAll(".panel").forEach((p) => p.classList.remove("active"));
      $(`panel-${target}`).classList.add("active");
    });
  });

  // Notifications toggle (Bonus)
  $("notif-btn").addEventListener("click", async () => {
    if (!("Notification" in window)) {
      showToast("Browser notifications not supported on this device.");
      return;
    }
    if (!state.wicketNotifs) {
      const perm = await Notification.requestPermission();
      if (perm === "granted") {
        state.wicketNotifs = true;
        $("notif-btn").classList.add("active");
        $("notif-btn").setAttribute("aria-pressed", "true");
        showToast("Wicket alerts enabled!");
      } else {
        showToast("Notification permission denied.");
      }
    } else {
      state.wicketNotifs = false;
      $("notif-btn").classList.remove("active");
      $("notif-btn").setAttribute("aria-pressed", "false");
      showToast("Wicket alerts paused.");
    }
  });

  // Auth modal
  const dialog = $("auth-dialog");
  function setAuthMode(mode) {
    state.authMode = mode;
    $("mode-login-btn").classList.toggle("active", mode === "login");
    $("mode-signup-btn").classList.toggle("active", mode === "signup");
    $("name-field").classList.toggle("hidden", mode === "login");
    $("auth-submit-btn").textContent = mode === "login" ? "Log in" : "Create account";
    $("auth-error").classList.add("hidden");
  }

  $("auth-btn").addEventListener("click", () => {
    if (state.user) {
      state.token = null;
      state.user = null;
      localStorage.removeItem(STORAGE_TOKEN);
      localStorage.removeItem(STORAGE_USER);
      updateAuthUI();
      renderMyPredictions([]);
      showToast("Signed out.");
    } else {
      setAuthMode("login");
      dialog.showModal();
    }
  });
  $("auth-close-btn").addEventListener("click", () => dialog.close());
  $("mode-login-btn").addEventListener("click", () => setAuthMode("login"));
  $("mode-signup-btn").addEventListener("click", () => setAuthMode("signup"));

  $("auth-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const err = $("auth-error");
    err.classList.add("hidden");
    const email = $("auth-email").value.trim();
    const password = $("auth-password").value;
    const name = $("auth-name").value.trim();
    const endpoint = state.authMode === "login" ? "/api/auth/login" : "/api/auth/signup";
    const body = state.authMode === "login" ? { email, password } : { email, password, name };
    try {
      const res = await fetch(endpoint, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      const data = await res.json();
      if (!res.ok) {
        err.textContent = data.detail || "Authentication failed.";
        err.classList.remove("hidden");
        return;
      }
      state.token = data.token;
      state.user = data.user;
      localStorage.setItem(STORAGE_TOKEN, state.token);
      localStorage.setItem(STORAGE_USER, JSON.stringify(state.user));
      updateAuthUI();
      dialog.close();
      loadMyPredictions();
      showToast(`Welcome, ${state.user.name}!`);
    } catch {
      err.textContent = "Network error. Please try again.";
      err.classList.remove("hidden");
    }
  });

  // Predictions
  document.querySelectorAll(".bucket-btn").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const statusEl = $("predict-status");
      if (!state.token) {
        dialog.showModal();
        return;
      }
      const lbl = $("predict-over-label");
      const innings = parseInt(lbl.dataset.innings || "0", 10);
      const over = parseInt(lbl.dataset.over || "0", 10);
      if (!innings || !over) {
        statusEl.textContent = "Waiting for next predictable over…";
        return;
      }
      try {
        const res = await fetch(`/api/matches/${MATCH_ID}/predictions`, {
          method: "POST",
          headers: authHeaders(),
          body: JSON.stringify({ innings, over, bucket: btn.dataset.bucket }),
        });
        const data = await res.json();
        if (!res.ok) {
          statusEl.textContent = data.detail || "Could not place prediction.";
          return;
        }
        statusEl.textContent = `Locked ${btn.dataset.bucket} for Inn ${innings} Ov ${over}!`;
        loadMyPredictions();
      } catch {
        statusEl.textContent = "Network error placing prediction.";
      }
    });
  });

  // Chat
  $("chat-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const errEl = $("chat-error");
    errEl.classList.add("hidden");
    if (!state.token) {
      dialog.showModal();
      return;
    }
    const input = $("chat-input");
    const text = input.value.trim();
    if (!text) return;
    try {
      const res = await fetch(`/api/matches/${MATCH_ID}/chat`, {
        method: "POST",
        headers: authHeaders(),
        body: JSON.stringify({ text }),
      });
      const data = await res.json();
      if (!res.ok) {
        errEl.textContent = data.detail || "Message rejected.";
        errEl.classList.remove("hidden");
        return;
      }
      input.value = "";
    } catch {
      errEl.textContent = "Network error sending message.";
      errEl.classList.remove("hidden");
    }
  });

  // Ask the Match
  async function submitQuestion(q) {
    const hist = $("ask-history");
    if (hist.querySelector(".empty-state")) hist.innerHTML = "";
    const qb = document.createElement("div");
    qb.className = "bubble q";
    qb.textContent = q;
    hist.appendChild(qb);

    const ab = document.createElement("div");
    ab.className = "bubble a";
    ab.textContent = "Checking stored match stats…";
    hist.appendChild(ab);
    hist.scrollTop = hist.scrollHeight;

    try {
      const res = await fetch(`/api/matches/${MATCH_ID}/ask`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ question: q }),
      });
      const data = await res.json();
      ab.textContent = data.answer || data.detail || "Could not answer right now.";
    } catch {
      ab.textContent = "Offline — reconnect to ask live stats questions.";
    }
    hist.scrollTop = hist.scrollHeight;
  }

  $("ask-form").addEventListener("submit", (e) => {
    e.preventDefault();
    const input = $("ask-input");
    const q = input.value.trim();
    if (!q) return;
    input.value = "";
    submitQuestion(q);
  });

  document.querySelectorAll(".quick-chips .chip").forEach((c) => {
    c.addEventListener("click", () => submitQuestion(c.dataset.q));
  });

  // Voice Ask the Match (Bonus)
  $("voice-btn").addEventListener("click", () => {
    const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
    if (!SR) {
      showToast("Voice input not supported in this browser. Try Chrome or Edge.");
      return;
    }
    const rec = new SR();
    rec.lang = "en-IN";
    rec.interimResults = false;
    rec.maxAlternatives = 1;
    showToast("Listening… ask a question about the match.");
    rec.onresult = (ev) => {
      const transcript = ev.results[0][0].transcript;
      $("ask-input").value = transcript;
      submitQuestion(transcript);
    };
    rec.onerror = () => showToast("Could not hear audio. Please try again.");
    rec.start();
  });

  // Admin controls
  async function adminSimulate(body) {
    try {
      const res = await fetch(`/api/matches/${MATCH_ID}/simulate`, {
        method: "POST",
        headers: authHeaders(),
        body: JSON.stringify(body),
      });
      if (!res.ok) {
        const d = await res.json();
        showToast(d.detail || "Admin action failed.");
      }
    } catch {
      showToast("Network error.");
    }
  }
  $("sim-ball-btn").addEventListener("click", () => adminSimulate({ action: "ball", count: 1 }));
  $("sim-over-btn").addEventListener("click", () => adminSimulate({ action: "ball", count: 6 }));
  $("sim-pause-btn").addEventListener("click", () => {
    state.simPaused = !state.simPaused;
    $("sim-pause-btn").textContent = state.simPaused ? "Resume" : "Pause";
    adminSimulate({ action: state.simPaused ? "pause" : "resume" });
  });
  $("sim-reset-btn").addEventListener("click", () => adminSimulate({ action: "reset" }));

  // Service worker (Bonus PWA)
  if ("serviceWorker" in navigator) {
    navigator.serviceWorker.register("/sw.js").catch(() => {});
  }

  // Boot
  updateAuthUI();
  loadSnapshot().then(() => {
    loadLeaderboard();
    loadMyPredictions();
    loadChat();
    connectWS();
  });
})();
