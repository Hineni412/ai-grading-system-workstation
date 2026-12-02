/* Classroom player controller for the read-only lesson deck. */
(function () {
  "use strict";
  var DOM = window.LessonPlayerDOM;

  /* Bank answer HTML carries full-width punctuation inside data-latex
     (e.g. (\frac{48}{5}，−\frac{42}{5})); KaTeX rejects it and leaves the
     raw source visible. Normalize to ASCII/LaTeX-safe forms before render. */
  function cleanLatex(src) {
    return String(src || "")
      .replace(/，/g, ",").replace(/；/g, ";").replace(/：/g, ":")
      .replace(/（/g, "(").replace(/）/g, ")")
      .replace(/、/g, ",").replace(/。/g, ".")
      .replace(/−/g, "-").replace(/﹣/g, "-").replace(/－/g, "-")
      .replace(/＝/g, "=").replace(/％/g, "\\%").replace(/　/g, " ")
      .replace(/[０-９]/g, function (d) {
        return String(d.charCodeAt(0) - 0xFF10);
      });
  }

  function renderMath(root) {
    if (!window.katex) return;
    root.querySelectorAll(".qm[data-latex]").forEach(function (el) {
      if (el._katexDone) return;
      var display = el.classList.contains("qm--display") ||
        el.classList.contains("qm-display") || el.dataset.display === "true";
      try {
        window.katex.render(cleanLatex(el.dataset.latex), el, {
          throwOnError: false, displayMode: display,
        });
      } catch (e) { /* keep source text */ }
      el._katexDone = true;
    });
  }

  /* Bank images arrive as <img data-lesson-asset="bank:.."> without src;
     resolve them from the card's own assets first, then deck-wide assets. */
  function resolveAssets(rootEl, card, deckAssets) {
    rootEl.querySelectorAll("img[data-lesson-asset]").forEach(function (img) {
      if (img.src) return;
      var key = img.getAttribute("data-lesson-asset");
      var uri = (card && card.assets && card.assets[key]) ||
        (deckAssets && deckAssets[key]) || "";
      if (uri) img.src = uri;
    });
  }

  /* Editable capture: keep .qm spans (with data-latex) and asset <img> tags
     re-renderable — store the latex source inside the span and drop src. */
  function cleanEditHtml(node) {
    var clone = node.cloneNode(true);
    clone.querySelectorAll(".qm[data-latex]").forEach(function (sp) {
      sp.textContent = sp.getAttribute("data-latex") || "";
    });
    clone.querySelectorAll("img[data-lesson-asset]").forEach(function (im) {
      im.removeAttribute("src");
    });
    return clone.innerHTML;
  }

  function mount(root, deck, opts) {
    opts = opts || {};
    var state = { screens: [], index: 0, stages: [], idx: 0,
                  editable: !!opts.editable, screenEl: null };
    if (DOM.setAssets) DOM.setAssets(deck.assets);
    root.classList.add("lp-root");
    root.tabIndex = -1;

    var stage = DOM.el("div", "lp-stage-area");
    var foot = DOM.el("div", "lp-foot");
    root.textContent = "";
    root.appendChild(stage);
    if (opts.mode !== "bare") root.appendChild(foot);

    var toast = DOM.el("div", "lp-toast");
    root.appendChild(toast);
    var toastTimer = null;
    function hint(text) {
      toast.textContent = text;
      toast.classList.add("lp-toast-on");
      clearTimeout(toastTimer);
      toastTimer = setTimeout(function () { toast.classList.remove("lp-toast-on"); }, 2200);
    }

    /* ---------- screens ---------- */

    function hasPart(card) {
      return card.items.some(function (i) {
        return i.parts.some(function (p) { return p.included; });
      });
    }

    function buildScreens() {
      var screens = [];
      var embedded = opts.mode === "embedded";
      (deck.views[opts.view === "paper" ? "paper" : "chapter"] || []).forEach(function (entry) {
        var cards = [];
        entry.cards.forEach(function (cid) {
          var card = deck.cards[cid];
          if (card && card.arranged && hasPart(card)) {
            cards.push({ id: "c:" + cid, type: "card", card: card,
                         title: "第 " + card.label + " 题" });
          } else if (card && embedded && hasPart(card)) {
            cards.push({ id: "c:" + cid, type: "card", card: card, unarranged: true,
                         title: "第 " + card.label + " 题" });
          }
        });
        if (embedded || cards.length) {
          screens.push({ id: "b:" + entry.id, type: "block", entry: entry,
                         title: entry.title });
        }
        screens.push.apply(screens, cards);
      });
      return screens;
    }

    function footBtn(label, fn, cls) {
      var b = DOM.el("button", "lp-btn " + (cls || ""));
      b.type = "button";
      b.textContent = label;
      b.addEventListener("click", fn);
      return b;
    }

    var progress = DOM.el("span", "lp-progress");
    function drawFoot() {
      var c = state.compact;
      foot.textContent = "";
      foot.appendChild(footBtn("‹ 上一步", prev));
      foot.appendChild(footBtn("下一步 ›", next));
      foot.appendChild(progress);
      foot.appendChild(footBtn(c ? "重置" : "本题重置", reset));
      foot.appendChild(footBtn(c ? "‹ 上题" : "‹‹ 上一题", prevScreen));
      foot.appendChild(footBtn(c ? "下题 ›" : "下一题 ››", nextScreen));
      foot.appendChild(footBtn("目录", outline));
      foot.appendChild(footBtn("全屏", fullscreen));
      var cur = state.screens[state.index];
      progress.textContent = !cur ? "" : cur.type === "card"
        ? state.idx + " / " + state.stages.length : cur.entry.title;
    }

    function render() {
      var screen = state.screens[state.index];
      state.stages = [];
      state.idx = 0;
      stage.textContent = "";
      if (!screen) return;
      if (screen.type === "block") {
        state.screenEl = DOM.buildBlockScreen(screen.entry, deck, opts.mode);
      } else {
        state.stages = DOM.cardStages(screen.card, opts.mode);
        var built = DOM.buildCardScreen(screen.card, screen.unarranged,
                                       state.stages.length);
        state.screenEl = built.el;
        state.stages.forEach(function (s) { built.reveal.appendChild(s.el); });
      }
      stage.appendChild(state.screenEl);
      if (screen.type === "card") {
        resolveAssets(stage, screen.card, deck.assets);
      }
      renderMath(stage);
      applyEditable();
      drawFoot();
      if (opts.onShow) opts.onShow(screen);
    }

    function show(id) {
      var i = state.screens.findIndex(function (s) { return s.id === id; });
      if (i >= 0) { state.index = i; render(); }
    }

    function nextScreen() {
      if (state.index < state.screens.length - 1) { state.index += 1; render(); }
      else hint("已经是最后一屏");
    }

    function prevScreen() {
      if (state.index > 0) { state.index -= 1; render(); }
      else hint("已经是第一屏");
    }

    function next() {
      if (!state.stages.length) { nextScreen(); return; }
      if (state.idx >= state.stages.length) {
        hint("本题已全部展开，按 PageDown 进入下一题");
        return;
      }
      var s = state.stages[state.idx];
      s.el.classList.add("lp-on");
      if (s.el._flash) s.el.classList.add("lp-flash");
      if (s.apply) s.apply();
      renderMath(s.el);
      state.idx += 1;
      drawFoot();
      requestAnimationFrame(function () {
        var box = s.el.parentElement;
        if (!box || !s.el.isConnected || !s.el.classList.contains("lp-on")) return;
        var sr = s.el.getBoundingClientRect(), br = box.getBoundingClientRect();
        var delta = sr.bottom > br.bottom ? sr.bottom - br.bottom + 12
                  : sr.top < br.top ? sr.top - br.top - 12 : 0;
        if (delta) box.scrollTo({ top: box.scrollTop + delta, behavior:
          window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "instant" : "smooth" });
      });
    }

    function prev() {
      if (state.idx <= 0) return;
      state.idx -= 1;
      var s = state.stages[state.idx];
      s.el.classList.remove("lp-on", "lp-flash");
      if (s.undo) s.undo();
      drawFoot();
    }

    function reset() { render(); }

    /* ---------- outline / zoom / fullscreen ---------- */

    var overlay = null;
    function closeOverlay() {
      if (overlay) { overlay.remove(); overlay = null; }
    }
    function outline() {
      closeOverlay();
      overlay = DOM.el("div", "lp-overlay");
      var box = DOM.el("div", "lp-outline");
      box.appendChild(DOM.el("div", "lp-outline-title", "本课目录"));
      state.screens.forEach(function (s, i) {
        var row = DOM.el("button", "lp-outline-row" +
          (i === state.index ? " lp-outline-cur" : ""));
        row.type = "button";
        row.textContent = s.title;
        row.addEventListener("click", function () {
          state.index = i; render(); closeOverlay();
        });
        box.appendChild(row);
      });
      overlay.appendChild(box);
      overlay.addEventListener("click", function (e) {
        if (e.target === overlay) closeOverlay();
      });
      root.appendChild(overlay);
    }

    function zoom(img) {
      closeOverlay();
      overlay = DOM.el("div", "lp-overlay");
      var box = DOM.el("div", "lp-zoom");
      var big = DOM.el("img", "lp-zoom-img");
      big.src = img.src;
      box.appendChild(big);
      var bar = DOM.el("div", "lp-zoom-bar");
      var ec = img._card;
      if (ec && ec.focus) {
        var fb = footBtn("聚焦", function () {
          var f = ec.focus;
          var on = big.classList.toggle("lp-zoomed");
          if (on) {
            var scale = Math.min(1 / Math.max(f[2], 0.05), 1 / Math.max(f[3], 0.05), 4);
            big.style.transformOrigin = ((f[0] + f[2] / 2) * 100) + "% " +
                                        ((f[1] + f[3] / 2) * 100) + "%";
            big.style.transform = "scale(" + scale + ")";
          } else {
            big.style.transform = "";
          }
          fb.textContent = on ? "退出聚焦" : "聚焦";
        });
        bar.appendChild(fb);
      }
      bar.appendChild(footBtn("关闭", closeOverlay));
      box.appendChild(bar);
      overlay.appendChild(box);
      overlay.addEventListener("click", function (e) {
        if (e.target === overlay) closeOverlay();
      });
      root.appendChild(overlay);
    }

    function fullscreen() {
      var p = document.fullscreenElement
        ? document.exitFullscreen()
        : root.requestFullscreen && root.requestFullscreen();
      if (p && p.catch) p.catch(function () { hint("无法进入全屏，窗口模式继续使用"); });
    }

    /* ---------- editable ---------- */

    function applyEditable() {
      stage.querySelectorAll("[data-edit]").forEach(function (elm) {
        elm.contentEditable = state.editable ? "true" : "false";
      });
    }
    stage.addEventListener("input", function (e) {
      var t = e.target.closest && e.target.closest("[data-edit]");
      if (t && t._edit) {
        t._edit.obj[t._edit.key] = t.hasAttribute("data-edit-text")
          ? t.textContent : cleanEditHtml(t);
        if (opts.onEdit) opts.onEdit();
      }
    });
    stage.addEventListener("click", function (e) {
      var img = e.target.closest && e.target.closest(".lp-thumb");
      if (img) zoom(img);
    });

    function setEditable(b) {
      state.editable = !!b;
      applyEditable();
    }

    /* ---------- keys ---------- */

    function typing(e) {
      var t = e.target;
      return t && (t.tagName === "INPUT" || t.tagName === "TEXTAREA" ||
                   t.tagName === "SELECT" || t.isContentEditable);
    }
    function onKey(e) {
      if (opts.mode === "embedded" && !root.contains(document.activeElement)) return;
      var stack = window.__lpStack || [];
      if (stack.length && stack[stack.length - 1] !== controller) return;
      if (overlay) {
        if (e.key === "Escape") { closeOverlay(); e.preventDefault(); }
        return;
      }
      if (typing(e)) return;
      switch (e.key) {
        case "ArrowRight": case " ": case "Enter": next(); e.preventDefault(); break;
        case "ArrowLeft": case "Backspace": prev(); e.preventDefault(); break;
        case "PageDown": nextScreen(); e.preventDefault(); break;
        case "PageUp": prevScreen(); e.preventDefault(); break;
        case "n": case "N": nextScreen(); break;
        case "p": case "P": prevScreen(); break;
        case "r": case "R": reset(); break;
        case "Home": state.index = 0; render(); break;
        case "o": case "O": outline(); break;
        case "f": case "F": fullscreen(); break;
      }
    }
    document.addEventListener("keydown", onKey);

    /* ---------- compact layout for narrow embeds ---------- */

    var ro = null;
    if (window.ResizeObserver) {
      ro = new ResizeObserver(function () {
        var c = root.clientWidth > 0 && root.clientWidth < 1000;
        if (c !== state.compact) {
          state.compact = c;
          root.classList.toggle("lp-compact", c);
          drawFoot();
        }
      });
      ro.observe(root);
    }

    /* ---------- public ---------- */

    var controller = {
      show: show, next: next, prev: prev, reset: reset,
      nextScreen: nextScreen, prevScreen: prevScreen,
      setEditable: setEditable,
      refresh: function () { state.screens = buildScreens(); render(); },
      current: function () { return state.screens[state.index]; },
      screens: function () { return state.screens.slice(); },
      revealAll: function () { while (state.idx < state.stages.length) next(); },
      destroy: function () {
        document.removeEventListener("keydown", onKey);
        if (ro) ro.disconnect();
        closeOverlay();
        var stack = window.__lpStack || [];
        var at = stack.indexOf(controller);
        if (at >= 0) stack.splice(at, 1);
        root.textContent = "";
      },
    };
    (window.__lpStack = window.__lpStack || []).push(controller);
    state.screens = buildScreens();
    render();
    return controller;
  }

  window.LessonPlayer = { mount: mount };
})();
