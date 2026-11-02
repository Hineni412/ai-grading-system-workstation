/* Right-hand materials panel: error cards, focus rects, crop pool. In-memory only. */
(function () {
  "use strict";
  var DOM = window.LessonPlayerDOM;
  var el = DOM.el, esc = DOM.escText;

  var CHOICE = { choice: 1, single_choice: 1, multi_choice: 1, multiple_choice: 1 };
  var FILL = { fill_blank: 1, direct_answer: 1, judgement: 1, true_false: 1 };
  function kindName(kind) {
    return CHOICE[kind] ? "选择题" : FILL[kind] ? "填空题" : "解答题";
  }
  function excerpt(html, n) {
    var d = document.createElement("div");
    d.innerHTML = html || "";
    var t = (d.textContent || "").replace(/\s+/g, " ").trim();
    return t.length > n ? t.slice(0, n) + "…" : t;
  }

  function chip(text, cls) { return '<span class="ed-chip ' + (cls || "") + '">' + esc(text) + "</span>"; }

  function stepsOf(item) {
    var out = [];
    item.parts.forEach(function (p) { p.steps.forEach(function (s) { out.push(s); }); });
    return out;
  }

  /* ---------- focus-rect dialog ---------- */

  function focusDialog(sample, card, done) {
    var overlay = el("div", "ed-overlay");
    var box = el("div", "ed-focus");
    box.appendChild(el("div", "ed-focus-title", "在图片上拖出聚焦区域"));
    var wrap = el("div", "ed-focus-wrap");
    var img = el("img", "ed-focus-img");
    img.src = sample.crop;
    img.draggable = false;
    wrap.appendChild(img);
    var rect = el("div", "ed-focus-rect");
    rect.hidden = true;
    wrap.appendChild(rect);
    box.appendChild(wrap);
    var bar = el("div", "ed-focus-bar");
    var hint = el("span", "ed-focus-hint",
      card.focus ? "已设置聚焦框，可重新拖选或清除。" : "拖动框选学生作答中的关键区域。");
    bar.appendChild(hint);
    var clear = el("button", "ed-btn"); clear.type = "button"; clear.textContent = "清除聚焦框";
    var ok = el("button", "ed-btn ed-btn-primary"); ok.type = "button"; ok.textContent = "保存聚焦框";
    var cancel = el("button", "ed-btn"); cancel.type = "button"; cancel.textContent = "取消";
    bar.appendChild(clear); bar.appendChild(ok); bar.appendChild(cancel);
    box.appendChild(bar);
    overlay.appendChild(box);
    document.body.appendChild(overlay);

    var sel = card.focus ? card.focus.slice() : null;
    function draw() {
      rect.hidden = !sel;
      if (!sel) return;
      rect.style.left = sel[0] * 100 + "%";
      rect.style.top = sel[1] * 100 + "%";
      rect.style.width = sel[2] * 100 + "%";
      rect.style.height = sel[3] * 100 + "%";
    }
    draw();
    var start = null;
    wrap.addEventListener("pointerdown", function (e) {
      var r = wrap.getBoundingClientRect();
      start = [(e.clientX - r.left) / r.width, (e.clientY - r.top) / r.height];
      wrap.setPointerCapture(e.pointerId);
      e.preventDefault();
    });
    wrap.addEventListener("pointermove", function (e) {
      if (!start) return;
      var r = wrap.getBoundingClientRect();
      var cur = [(e.clientX - r.left) / r.width, (e.clientY - r.top) / r.height];
      sel = [Math.min(start[0], cur[0]), Math.min(start[1], cur[1]),
             Math.abs(cur[0] - start[0]), Math.abs(cur[1] - start[1])];
      sel = sel.map(function (v, i) {
        var max = i < 2 ? 1 : 1 - sel[i - 2];
        return Math.min(Math.max(v, 0), max);
      });
      draw();
    });
    wrap.addEventListener("pointerup", function () { start = null; });
    clear.addEventListener("click", function () { sel = null; draw(); });
    cancel.addEventListener("click", function () { overlay.remove(); });
    ok.addEventListener("click", function () {
      card.focus = sel;
      overlay.remove();
      done();
    });
    overlay.addEventListener("click", function (e) { if (e.target === overlay) overlay.remove(); });
  }

  /* ---------- error card row ---------- */

  function errorCardRow(ec, ctx) {
    var row = el("div", "ed-ecard" + (ec.predicted ? " ed-ecard-predicted" : ""));
    var head = el("label", "ed-ecard-head");
    var cb = el("input"); cb.type = "checkbox"; cb.checked = !!ec.included;
    cb.addEventListener("change", function () { ec.included = cb.checked; ctx.onMutate(); });
    head.appendChild(cb);
    var title = el("span", "ed-ecard-title");
    title.innerHTML = chip(ec.source) + (ec.predicted ? chip("预测", "ed-chip-predicted") : "") +
      " " + esc(ec.title);
    head.appendChild(title);
    if (ec.count != null) {
      head.appendChild(el("span", "ed-ecard-count",
        ec.count + (ec.denominator ? "/" + ec.denominator : "") + " 人"));
    }
    row.appendChild(head);
    if ((ec.details && ec.details.length) || ec.samples.length || ec.transcript_html) {
      var body = el("div", "ed-ecard-body");
      (ec.details || []).slice(0, 3).forEach(function (t) {
        body.appendChild(el("div", "ed-ecard-detail", esc(t)));
      });
      if (ec.samples.length) {
        var thumbs = el("div", "ed-thumbs");
        ec.samples.forEach(function (s, i) {
          var t = el("img", "ed-thumb" + (i === 0 ? " ed-thumb-def" : ""));
          t.src = s.crop; t.alt = s.label; t.title = s.label + "（点击设为默认展示）";
          t.addEventListener("click", function () {
            ec.samples.splice(i, 1);
            ec.samples.unshift(s);
            ctx.onMutate(); ctx.rerender();
          });
          thumbs.appendChild(t);
        });
        body.appendChild(thumbs);
        var fb = el("button", "ed-btn ed-btn-small");
        fb.type = "button";
        fb.textContent = card_focus_label(ec);
        fb.addEventListener("click", function () {
          focusDialog(ec.samples[0], ec, function () { ctx.onMutate(); ctx.rerender(); });
        });
        body.appendChild(fb);
      }
      row.appendChild(body);
    }
    return row;
  }
  function card_focus_label(ec) { return ec.focus ? "聚焦框已设 · 重设" : "设聚焦框"; }

  /* ---------- crop pool ---------- */

  function cropPool(item, ctx, ui) {
    var box = el("div", "ed-pool");
    var head = el("div", "ed-pool-head", "原卷作答（失分）");
    var filters = el("span", "ed-pool-filters");
    [["all", "全部"], ["zero", "0 分"], ["part", "部分得分"]].forEach(function (f) {
      var b = el("button", "ed-seg" + (ui.band === f[0] ? " ed-seg-on" : ""));
      b.type = "button"; b.textContent = f[1];
      b.addEventListener("click", function () { ui.band = f[0]; ui.page = 0; ctx.rerender(); });
      filters.appendChild(b);
    });
    head.appendChild(filters);
    box.appendChild(head);
    var pool = item.crop_pool.filter(function (r) { return ui.band === "all" || r.band === ui.band; });
    var per = 12, pages = Math.max(1, Math.ceil(pool.length / per));
    ui.page = Math.min(ui.page, pages - 1);
    var grid = el("div", "ed-pool-grid");
    pool.slice(ui.page * per, ui.page * per + per).forEach(function (rec) {
      var tile = el("div", "ed-pool-tile");
      var img = el("img", "ed-pool-img");
      img.src = rec.crop; img.alt = rec.label;
      tile.appendChild(img);
      tile.appendChild(el("div", "ed-pool-meta",
        esc(rec.label) + " · " + rec.score + "/" + rec.max + " 分"));
      var add = el("div", "ed-pool-add");
      var sel = el("select", "ed-pool-step");
      stepsOf(item).forEach(function (s, i) {
        var o = document.createElement("option");
        o.value = s.id; o.textContent = "加入第 " + (i + 1) + " 步";
        sel.appendChild(o);
      });
      var btn = el("button", "ed-btn ed-btn-small");
      btn.type = "button"; btn.textContent = "加入";
      btn.addEventListener("click", function () {
        var step = stepsOf(item).find(function (s) { return s.id === sel.value; });
        if (!step) return;
        step.errors.push({
          id: item.id + "::" + step.id + "::pool::" + rec.crop,
          source: "原卷（原因待确认）", predicted: false,
          title: "原卷作答（原因待确认）", category: "", count: null,
          denominator: item.lost, details: [], transcript_html: "",
          fix_html: "", samples: [{ label: rec.label, crop: rec.crop,
            score: rec.score, max: rec.max }],
          included: true, focus: null,
        });
        ctx.onMutate(); ctx.rerender();
      });
      add.appendChild(sel); add.appendChild(btn);
      tile.appendChild(add);
      grid.appendChild(tile);
    });
    box.appendChild(grid);
    if (pages > 1) {
      var pg = el("div", "ed-pool-pages");
      for (var i = 0; i < pages; i++) (function (i) {
        var b = el("button", "ed-seg" + (i === ui.page ? " ed-seg-on" : ""));
        b.type = "button"; b.textContent = i + 1;
        b.addEventListener("click", function () { ui.page = i; ctx.rerender(); });
        pg.appendChild(b);
      })(i);
      box.appendChild(pg);
    }
    return box;
  }

  /* ---------- panel ---------- */

  function render(container, card, ctx) {
    container.textContent = "";
    if (!card) { container.appendChild(el("div", "ed-empty", "在大纲中选择一张题卡")); return; }
    var ui = ctx.poolUi;
    if (card.tier === "略讲") {
      container.appendChild(el("div", "ed-note",
        "略讲：课堂只出现答案分布、已勾选错因卡中人数最多的 2 张（无真实错解时用预测卡）、完整答案和方法要点。"));
    }
    card.items.forEach(function (item) {
      var sec = el("section", "ed-item");
      sec.appendChild(el("h3", "ed-item-title", "第 " + esc(item.label) + " 题 · " + kindName(item.kind)));
      if (item.blank_line.blank || item.blank_line.review) {
        sec.appendChild(el("div", "ed-blank-line",
          "空白或无法辨认 " + item.blank_line.blank + " 人；待核对 " + item.blank_line.review + " 人"));
      }
      item.parts.forEach(function (part) {
        part.steps.forEach(function (step, si) {
          var sbox = el("div", "ed-step");
          sbox.appendChild(el("div", "ed-step-title",
            (part.label ? esc(part.label) : "") + "第 " + (si + 1) + " 步" +
            (excerpt(step.task_html || step.prompt_html, 30)
              ? " · " + esc(excerpt(step.task_html || step.prompt_html, 30)) : "")));
          if (!step.errors.length && !item.errors_unplaced.length) {
            sbox.appendChild(el("div", "ed-none", "没有错因卡"));
          }
          step.errors.forEach(function (ec) { sbox.appendChild(errorCardRow(ec, ctx)); });
          sec.appendChild(sbox);
        });
      });
      if (item.errors_unplaced.length) {
        var up = el("div", "ed-step");
        up.appendChild(el("div", "ed-step-title", "整题层面"));
        item.errors_unplaced.forEach(function (ec) { up.appendChild(errorCardRow(ec, ctx)); });
        sec.appendChild(up);
      }
      sec.appendChild(cropPool(item, ctx, ui[item.id] || (ui[item.id] = { band: "all", page: 0 })));
      sec.appendChild(el("div", "ed-note", "一名学生可能同时属于多张错因卡，人数不可相加。"));
      container.appendChild(sec);
    });
  }

  window.EditorMaterials = { render: render };
})();
