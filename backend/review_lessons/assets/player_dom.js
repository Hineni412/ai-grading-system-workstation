/* DOM builders for the read-only lesson player (shared by classroom + editor). */
(function () {
  "use strict";

  function el(tag, cls, html) {
    var d = document.createElement(tag);
    if (cls) d.className = cls;
    if (html != null) d.innerHTML = html;
    return d;
  }

  function escText(s) {
    var d = document.createElement("span");
    d.textContent = s == null ? "" : String(s);
    return d.innerHTML;
  }

  function pct(rate) {
    return rate == null ? "—" : Math.round(rate * 100) + "%";
  }

  function countText(ec) {
    if (ec.count == null) return "";
    return ec.count + " 人这样写";
  }

  function chip(text, cls) {
    return '<span class="lp-chip ' + (cls || "") + '">' + escText(text) + "</span>";
  }

  /* Plain-text error titles/details may carry script notation (y_(1)=4x+200,
     <sub> tags); wrap math-looking runs in .qm spans so KaTeX renders them. */
  var MATH_RUN = /[A-Za-z0-9∠△°√∛±²³][A-Za-z0-9∠△°√∛±²³=＝＋+\-－÷×·⋅*/:：.()（）^_≤≥≠⊥∥?]*/g;
  var MATH_NEED = /[√∛∠△°±²³=＝÷×⋅^_≤≥≠⊥∥]/;
  var TEX_MAP = {"×": "\\times ", "⋅": "\\cdot ", "·": "\\cdot ", "÷": "\\div ",
    "−": "-", "－": "-", "﹣": "-", "＝": "=", "（": "(", "）": ")",
    "，": ",", "；": ";", "：": ":", "、": ",", "。": ".",
    "≤": "\\leq ", "≥": "\\geq ", "≠": "\\neq ", "±": "\\pm ",
    "∠": "\\angle ", "△": "\\triangle ", "⊥": "\\perp ", "∥": "\\parallel "};
  function texOf(run) {
    var s = run.replace(/&lt;/g, "<").replace(/&gt;/g, ">").replace(/&quot;/g, '"')
      .replace(/&#39;/g, "'").replace(/&amp;/g, "&");
    s = s.replace(/[０-９]/g, function (c) { return String(c.charCodeAt(0) - 0xFEE0); });
    s = s.replace(/²/g, "^{2}").replace(/³/g, "^{3}").replace(/°/g, "^{\\circ}");
    s = s.replace(/√\(([^()]*)\)/g, "\\sqrt{$1}")
      .replace(/√(\d+(?:\.\d+)?)/g, "\\sqrt{$1}")
      .replace(/√([A-Za-z])/g, "\\sqrt{$1}");
    return s.replace(/[×⋅·÷−－﹣＝（） ，；：、。≤≥≠±∠△⊥∥]/g,
      function (c) { return TEX_MAP[c] || c; });
  }
  function mathify(text) {
    var s = escText(text);
    s = s.replace(/<su(b|p)>([\s\S]*?)<\/su\1>/gi, function (m, t, i) {
      return (t.toLowerCase() === "p" ? "_(" : "^(") +
        i.replace(/<[^>]+>/g, "") + ")";
    });
    return s.replace(MATH_RUN, function (m) {
      if (!MATH_NEED.test(m)) return m;
      return '<span class="qm" data-latex="' + escText(texOf(m)) + '">' + m + "</span>";
    });
  }

  function titled(title, bodyHtml, cls) {
    var d = el("div", "lp-stage " + (cls || ""));
    d.appendChild(el("div", "lp-stage-title", escText(title)));
    var b = el("div", "lp-body");
    b.innerHTML = bodyHtml;
    d.appendChild(b);
    return d;
  }

  var ASSETS = {};
  function setAssets(a) { ASSETS = a || {}; }
  function srcOf(crop) {
    return crop && String(crop).indexOf("asset:") === 0
      ? (ASSETS[String(crop).slice(6)] || crop) : crop;
  }

  function editTarget(elm, obj, key, asText) {
    elm._edit = { obj: obj, key: key };
    elm.setAttribute("data-edit", "");
    if (asText) elm.setAttribute("data-edit-text", "");
    return elm;
  }

  /* ---------- stage builders ---------- */

  function noticeEl(text) {
    return el("div", "lp-stage lp-notice", escText(text));
  }

  function partEl(part) {
    return el("div", "lp-stage lp-part",
      '<div class="lp-part-label">' + escText(part.label) + "</div>");
  }

  function promptEl(step) {
    var d = el("div", "lp-stage lp-prompt");
    d.appendChild(el("div", "lp-stage-title", "想一想"));
    var body = el("div", "lp-prompt-body");
    body.innerHTML = step.prompt_html;
    editTarget(body, step, "prompt_html");
    d.appendChild(body);
    return d;
  }

  function hintEl(step) {
    var d = el("div", "lp-stage lp-hint");
    d.appendChild(el("div", "lp-stage-title", "思路"));
    var body = el("div", "lp-hint-body");
    body.innerHTML = step.hint_html;
    editTarget(body, step, "hint_html");
    d.appendChild(body);
    return d;
  }

  function resultEl(step) {
    var d = el("div", "lp-stage lp-result");
    d.appendChild(el("div", "lp-stage-title",
      escText(step.title || "讲解")));
    var body = el("div", "lp-result-body");
    if (step.task_html) {
      var t = el("div", "lp-task");
      t.innerHTML = step.task_html;
      editTarget(t, step, "task_html");
      body.appendChild(t);
    }
    step.results_html.forEach(function (r, i) {
      var line = el("div", "lp-result-line");
      line.innerHTML = r;
      editTarget(line, step.results_html, i);
      body.appendChild(line);
    });
    d.appendChild(body);
    d._flash = true;
    return d;
  }

  function errorEl(ec) {
    var d = el("div", "lp-stage lp-error");
    var head = el("div", "lp-stage-title", "这样做对吗？");
    if (ec.count != null) {
      head.appendChild(el("span", "lp-count", " " + escText(countText(ec))));
    }
    d.appendChild(head);
    if (ec.transcript_html) {
      var t = el("div", "lp-wrong");
      t.innerHTML = ec.transcript_html;
      editTarget(t, ec, "transcript_html");
      d.appendChild(t);
    }
    var s0 = ec.samples && ec.samples[0];
    if (s0 && s0.crop) {
      var img = el("img", "lp-thumb");
      img.src = srcOf(s0.crop);
      img.alt = s0.label;
      img._card = ec;
      d.appendChild(img);
    }
    return d;
  }

  function errorDetailEl(ec) {
    var d = el("div", "lp-stage lp-error-detail");
    var head = el("div", "lp-stage-title");
    head.innerHTML = '<span class="lp-detail-title"></span>';
    var titleSpan = head.firstChild;
    titleSpan.innerHTML = mathify(ec.title);
    editTarget(titleSpan, ec, "title", true);
    d.appendChild(head);
    if (ec.details && ec.details.length) {
      var ul = el("ul", "lp-detail-list");
      ec.details.forEach(function (text, i) {
        var li = el("li");
        li.innerHTML = mathify(text);
        editTarget(li, ec.details, i, true);
        ul.appendChild(li);
      });
      d.appendChild(ul);
    }
    if (ec.fix_html) {
      var fix = el("div", "lp-fix");
      fix.innerHTML = "<b>订正：</b><span class=\"lp-fix-body\"></span>";
      var fb = fix.querySelector(".lp-fix-body");
      fb.innerHTML = ec.fix_html;
      editTarget(fb, ec, "fix_html");
      d.appendChild(fix);
    }
    return d;
  }

  function predEl(ec) {
    var d = el("div", "lp-stage lp-error lp-error-pred");
    d.appendChild(el("div", "lp-stage-title", "常见错误"));
    var body = el("div", "lp-body");
    var tt = el("div", "lp-ecard-title");
    tt.innerHTML = mathify(ec.title);
    editTarget(tt, ec, "title", true);
    body.appendChild(tt);
    if (ec.details && ec.details.length) {
      var ul = el("ul", "lp-detail-list");
      ec.details.forEach(function (text, i) {
        var li = el("li");
        li.innerHTML = mathify(text);
        editTarget(li, ec.details, i, true);
        ul.appendChild(li);
      });
      body.appendChild(ul);
    }
    if (ec.fix_html) {
      var fix = el("div", "lp-fix");
      fix.innerHTML = "<b>订正：</b><span class=\"lp-fix-body\"></span>";
      var fb = fix.querySelector(".lp-fix-body");
      fb.innerHTML = ec.fix_html;
      editTarget(fb, ec, "fix_html");
      body.appendChild(fix);
    }
    d.appendChild(body);
    return d;
  }

  function distRows(item) {
    var dist = item.distribution;
    if (!dist || !dist.groups || !dist.groups.length) return null;
    var wrong = dist.groups.filter(function (g) { return !g.blank; })
      .sort(function (a, b) { return (b.count || 0) - (a.count || 0); });
    var blank = dist.groups.filter(function (g) { return g.blank; });
    var rows = [{ label: dist.answer_html || "", count: dist.correct || 0,
                  cls: "lp-dist-correct", note: null }];
    wrong.slice(0, 5).forEach(function (g) {
      var n = g.note || {};
      var note = null;
      if (n.pattern || n.explanation) {
        note = escText(n.pattern || "") +
          (n.explanation ? "<small>" + escText(n.explanation) + "</small>" : "");
      }
      rows.push({ label: g.answer_html || escText(g.answer || ""),
                  count: g.count || 0, cls: "lp-dist-wrong", note: note });
    });
    var rest = wrong.slice(5);
    if (rest.length) {
      rows.push({ label: "其他 " + rest.length + " 种答案",
                  count: rest.reduce(function (a, g) { return a + (g.count || 0); }, 0),
                  cls: "lp-dist-other", note: null });
    }
    if (blank.length) {
      rows.push({ label: blank[0].answer_html || "（空白）",
                  count: blank.reduce(function (a, g) { return a + (g.count || 0); }, 0),
                  cls: "lp-dist-blank", note: null });
    }
    return { total: dist.total || 1, rows: rows };
  }

  function distStages(rows) {
    var total = rows.total || 1;
    var box = el("div", "lp-stage lp-dist");
    box.appendChild(el("div", "lp-stage-title", "大家的答案"));
    var fills = [];
    rows.rows.forEach(function (r) {
      var row = el("div", "lp-dist-row " + r.cls);
      row.appendChild(el("div", "lp-dist-label", r.label || ""));
      var track = el("div", "lp-dist-track");
      var fill = el("i");
      fill.style.width = "0%";
      fill._w = Math.min(100, Math.round(r.count / total * 100));
      fills.push(fill);
      track.appendChild(fill);
      row.appendChild(track);
      row.appendChild(el("div", "lp-dist-n", r.count + " 人"));
      if (r.note) {
        var n = el("div", "lp-dist-note");
        n.innerHTML = r.note;
        row.appendChild(n);
      }
      box.appendChild(row);
    });
    var grow = function () { fills.forEach(function (f) { f.style.width = f._w + "%"; }); };
    var shrink = function () { fills.forEach(function (f) { f.style.width = "0%"; }); };
    var done = function () { box.classList.add("lp-done"); };
    var undone = function () { box.classList.remove("lp-done"); };
    return [{ kind: "dist", el: box, apply: grow, undo: function () { shrink(); undone(); } },
            { kind: "dist-answer", el: el("div", "lp-stage lp-dist-mark"), apply: done, undo: undone }];
  }

  /* ---------- screen builders ---------- */

  function buildBlockScreen(entry, deck, mode) {
    var d = el("div", "lp-screen lp-block-screen");
    d.appendChild(el("div", "lp-kicker", escText(entry.volume || "卷面顺序")));
    d.appendChild(el("h1", "lp-block-title", escText(entry.title)));
    if (entry.rate != null) {
      var rate = el("div", "lp-block-rate");
      var track = el("div", "lp-block-track");
      var fill = el("i");
      fill.style.width = "0%";
      track.appendChild(fill);
      rate.appendChild(track);
      rate.appendChild(el("span", "lp-block-pct", "得分率 " + pct(entry.rate)));
      d.appendChild(rate);
      requestAnimationFrame(function () {
        requestAnimationFrame(function () {
          fill.style.width = Math.round(entry.rate * 100) + "%";
        });
      });
    }
    var list = el("div", "lp-block-list");
    var shown = entry.cards.filter(function (cid) {
      var card = deck.cards[cid];
      return card && card.arranged && card.items.some(function (i) {
        return i.parts.some(function (p) { return p.included; });
      });
    });
    var totalSteps = 0;
    if (!shown.length) {
      list.appendChild(el("div", "lp-block-none", "本章题目均未安排讲评"));
    }
    shown.forEach(function (cid) {
      var card = deck.cards[cid];
      var n = cardStages(card, mode).length;
      totalSteps += n;
      var row = el("div", "lp-block-card");
      row.appendChild(el("span", "lp-block-q", "第 " + escText(card.label) + " 题"));
      row.appendChild(el("span", "lp-tier lp-tier-" + card.tier, escText(card.tier)));
      row.appendChild(el("span", "lp-block-steps", "约 " + n + " 步"));
      row.appendChild(el("span", "lp-block-r", pct(card.rate)));
      list.appendChild(row);
    });
    if (shown.length) {
      list.appendChild(el("div", "lp-block-total", "本组共约 " + totalSteps + " 步"));
    }
    d.appendChild(list);
    return d;
  }

  function buildCardScreen(card, unarranged, stageCount) {
    var d = el("div", "lp-screen lp-card-screen");
    var stem = el("div", "lp-stem");
    var stemBody = el("div", "lp-stem-body");
    card.stems.forEach(function (html, i) {
      var s = el("div", "lp-stem-item");
      s.innerHTML = (card.stems.length > 1
        ? '<div class="lp-stem-no">' + escText(card.items[i] ? card.items[i].label : "") + "</div>" : "") + html;
      stemBody.appendChild(s);
    });
    card.figures_q.forEach(function (f) {
      var img = el("img", "lp-fig");
      img.src = f.src;
      img.alt = "题图";
      stemBody.appendChild(img);
    });
    stem.appendChild(stemBody);
    d.appendChild(stem);
    var side = el("div", "lp-side");
    var strip = el("div", "lp-strip");
    strip.appendChild(el("span", "lp-tier lp-tier-" + card.tier, escText(card.tier)));
    strip.appendChild(el("span", "lp-strip-item", "第 " + escText(card.label) + " 题"));
    strip.appendChild(el("span", "lp-strip-item", "得分率 " + pct(card.rate)));
    if (stageCount != null) {
      strip.appendChild(el("span", "lp-strip-item", "约 " + stageCount + " 步"));
    }
    var skip = [];
    card.items.forEach(function (item) {
      var any = item.parts.some(function (p) { return p.included; });
      if (!any) {
        var m = /（[^）]*）\s*$/.exec(item.label || "");
        skip.push(m ? m[0].trim() : (item.label || item.id));
      }
    });
    if (skip.length) {
      strip.appendChild(el("span", "lp-strip-skip", escText(skip.join("") + "问略过")));
    }
    if (unarranged) {
      strip.appendChild(el("span", "lp-strip-unarranged", "未安排 · 课堂不出现"));
    }
    side.appendChild(strip);
    var reveal = el("div", "lp-reveal");
    side.appendChild(reveal);
    d.appendChild(side);
    return { el: d, reveal: reveal };
  }

  function errorStagePair(ec, stages) {
    if (ec.predicted) {
      stages.push({ kind: "errpred", el: predEl(ec), card: ec });
    } else {
      stages.push({ kind: "error", el: errorEl(ec), card: ec });
      stages.push({ kind: "error-detail", el: errorDetailEl(ec), card: ec });
    }
  }

  function answerEl(card) {
    var html = card.answer_html || "";
    (card.figures_a || []).forEach(function (f) {
      html += '<img class="ans-fig" src="' + srcOf(f.src) + '" alt="">';
    });
    return titled("完整答案", html, "lp-answer");
  }

  function solutionEl(card) {
    return titled("完整解答", card.solution_html || "", "lp-answer");
  }

  function summaryEl(card) {
    return titled("方法要点", card.summary_html || "", "lp-summary");
  }

  function cardTail(card, stages) {
    if (card.solution_html) {
      stages.push({ kind: "solution", el: solutionEl(card) });
    }
    if (!card.has_solution && (card.answer_html || (card.figures_a || []).length)) {
      stages.push({ kind: "answer", el: answerEl(card) });
    }
    if (card.summary_html) {
      stages.push({ kind: "summary", el: summaryEl(card) });
    }
  }

  function itemErrors(item) {
    var pool = [];
    item.parts.forEach(function (p) {
      if (!p.included) return;
      p.steps.forEach(function (s) {
        s.errors.forEach(function (e) { if (e.included) pool.push(e); });
      });
    });
    item.errors_unplaced.forEach(function (e) { if (e.included) pool.push(e); });
    return pool;
  }

  function briefStages(card, mode) {
    var stages = [];
    card.items.forEach(function (item) {
      if (item.notice && mode === "embedded") {
        stages.push({ kind: "notice", el: noticeEl(item.notice) });
      }
      var rows = distRows(item);
      if (rows) distStages(rows).forEach(function (s) { stages.push(s); });
      var pool = itemErrors(item).slice().sort(function (a, b) {
        return (b.count == null ? -1 : b.count) - (a.count == null ? -1 : a.count);
      });
      if (pool.length) errorStagePair(pool[0], stages);
      var hints = [], body = [];
      item.parts.forEach(function (p) {
        if (!p.included) return;
        p.steps.forEach(function (s) {
          if (s.hint_html) hints.push(s.hint_html);
          if (s.task_html) body.push(s.task_html);
          (s.results_html || []).forEach(function (r) {
            if (r) body.push('<div class="lp-result-line">' + r + "</div>");
          });
        });
      });
      if (body.length || hints.length) {
        var htmlAll = (hints.length
          ? '<div class="lp-sub">思路</div>' + hints.join("") +
            '<div class="lp-sub">解答</div>' : "") + body.join("");
        stages.push({ kind: "explain",
          el: titled(hints.length ? "思路与讲解" : "本问解答", htmlAll, "lp-answer") });
      }
    });
    cardTail(card, stages);
    return stages;
  }

  function cardStages(card, mode) {
    if (card.tier !== "精讲") return briefStages(card, mode);
    var stages = [];
    card.items.forEach(function (item) {
      if (item.notice && mode === "embedded") {
        stages.push({ kind: "notice", el: noticeEl(item.notice) });
      }
      var rows = distRows(item);
      if (rows) distStages(rows).forEach(function (s) { stages.push(s); });
      item.parts.forEach(function (part) {
        if (!part.included) return;
        if (part.label) stages.push({ kind: "part", el: partEl(part) });
        part.steps.forEach(function (step) {
          if (step.prompt_html) stages.push({ kind: "prompt", el: promptEl(step) });
          step.errors.forEach(function (ec) {
            if (ec.included) errorStagePair(ec, stages);
          });
          if (step.hint_html) stages.push({ kind: "hint", el: hintEl(step) });
          if (step.task_html || (step.results_html || []).length) {
            stages.push({ kind: "result", el: resultEl(step) });
          }
        });
      });
      item.errors_unplaced.forEach(function (ec) {
        if (ec.included) errorStagePair(ec, stages);
      });
    });
    cardTail(card, stages);
    return stages;
  }

  window.LessonPlayerDOM = {
    el: el, escText: escText, pct: pct,
    setAssets: setAssets,
    buildBlockScreen: buildBlockScreen,
    buildCardScreen: buildCardScreen,
    cardStages: cardStages,
  };
})();
