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
    var n = ec.count + " 人";
    return ec.denominator ? n + " / " + ec.denominator + " 人失分" : n;
  }

  function chip(text, cls) {
    return '<span class="lp-chip ' + (cls || "") + '">' + escText(text) + "</span>";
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
    d.appendChild(el("div", "lp-stage-title", "提示"));
    var body = el("div", "lp-hint-body");
    body.innerHTML = step.hint_html;
    editTarget(body, step, "hint_html");
    d.appendChild(body);
    return d;
  }

  function resultEl(step) {
    var d = el("div", "lp-stage lp-result");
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
    var head = el("div", "lp-stage-title", ec.predicted ? "易错提醒" : "这样做对吗？");
    head.appendChild(el("span", "", " " + chip(ec.source, "lp-chip-src") +
      (ec.predicted ? chip("预测", "lp-chip-predicted") : "") +
      (ec.count != null ? '<span class="lp-count">' + escText(countText(ec)) + "</span>" : "")));
    d.appendChild(head);
    var s0 = ec.samples && ec.samples[0];
    var showTitle = ec.predicted || (!ec.transcript_html && !(s0 && s0.crop));
    if (showTitle) {
      var tt = el("div", "lp-ecard-title");
      tt.innerHTML = escText(ec.title);
      editTarget(tt, ec, "title", true);
      d.appendChild(tt);
    }
    if (ec.transcript_html) {
      var t = el("div", "lp-wrong");
      t.innerHTML = ec.transcript_html;
      editTarget(t, ec, "transcript_html");
      d.appendChild(t);
    }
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
    titleSpan.innerHTML = escText(ec.title);
    editTarget(titleSpan, ec, "title", true);
    d.appendChild(head);
    if (ec.details && ec.details.length) {
      var ul = el("ul", "lp-detail-list");
      ec.details.forEach(function (text, i) {
        var li = el("li");
        li.innerHTML = escText(text);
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

  function distStages(item) {
    var dist = item.distribution;
    var total = dist.total || 1;
    var box = el("div", "lp-stage lp-dist");
    box.appendChild(el("div", "lp-stage-title", "大家的答案"));
    var fills = [];
    function bar(labelHtml, count, cls, note) {
      var row = el("div", "lp-dist-row " + cls);
      row.appendChild(el("div", "lp-dist-label", labelHtml));
      var track = el("div", "lp-dist-track");
      var fill = el("i");
      fill.style.width = "0%";
      fill._w = Math.min(100, Math.round(count / total * 100));
      fills.push(fill);
      track.appendChild(fill);
      row.appendChild(track);
      row.appendChild(el("div", "lp-dist-n", count + " 人"));
      if (note) {
        var n = el("div", "lp-dist-note");
        n.innerHTML = escText(note.pattern || "") +
          (note.explanation ? "<small>" + escText(note.explanation) + "</small>" : "");
        row.appendChild(n);
      }
      return row;
    }
    box.appendChild(bar(dist.answer_html + '<em class="lp-ok">✓</em>',
      dist.correct, "lp-dist-correct"));
    dist.groups.forEach(function (g) {
      box.appendChild(bar(g.answer_html, g.count,
        g.blank ? "lp-dist-blank" : "lp-dist-wrong", g.note));
    });
    var mark = el("div", "lp-stage lp-dist-mark");
    var grow = function () { fills.forEach(function (f) { f.style.width = f._w + "%"; }); };
    var shrink = function () { fills.forEach(function (f) { f.style.width = "0%"; }); };
    var done = function () { box.classList.add("lp-done"); };
    var undone = function () { box.classList.remove("lp-done"); };
    return [{ kind: "dist", el: box, apply: grow, undo: function () { shrink(); undone(); } },
            { kind: "dist-answer", el: mark, apply: done, undo: undone }];
  }

  /* ---------- screen builders ---------- */

  function buildBlockScreen(entry, deck) {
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
    if (!shown.length) {
      list.appendChild(el("div", "lp-block-none", "本章题目均未安排讲评"));
    }
    shown.forEach(function (cid) {
      var card = deck.cards[cid];
      var row = el("div", "lp-block-card");
      row.appendChild(el("span", "lp-block-q", "第 " + escText(card.label) + " 题"));
      row.appendChild(el("span", "lp-tier lp-tier-" + card.tier, escText(card.tier)));
      row.appendChild(el("span", "lp-block-r", pct(card.rate)));
      list.appendChild(row);
    });
    d.appendChild(list);
    return d;
  }

  function buildCardScreen(card, unarranged) {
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
    strip.appendChild(el("span", "lp-strip-item",
      "未满分 " + card.not_full + "/" + card.of + " 人"));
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
    stages.push({ kind: "error", el: errorEl(ec), card: ec });
    stages.push({ kind: "error-detail", el: errorDetailEl(ec), card: ec });
  }

  function answerEl(card) {
    var html = card.answer_html || "";
    (card.figures_a || []).forEach(function (f) {
      html += '<img class="ans-fig" src="' + srcOf(f.src) + '" alt="">';
    });
    return titled("完整答案", html, "lp-answer");
  }

  function briefStages(card) {
    var stages = [];
    var flat = [];
    card.items.forEach(function (item) {
      var pool = [];
      item.parts.forEach(function (p) {
        if (p.included) p.steps.forEach(function (s) {
          s.errors.forEach(function (e) { if (e.included) pool.push(e); });
        });
      });
      item.errors_unplaced.forEach(function (e) { if (e.included) pool.push(e); });
      flat.push.apply(flat, pool.map(function (e) { return { item: item, ec: e }; }));
    });
    var real = flat.filter(function (x) { return !x.ec.predicted; });
    var chosen = real.length
      ? real.slice().sort(function (a, b) {
          return (b.ec.count == null ? -1 : b.ec.count) - (a.ec.count == null ? -1 : a.ec.count);
        }).slice(0, 2)
      : flat.slice(0, 2);
    card.items.forEach(function (item) {
      if (item.notice) stages.push({ kind: "notice", el: noticeEl(item.notice) });
      if (item.distribution) {
        distStages(item).forEach(function (s) { stages.push(s); });
      }
      chosen.forEach(function (x) {
        if (x.item === item) errorStagePair(x.ec, stages);
      });
    });
    if (card.answer_html || (card.figures_a || []).length) {
      stages.push({ kind: "answer", el: answerEl(card) });
    }
    if (card.summary_html) {
      stages.push({ kind: "summary", el: titled("方法要点", card.summary_html, "lp-summary") });
    }
    return stages;
  }

  function cardStages(card) {
    if (card.tier !== "精讲") return briefStages(card);
    var stages = [];
    card.items.forEach(function (item) {
      if (item.notice) stages.push({ kind: "notice", el: noticeEl(item.notice) });
      if (item.distribution) {
        distStages(item).forEach(function (s) { stages.push(s); });
      }
      item.parts.forEach(function (part) {
        if (!part.included) return;
        if (part.label) stages.push({ kind: "part", el: partEl(part) });
        part.steps.forEach(function (step) {
          if (step.prompt_html) stages.push({ kind: "prompt", el: promptEl(step) });
          step.errors.forEach(function (ec) {
            if (ec.included) errorStagePair(ec, stages);
          });
          if (step.hint_html) stages.push({ kind: "hint", el: hintEl(step) });
          if (step.task_html || step.results_html.length) {
            stages.push({ kind: "result", el: resultEl(step) });
          }
        });
      });
      item.errors_unplaced.forEach(function (ec) {
        if (ec.included) errorStagePair(ec, stages);
      });
    });
    if (card.answer_html || (card.figures_a || []).length) {
      stages.push({ kind: "answer", el: answerEl(card) });
    }
    if (card.summary_html) {
      stages.push({ kind: "summary", el: titled("方法要点", card.summary_html, "lp-summary") });
    }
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
