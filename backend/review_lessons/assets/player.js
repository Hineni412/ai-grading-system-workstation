/* Navigation and presentation state for the shared classroom player. */
(function () {
  "use strict";
  var DOM = window.LessonPlayerDOM;

  function cleanLatex(src) {
    return String(src || "")
      .replace(/，/g, ",").replace(/；/g, ";").replace(/：/g, ":")
      .replace(/（/g, "(").replace(/）/g, ")")
      .replace(/、/g, ",").replace(/。/g, ".")
      .replace(/−/g, "-").replace(/﹣/g, "-").replace(/－/g, "-")
      .replace(/＝/g, "=").replace(/％/g, "\\%").replace(/　/g, " ")
      .replace(/_{2,}/g, function (run) {
        return "\\underline{\\hspace{" + (run.length * .45).toFixed(2) + "em}}";
      })
      .replace(/[０-９]/g, function (digit) {
        return String(digit.charCodeAt(0) - 0xFF10);
      });
  }

  function renderMath(root) {
    if (!window.katex) return;
    root.querySelectorAll(".qm[data-latex]").forEach(function (span) {
      var display = span.classList.contains("qm--display") ||
        span.classList.contains("qm-display") || span.dataset.display === "true";
      try {
        span.innerHTML = window.katex.renderToString(cleanLatex(span.dataset.latex), {
          throwOnError: true, displayMode: display,
        });
      } catch (error) {
        if (!(error instanceof window.katex.ParseError)) throw error;
      }
    });
  }

  function resolveAssets(root, card, deckAssets) {
    root.querySelectorAll("img[data-lesson-asset]").forEach(function (image) {
      var key = image.dataset.lessonAsset;
      var uri = (card.assets && card.assets[key]) || (deckAssets && deckAssets[key]);
      if (uri) image.src = uri;
    });
  }

  function isPlayable(card) {
    return card.arranged && card.tier !== "不讲" && card.items.some(DOM.hasPart);
  }

  function button(label, action, cls) {
    var node = DOM.el("button", cls || "lp-btn", label);
    node.type = "button";
    node.addEventListener("click", action);
    return node;
  }

  function progressMeter(name) {
    var label = DOM.el("span", "lp-meter-label");
    var bar = DOM.el("progress", "lp-meter-bar");
    bar.setAttribute("aria-label", name);
    var meter = DOM.el("div", "lp-meter");
    meter.append(label, bar);
    return {
      node: meter,
      update: function (position, total, title) {
        var count = position + " / " + total;
        label.textContent = name + " " + count + (title ? " · " + title : "");
        bar.max = Math.max(total, 1);
        bar.value = position;
        bar.setAttribute("aria-valuetext", count + (title ? "，" + title : ""));
      },
    };
  }

  function mount(root, deck, opts) {
    opts = opts || {};
    var state = { screens: [], index: 0, stages: [], step: 0, modules: 0, questions: 0 };

    var progress = DOM.el("div", "lp-lesson-progress");
    var moduleMeter = progressMeter(opts.view === "paper" ? "卷面分段" : "知识模块");
    var questionMeter = progressMeter("全课题目");
    progress.append(moduleMeter.node, questionMeter.node);
    var stage = DOM.el("div", "lp-stage-area");
    var foot = DOM.el("div", "lp-foot");
    var stepMeter = progressMeter("本题");
    foot.append(button("‹ 上一步", prev), button("下一步 ›", next), stepMeter.node,
      button("重置", render), button("上一题", prevScreen), button("下一题", nextScreen),
      button("目录", outline), button("全屏", fullscreen));
    var toast = DOM.el("div", "lp-toast");
    toast.setAttribute("role", "status");
    root.classList.add("lp-root");
    root.tabIndex = -1;
    root.replaceChildren(progress, stage, foot, toast);

    var toastTimer;
    function hint(text) {
      toast.textContent = text;
      toast.classList.add("lp-toast-on");
      clearTimeout(toastTimer);
      toastTimer = setTimeout(function () { toast.classList.remove("lp-toast-on"); }, 2200);
    }

    function buildScreens() {
      var screens = [];
      var modules = 0;
      var questions = 0;
      var embedded = opts.mode === "embedded";
      var view = opts.view === "paper" ? "paper" : "chapter";
      (deck.views[view] || []).forEach(function (entry) {
        var cards = entry.cards.map(function (id) { return deck.cards[id]; }).filter(Boolean);
        var arranged = cards.filter(isPlayable);
        var visible = embedded ? cards.filter(function (card) { return card.tier !== "不讲"; }) : arranged;
        if (!visible.length) return;
        if (arranged.length) modules += 1;
        screens.push({ id: "b:" + entry.id, entry: entry, arranged: arranged,
          title: entry.title, module: modules, question: questions });
        visible.forEach(function (card) {
          var active = isPlayable(card);
          if (active) questions += 1;
          screens.push({ id: "c:" + card.id, entry: entry, card: card, unarranged: !active,
            title: "第 " + card.label + " 题", module: modules, question: questions });
        });
      });
      state.modules = modules;
      state.questions = questions;
      return screens;
    }

    function drawProgress() {
      var screen = state.screens[state.index];
      moduleMeter.update(screen ? screen.module : 0, state.modules, screen && screen.entry.title);
      questionMeter.update(screen ? screen.question : 0, state.questions,
                           screen && screen.card && !screen.unarranged ? screen.title : "");
      stepMeter.node.hidden = !screen || !screen.card || !state.stages.length;
      if (!stepMeter.node.hidden) stepMeter.update(state.step, state.stages.length);
    }

    function render() {
      var screen = state.screens[state.index];
      state.stages = [];
      state.step = 0;
      if (!screen) {
        stage.replaceChildren(DOM.el("p", "lp-empty", "暂无安排的讲评题目"));
      } else if (screen.card) {
        var built = DOM.buildCardScreen(screen.card, screen.unarranged);
        state.stages = DOM.cardStages(screen.card, opts.studentName);
        built.reveal.append.apply(built.reveal, state.stages);
        stage.replaceChildren(built.el);
        resolveAssets(stage, screen.card, deck.assets);
        renderMath(stage.querySelector(".lp-stem"));
      } else {
        stage.replaceChildren(DOM.buildBlockScreen(screen.entry, screen.arranged, show));
      }
      drawProgress();
      if (screen && opts.onShow) opts.onShow(screen.id);
    }

    function show(id) {
      var index = state.screens.findIndex(function (screen) { return screen.id === id; });
      if (index >= 0 && index !== state.index) {
        state.index = index;
        render();
      }
    }

    function nextScreen() {
      if (state.index >= state.screens.length - 1) { hint("已经是最后一屏"); return; }
      state.index += 1;
      render();
    }

    function prevScreen() {
      if (state.index <= 0) { hint("已经是第一屏"); return; }
      state.index -= 1;
      render();
    }

    function reveal(section) {
      section.hidden = false;
      if (!section.dataset.rendered) {
        renderMath(section);
        section.dataset.rendered = "true";
      }
      state.step += 1;
    }

    function next() {
      if (!state.stages.length) { nextScreen(); return; }
      if (state.step >= state.stages.length) {
        hint("本题已全部展开，按 PageDown 进入下一题");
        return;
      }
      var section = state.stages[state.step];
      reveal(section);
      drawProgress();
      requestAnimationFrame(function () {
        var pane = section.parentElement;
        if (!pane || !section.isConnected || section.hidden) return;
        pane.scrollTo({ top: pane.scrollTop + section.getBoundingClientRect().top
                        - pane.getBoundingClientRect().top - 16, behavior: "auto" });
      });
    }

    function prev() {
      if (state.step <= 0) return;
      state.step -= 1;
      var section = state.stages[state.step];
      section.querySelectorAll("details[open]").forEach(function (details) { details.open = false; });
      section.hidden = true;
      drawProgress();
    }

    var overlay = null;
    var previousFocus = null;
    function closeOverlay() {
      if (!overlay) return;
      overlay.remove();
      overlay = null;
      if (previousFocus && previousFocus.isConnected) previousFocus.focus();
      previousFocus = null;
    }

    function openOverlay(box) {
      closeOverlay();
      previousFocus = document.activeElement;
      overlay = DOM.el("div", "lp-overlay");
      box.setAttribute("role", "dialog");
      box.setAttribute("aria-modal", "true");
      overlay.appendChild(box);
      overlay.addEventListener("click", function (event) {
        if (event.target === overlay) closeOverlay();
      });
      root.appendChild(overlay);
      var first = box.querySelector("[aria-current]") || box.querySelector("button");
      if (first) first.focus();
    }

    function outline() {
      var box = DOM.el("div", "lp-outline");
      box.setAttribute("aria-label", "本课目录");
      var heading = DOM.el("div", "lp-outline-head");
      heading.append(DOM.el("h2", "", "本课目录"), button("关闭", closeOverlay));
      box.appendChild(heading);
      state.screens.forEach(function (screen, index) {
        var row = button(screen.title, function () {
          show(screen.id);
          closeOverlay();
        }, "lp-outline-row " + (screen.card ? "lp-outline-question" : "lp-outline-module"));
        if (index === state.index) row.setAttribute("aria-current", "true");
        box.appendChild(row);
      });
      openOverlay(box);
    }

    function zoom(image) {
      var box = DOM.el("div", "lp-zoom");
      box.setAttribute("aria-label", "放大查看图片");
      var large = DOM.el("img", "lp-zoom-img");
      large.src = image.src;
      large.alt = image.alt;
      var actions = DOM.el("div", "lp-zoom-bar");
      actions.appendChild(button("关闭", closeOverlay));
      box.append(large, actions);
      openOverlay(box);
    }

    function fullscreen() {
      var request = document.fullscreenElement
        ? document.exitFullscreen()
        : root.requestFullscreen && root.requestFullscreen();
      if (request && request.catch) {
        request.catch(function () { hint("无法进入全屏，窗口模式继续使用"); });
      }
    }

    stage.addEventListener("click", function (event) {
      var thumb = event.target.closest(".lp-thumb-button");
      var image = thumb ? thumb.querySelector("img")
        : event.target.closest(".lp-stem img, .lp-answer img");
      if (image && image.complete && image.naturalWidth) zoom(image);
    });

    function onKey(event) {
      if (opts.mode === "embedded" && !root.contains(document.activeElement)) return;
      var stack = window.__lpStack || [];
      if (stack[stack.length - 1] !== controller) return;
      if (overlay) {
        if (event.key === "Escape") { closeOverlay(); event.preventDefault(); }
        return;
      }
      var target = event.target;
      if (target.closest && target.closest("input, textarea, select, [contenteditable=true]")) return;
      if ((event.key === " " || event.key === "Enter") &&
          target.closest && target.closest("button, summary, a")) return;
      switch (event.key) {
        case "ArrowRight": case " ": case "Enter": next(); event.preventDefault(); break;
        case "ArrowLeft": case "Backspace": prev(); event.preventDefault(); break;
        case "PageDown": nextScreen(); event.preventDefault(); break;
        case "PageUp": prevScreen(); event.preventDefault(); break;
        case "n": case "N": nextScreen(); break;
        case "p": case "P": prevScreen(); break;
        case "r": case "R": render(); break;
        case "Home": state.index = 0; render(); break;
        case "o": case "O": outline(); break;
        case "f": case "F": fullscreen(); break;
      }
    }
    document.addEventListener("keydown", onKey);

    var observer = new ResizeObserver(function () {
      root.classList.toggle("lp-compact", root.clientWidth > 0 && root.clientWidth < 1000);
    });
    observer.observe(root);

    var controller = {
      show: show,
      refresh: function () {
        var previous = state.screens[state.index];
        var id = previous ? previous.id : opts.initialId;
        var step = state.step;
        var screens = buildScreens();
        if (screens.length !== state.screens.length) closeOverlay();
        state.screens = screens;
        var index = state.screens.findIndex(function (screen) { return screen.id === id; });
        state.index = Math.max(index, 0);
        render();
        if (index >= 0) {
          state.stages.slice(0, step).forEach(reveal);
          drawProgress();
        }
      },
      destroy: function () {
        document.removeEventListener("keydown", onKey);
        clearTimeout(toastTimer);
        observer.disconnect();
        closeOverlay();
        var stack = window.__lpStack;
        var index = stack.indexOf(controller);
        if (index >= 0) stack.splice(index, 1);
        root.replaceChildren();
      },
    };
    (window.__lpStack = window.__lpStack || []).push(controller);
    controller.refresh();
    return controller;
  }

  window.LessonPlayer = { mount: mount };
})();
