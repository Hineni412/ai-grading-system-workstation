/* Left outline: batch tier bar, 不讲 fold, in-block drag sort. In-memory only. */
(function () {
  "use strict";
  var DOM = window.LessonPlayerDOM;
  var el = DOM.el, esc = DOM.escText, pct = DOM.pct;
  var TIERS = ["精讲", "略讲", "不讲"];

  function tierCheckbox(tier, deck, ctx) {
    var box = el("label", "ed-batch");
    var cb = el("input");
    cb.type = "checkbox";
    var cards = Object.values(deck.cards).filter(function (c) { return c.tier === tier; });
    var n = cards.filter(function (c) { return c.arranged; }).length;
    cb.checked = cards.length > 0 && n === cards.length;
    cb.indeterminate = n > 0 && n < cards.length;
    cb.disabled = !cards.length;
    cb.addEventListener("change", function () {
      var target = !(n === cards.length);
      cards.forEach(function (c) { c.arranged = target; });
      ctx.onMutate(); ctx.rerender();
    });
    box.appendChild(cb);
    box.appendChild(el("span", "", " " + tier + " 已选 " + n + "/" + cards.length));
    return box;
  }

  function cardRow(card, ctx, draggable) {
    var row = el("div", "ed-card" + (ctx.selectedId === card.id ? " ed-card-sel" : "") +
                 (card.arranged ? "" : " ed-card-off"));
    row.draggable = !!draggable;
    row._cardId = card.id;
    var head = el("div", "ed-card-head");
    if (draggable) head.appendChild(el("span", "ed-grip", "⋮⋮"));
    var cb = el("input"); cb.type = "checkbox"; cb.checked = !!card.arranged;
    cb.title = "安排进讲评";
    cb.addEventListener("change", function () {
      if (cb.checked && card.tier === "不讲") card.tier = "略讲";
      card.arranged = cb.checked;
      ctx.onMutate(); ctx.rerender();
    });
    head.appendChild(cb);
    var label = el("button", "ed-card-label", "第 " + esc(card.label) + " 题");
    label.type = "button";
    label.addEventListener("click", function () { ctx.onSelect("card", card.id); });
    head.appendChild(label);
    var tier = el("button", "lp-tier lp-tier-" + card.tier, card.tier);
    tier.type = "button";
    tier.title = card.tier_estimated ? "参考分档（无得分率），点击切换" : "点击切换讲法";
    tier.addEventListener("click", function () {
      var prev = card.tier;
      card.tier = TIERS[(TIERS.indexOf(card.tier) + 1) % TIERS.length];
      if (card.tier === "不讲") card.arranged = false;
      else if (prev === "不讲") card.arranged = true;
      ctx.onMutate(); ctx.rerender();
    });
    head.appendChild(tier);
    head.appendChild(el("span", "ed-card-rate", pct(card.rate)));
    head.appendChild(el("span", "ed-card-nf", "未满分 " + card.not_full));
    row.appendChild(head);
    var partCount = card.items.reduce(function (n, i) { return n + i.parts.length; }, 0);
    if ((card.links || []).length || partCount > 1) {
      var body = el("div", "ed-card-body");
      if ((card.links || []).length) {
        var lk = el("div", "ed-link", esc(card.links.join("；")));
        lk.title = card.links.join("\n");
        body.appendChild(lk);
      }
      if (partCount > 1) {
        card.items.forEach(function (item) {
          item.parts.forEach(function (part) {
            var pl = el("label", "ed-part");
            var pcb = el("input"); pcb.type = "checkbox"; pcb.checked = !!part.included;
            pcb.addEventListener("change", function () {
              part.included = pcb.checked; ctx.onMutate();
            });
            pl.appendChild(pcb);
            pl.appendChild(document.createTextNode(
              " 包含" + (part.label ? " " + part.label : "该问") +
              "（" + part.steps.length + " 步）"));
            body.appendChild(pl);
          });
        });
      }
      row.appendChild(body);
    }
    return row;
  }

  /* ---------- HTML5 drag sort within one entry ---------- */

  function wireDrag(container, entry, ctx) {
    var dragId = null;
    container.addEventListener("dragstart", function (e) {
      var row = e.target.closest && e.target.closest(".ed-card");
      if (!row || !row._cardId) return;
      dragId = row._cardId;
      row.classList.add("is-drag-source");
      e.dataTransfer.effectAllowed = "move";
      e.dataTransfer.setData("text/plain", dragId);
    });
    container.addEventListener("dragover", function (e) {
      if (!dragId) return;
      var row = e.target.closest && e.target.closest(".ed-card");
      container.querySelectorAll(".is-drop-before,.is-drop-after").forEach(function (r) {
        r.classList.remove("is-drop-before", "is-drop-after");
      });
      container.classList.remove("is-drop-end");
      if (row && row._cardId !== dragId) {
        e.preventDefault();
        e.dataTransfer.dropEffect = "move";
        var rc = row.getBoundingClientRect();
        row.classList.add(e.clientY < rc.top + rc.height / 2 ? "is-drop-before" : "is-drop-after");
      } else if (!row) {
        var rows = container.querySelectorAll(".ed-card");
        var last = rows[rows.length - 1];
        if (last && e.clientY > last.getBoundingClientRect().bottom) {
          e.preventDefault();
          e.dataTransfer.dropEffect = "move";
          container.classList.add("is-drop-end");
        }
      }
    });
    container.addEventListener("drop", function (e) {
      if (!dragId) return;
      var row = e.target.closest && e.target.closest(".ed-card");
      var arr = entry.cards;
      var from = arr.indexOf(dragId);
      if (from < 0) return;
      var to = null;
      if (row && row._cardId && row._cardId !== dragId) {
        var rc = row.getBoundingClientRect();
        var before = e.clientY < rc.top + rc.height / 2;
        to = arr.indexOf(row._cardId) + (before ? 0 : 1);
      } else if (!row) {
        var rows = container.querySelectorAll(".ed-card");
        var last = rows[rows.length - 1];
        if (!(last && e.clientY > last.getBoundingClientRect().bottom)) return;
        to = arr.length;
      } else return;
      e.preventDefault();
      arr.splice(from, 1);
      if (to > from) to -= 1;
      arr.splice(to, 0, dragId);
      ctx.onMutate(); ctx.rerender();
    });
    container.addEventListener("dragend", function () {
      dragId = null;
      container.querySelectorAll(".is-drag-source,.is-drop-before,.is-drop-after")
        .forEach(function (r) { r.classList.remove("is-drag-source", "is-drop-before", "is-drop-after"); });
      container.classList.remove("is-drop-end");
    });
  }

  /* ---------- render ---------- */

  function render(box, deck, entries, ctx) {
    box.textContent = "";
    var bar = el("div", "ed-batchbar");
    bar.appendChild(tierCheckbox("精讲", deck, ctx));
    bar.appendChild(tierCheckbox("略讲", deck, ctx));
    var bujiang = Object.values(deck.cards).filter(function (c) { return c.tier === "不讲"; }).length;
    bar.appendChild(el("span", "ed-batch ed-batch-mute", "不讲 " + bujiang + " 题 · 默认不选"));
    box.appendChild(bar);
    entries.forEach(function (entry) {
      var b = el("div", "ed-block");
      var head = el("button", "ed-block-head");
      head.type = "button";
      head.innerHTML = esc(entry.title) +
        '<span class="ed-block-rate">' + pct(entry.rate) + "</span>";
      head.addEventListener("click", function () { ctx.onSelect("block", entry.id); });
      b.appendChild(head);
      var main = el("div", "ed-block-main");
      var skip = [];
      entry.cards.forEach(function (cid) {
        var card = deck.cards[cid];
        if (!card) return;
        if (card.tier === "不讲") { skip.push(card); return; }
        main.appendChild(cardRow(card, ctx, true));
      });
      wireDrag(main, entry, ctx);
      b.appendChild(main);
      if (skip.length) {
        var key = "fold:" + entry.id;
        var open = !!ctx.ui[key];
        var fold = el("button", "ed-fold", "不讲 · " + skip.length + " 题（得分率 ≥70%）" + (open ? "▾" : "▸"));
        fold.type = "button";
        fold.addEventListener("click", function () {
          ctx.ui[key] = !open; ctx.rerender();
        });
        b.appendChild(fold);
        if (open) {
          var flist = el("div", "ed-fold-list");
          skip.forEach(function (card) { flist.appendChild(cardRow(card, ctx, false)); });
          b.appendChild(flist);
        }
      }
      box.appendChild(b);
    });
  }

  window.EditorOutline = { render: render };
})();
