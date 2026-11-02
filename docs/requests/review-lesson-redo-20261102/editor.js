/* Lesson editor prototype — three columns, in-memory only, nothing saved. */
(function () {
  "use strict";
  var DOM = window.LessonPlayerDOM;
  var el = DOM.el, esc = DOM.escText, pct = DOM.pct;

  var state = {
    deck: null, session: "", klass: "", view: "chapter",
    selected: null, editText: false, player: null, preview: null,
    poolUi: {}, outlineUi: {}, dirty: false,
  };

  var $ = function (id) { return document.getElementById(id); };

  /* ---------- load ---------- */

  function load(session, klass) {
    var url = "/api/lesson?session=" + (session || "") +
              "&class=" + encodeURIComponent(klass || "");
    return fetch(url).then(function (r) { return r.json(); }).then(function (deck) {
      if (deck.error) throw new Error(deck.message || deck.error);
      state.deck = deck;
      state.session = String(deck.session_id || "");
      state.klass = deck.class_name || "";
      state.selected = null;
      state.poolUi = {};
      state.dirty = false;
      buildAll();
    });
  }

  function maybeReload() {
    if (state.dirty &&
        !window.confirm("切换考试或班级将丢弃本次编排修改，确定继续吗？")) {
      renderTopbar();
      return;
    }
    load(state.session, state.klass).catch(showError);
  }

  function showError(e) {
    $("outline").innerHTML = "";
    $("stage").innerHTML = '<div class="lp-loading">读取失败：' + esc(e.message || e) + "</div>";
    $("materials").innerHTML = "";
  }

  /* ---------- top bar ---------- */

  function renderTopbar() {
    var deck = state.deck, bar = $("topbar");
    bar.textContent = "";
    bar.appendChild(el("span", "ed-title", "编排讲评"));
    var exams = el("select", "ed-select");
    (deck.exams || []).forEach(function (e) {
      var o = document.createElement("option");
      o.value = e.id; o.textContent = e.title + "（" + e.students + " 人）";
      exams.appendChild(o);
    });
    exams.value = state.session;
    exams.addEventListener("change", function () {
      state.session = exams.value; maybeReload();
    });
    bar.appendChild(exams);
    var klass = el("select", "ed-select");
    var all = document.createElement("option");
    all.value = ""; all.textContent = "全部班级";
    klass.appendChild(all);
    (deck.classes || []).forEach(function (c) {
      var o = document.createElement("option");
      o.value = c.name; o.textContent = c.name + " 班（" + c.count + " 人）";
      klass.appendChild(o);
    });
    klass.value = state.klass;
    klass.addEventListener("change", function () {
      state.klass = klass.value; maybeReload();
    });
    bar.appendChild(klass);
    var seg = el("span", "ed-viewseg");
    [["chapter", "按章"], ["paper", "卷面顺序"]].forEach(function (v) {
      var b = el("button", "ed-seg" + (state.view === v[0] ? " ed-seg-on" : ""));
      b.type = "button"; b.textContent = v[1];
      b.addEventListener("click", function () {
        if (state.view === v[0]) return;
        state.view = v[0];
        state.selected = null;
        buildAll();
      });
      seg.appendChild(b);
    });
    bar.appendChild(seg);
    var pv = el("button", "ed-btn ed-btn-primary");
    pv.type = "button"; pv.textContent = "全屏预览整堂课";
    pv.addEventListener("click", fullscreenPreview);
    bar.appendChild(pv);
    var editBtn = el("button", "ed-btn" + (state.editText ? " ed-btn-primary" : ""));
    editBtn.type = "button"; editBtn.id = "ed-edit-toggle";
    editBtn.textContent = "编辑文字";
    editBtn.addEventListener("click", function () {
      state.editText = !state.editText;
      document.getElementById("ed-edit-toggle").className =
        "ed-btn" + (state.editText ? " ed-btn-primary" : "");
      if (state.player) state.player.setEditable(state.editText);
    });
    bar.appendChild(editBtn);
    var meta = el("span", "ed-meta",
      "装配 " + (deck.built_ms || 0) + " ms · 写入 " + (deck.writes || 0));
    bar.appendChild(meta);
    (deck.data_level.notices || []).forEach(function (n) {
      bar.appendChild(el("span", "ed-notice", esc(n)));
    });
  }

  /* ---------- outline ---------- */

  function renderOutline() {
    window.EditorOutline.render($("outline"), state.deck,
      state.deck.views[state.view] || [], {
        selectedId: state.selected && state.selected.type === "card" ? state.selected.id : null,
        onSelect: select,
        onMutate: function () { state.dirty = true; mutate(); },
        rerender: renderOutline,
        ui: state.outlineUi,
      });
  }

  /* ---------- selection / player ---------- */

  function select(type, id) {
    state.selected = { type: type, id: id };
    if (state.player) state.player.show((type === "block" ? "b:" : "c:") + id);
    renderOutline();
    renderMaterials();
  }

  function mutate() {
    if (!state.player) return;
    var cur = state.player.current();
    var id = cur && cur.id;
    state.player.refresh();
    if (id) state.player.show(id);
  }

  function renderMaterials() {
    var card = state.selected && state.selected.type === "card"
      ? state.deck.cards[state.selected.id] : null;
    window.EditorMaterials.render($("materials"), card, {
      onMutate: function () { state.dirty = true; mutate(); },
      rerender: renderMaterials,
      poolUi: state.poolUi,
    });
  }

  function buildAll() {
    renderTopbar();
    renderOutline();
    if (state.player) { state.player.destroy(); state.player = null; }
    var host = el("div", "ed-player-host");
    $("stage").textContent = "";
    $("stage").appendChild(host);
    state.player = window.LessonPlayer.mount(host, state.deck, {
      mode: "embedded", view: state.view, editable: state.editText,
      onShow: function () {},
    });
    var first = (state.deck.views[state.view] || [])[0];
    if (state.selected) {
      state.player.show((state.selected.type === "block" ? "b:" : "c:") + state.selected.id);
    } else if (first) {
      state.player.show("b:" + first.id);
    }
    renderMaterials();
  }

  /* ---------- fullscreen preview ---------- */

  function fullscreenPreview() {
    var overlay = $("overlay");
    overlay.hidden = false;
    overlay.textContent = "";
    var host = el("div", "ed-preview-host");
    var close = el("button", "ed-preview-close", "退出预览");
    close.type = "button";
    close.addEventListener("click", function () {
      if (state.preview) { state.preview.destroy(); state.preview = null; }
      overlay.hidden = true;
      overlay.textContent = "";
    });
    overlay.appendChild(close);
    overlay.appendChild(host);
    state.preview = window.LessonPlayer.mount(host, state.deck, {
      mode: "classroom", view: state.view, editable: false,
    });
  }

  /* ---------- boot ---------- */

  var q = new URLSearchParams(location.search);
  load(q.get("session") || "", q.get("class") || "").catch(showError);
})();
