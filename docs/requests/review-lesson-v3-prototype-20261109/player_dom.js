/* DOM builders for the v3 prototype player (classroom only, read-only). */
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

  function srcOf(crop) {
    return crop && String(crop).indexOf("asset:") === 0
      ? (ASSETS[String(crop).slice(6)] || crop) : crop;
  }
  var ASSETS = {};
  function setAssets(a) { ASSETS = a || {}; }

  function tagHtml(tag) {
    return tag ? '<div class="lp-item-tag">' + escText(tag) + "</div>" : "";
  }

  function titled(title, bodyHtml, cls, tag) {
    var d = el("div", "lp-stage " + (cls || ""));
    d.appendChild(el("div", "lp-stage-title", escText(title)));
    var b = el("div", "lp-body");
    b.innerHTML = tagHtml(tag) + bodyHtml;
    d.appendChild(b);
    return d;
  }

  /* ---------- proto stage builders ---------- */

  function protoDistEl(s) {
    var dist = s.dist || {};
    var total = dist.total || 1;
    var box = el("div", "lp-stage lp-dist");
    box.appendChild(el("div", "lp-stage-title", "大家的答案"));
    var body = el("div", "lp-body lp-dist-body");
    body.innerHTML = tagHtml(s.tag);
    (dist.rows || []).forEach(function (r) {
      var row = el("div", "lp-dist-row " + (r.cls || ""));
      row.appendChild(el("div", "lp-dist-label", r.label || ""));
      var track = el("div", "lp-dist-track");
      var fill = el("i");
      var w = r.count == null ? 0 : Math.min(100, Math.round(r.count / total * 100));
      fill.style.width = "0%";
      fill._w = w;
      fill._n = r.count;
      track.appendChild(fill);
      row.appendChild(track);
      row.appendChild(el("div", "lp-dist-n",
        r.count == null ? "—" : r.count + " 人"));
      if (r.note) {
        var n = el("div", "lp-dist-note");
        n.innerHTML = r.note;
        row.appendChild(n);
      }
      body.appendChild(row);
    });
    box.appendChild(body);
    var fills = [];
    body.querySelectorAll(".lp-dist-track i").forEach(function (f) { fills.push(f); });
    box._distApply = function () {
      fills.forEach(function (f) { f.style.width = f._w + "%"; });
      box.classList.add("lp-done");
    };
    box._distUndo = function () {
      fills.forEach(function (f) { f.style.width = "0%"; });
      box.classList.remove("lp-done");
    };
    return box;
  }

  function protoPromptEl(s) {
    var d = el("div", "lp-stage lp-prompt");
    d.appendChild(el("div", "lp-stage-title", escText(s.title || "想一想")));
    var body = el("div", "lp-body lp-prompt-body");
    body.innerHTML = tagHtml(s.tag) + (s.html || "");
    d.appendChild(body);
    return d;
  }

  function protoExplainEl(s) {
    return titled(s.title || "讲解", s.html || "", "lp-explain", s.tag);
  }

  function protoErrorEl(s) {
    var ec = s.error || {};
    var d = el("div", "lp-stage lp-error");
    var head = el("div", "lp-stage-title", "这样做对吗？");
    var cnt = countText(ec);
    if (cnt) head.appendChild(el("span", "lp-count", " " + escText(cnt)));
    d.appendChild(head);
    var body = el("div", "lp-body");
    body.innerHTML = tagHtml(s.tag);
    if (ec.transcript_html) {
      var t = el("div", "lp-wrong");
      t.innerHTML = ec.transcript_html;
      body.appendChild(t);
    }
    var s0 = ec.samples && ec.samples[0];
    if (s0 && s0.crop) {
      var img = el("img", "lp-thumb");
      img.src = srcOf(s0.crop);
      img.alt = s0.label || "作答样本";
      img._card = ec;
      body.appendChild(img);
    }
    d.appendChild(body);
    return d;
  }

  function protoErrDetailEl(s) {
    var ec = s.error || {};
    var d = el("div", "lp-stage lp-error-detail");
    var head = el("div", "lp-stage-title");
    var titleSpan = el("span", "lp-detail-title");
    titleSpan.innerHTML = ec.title || "";
    head.appendChild(titleSpan);
    d.appendChild(head);
    var body = el("div", "lp-body");
    body.innerHTML = tagHtml(s.tag);
    if (ec.details && ec.details.length) {
      var ul = el("ul", "lp-detail-list");
      ec.details.forEach(function (text) {
        var li = el("li");
        li.innerHTML = text;
        ul.appendChild(li);
      });
      body.appendChild(ul);
    }
    if (ec.fix_html) {
      var fix = el("div", "lp-fix");
      fix.innerHTML = "<b>订正：</b><span class=\"lp-fix-body\"></span>";
      fix.querySelector(".lp-fix-body").innerHTML = ec.fix_html;
      body.appendChild(fix);
    }
    d.appendChild(body);
    return d;
  }

  function protoErrPredEl(s) {
    var ec = s.error || {};
    var htmlParts = ['<div class="lp-ecard-title">' + (ec.title || "") + "</div>"];
    if (ec.details && ec.details.length) {
      htmlParts.push('<ul class="lp-detail-list">' + ec.details.map(function (t) {
        return "<li>" + t + "</li>";
      }).join("") + "</ul>");
    }
    if (ec.fix_html) htmlParts.push('<div class="lp-fix"><b>订正：</b>' + ec.fix_html + "</div>");
    return titled("常见错误", htmlParts.join(""), "lp-error-pred", s.tag);
  }

  function protoAnswerEl(s) {
    var html = s.html || "";
    (s.figs || []).forEach(function (f) {
      html += '<img class="ans-fig" src="' + srcOf(f.src) + '" alt="">';
    });
    return titled(s.title || "完整答案", html, "lp-answer", s.tag);
  }

  function protoStageEl(s) {
    switch (s.kind) {
      case "dist": return protoDistEl(s);
      case "prompt": return protoPromptEl(s);
      case "explain": return protoExplainEl(s);
      case "error": return protoErrorEl(s);
      case "errdetail": return protoErrDetailEl(s);
      case "errpred": return protoErrPredEl(s);
      case "answer": return protoAnswerEl(s);
      case "summary": return titled("方法要点", s.html || "", "lp-summary", s.tag);
      default: return titled("", s.html || "", "", s.tag);
    }
  }

  function protoStages(card) {
    var stages = [];
    var proto = card.proto || {};
    (proto.items || []).forEach(function (it) {
      (it.stages || []).forEach(function (s) {
        var node = protoStageEl(s);
        var st = { kind: s.kind, el: node };
        if (node._distApply) {
          st.apply = node._distApply;
          st.undo = node._distUndo;
        }
        stages.push(st);
      });
    });
    if (proto.full_answer_html) {
      stages.push({ kind: "answer",
        el: titled("完整解答", proto.full_answer_html, "lp-answer") });
    }
    if (proto.answer_html || (proto.answer_figs || []).length) {
      stages.push({ kind: "answer",
        el: protoAnswerEl({ html: proto.answer_html, figs: proto.answer_figs }) });
    }
    if (proto.summary_html) {
      stages.push({ kind: "summary",
        el: titled("方法要点", proto.summary_html, "lp-summary") });
    }
    return stages;
  }

  /* ---------- screens ---------- */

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
      return card && card.arranged && card.proto;
    });
    var totalSteps = 0;
    if (!shown.length) {
      list.appendChild(el("div", "lp-block-none", "本章题目均未安排讲评"));
    }
    shown.forEach(function (cid) {
      var card = deck.cards[cid];
      var proto = card.proto || {};
      totalSteps += proto.stage_count || 0;
      var row = el("div", "lp-block-card");
      row.appendChild(el("span", "lp-block-q", "第 " + escText(card.label) + " 题"));
      row.appendChild(el("span", "lp-tier lp-tier-" + card.tier, escText(card.tier)));
      row.appendChild(el("span", "lp-block-steps", "约 " + (proto.stage_count || 0) + " 步"));
      row.appendChild(el("span", "lp-block-r", pct(card.rate)));
      list.appendChild(row);
    });
    if (shown.length) {
      list.appendChild(el("div", "lp-block-total", "本组共约 " + totalSteps + " 步"));
    }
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
      "约 " + ((card.proto || {}).stage_count || 0) + " 步"));
    var proto = card.proto || {};
    if (proto.skip) {
      strip.appendChild(el("span", "lp-strip-skip", escText(proto.skip)));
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

  window.LessonPlayerDOM = {
    el: el, escText: escText, pct: pct,
    setAssets: setAssets,
    buildBlockScreen: buildBlockScreen,
    buildCardScreen: buildCardScreen,
    protoStages: protoStages,
  };
})();
