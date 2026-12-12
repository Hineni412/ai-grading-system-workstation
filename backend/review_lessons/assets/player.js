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

  function enhance(root, assets) {
    root.querySelectorAll("img[data-lesson-asset]").forEach(function (image) {
      var uri = assets[image.dataset.lessonAsset];
      if (uri && image.getAttribute("src") !== uri) image.src = uri;
    });
    renderMath(root);
  }

  function drawing(frame, dock) {
    var surface = DOM.el("canvas", "lp-ink");
    surface.setAttribute("aria-hidden", "true");
    frame.append(surface);
    var context = surface.getContext("2d");
    var panel = DOM.el("div", "lp-pen-panel");
    panel.hidden = true;
    var strokes = [];
    var current = null;
    var mode = null;
    var pen = DOM.button("画笔", function () {
      panel.hidden = !panel.hidden;
      pen.setAttribute("aria-expanded", String(!panel.hidden));
      if (panel.hidden) select(null);
    });
    pen.setAttribute("aria-expanded", "false");
    var brushes = [
      { id: "red", label: "红笔", color: "#c92432", width: 3 },
      { id: "blue", label: "蓝笔", color: "#154fb3", width: 3 },
      { id: "highlight", label: "荧光笔", color: "#edb000", width: 20, alpha: .28 },
      { id: "erase", label: "橡皮", color: "#000", width: 28, erase: true }
    ];
    var tools = brushes.map(function (brush) {
      var control = DOM.button(brush.label, function () { select(mode === brush ? null : brush); });
      control.setAttribute("aria-pressed", "false");
      panel.append(control);
      return control;
    });
    panel.append(DOM.button("清屏", clear));
    dock.append(pen, panel);

    function select(brush) {
      current = null;
      mode = brush;
      surface.classList.toggle("lp-ink-active", !!mode);
      tools.forEach(function (tool, index) {
        tool.setAttribute("aria-pressed", String(brushes[index] === mode));
      });
    }

    function clear() {
      current = null;
      strokes.length = 0;
      paint();
    }

    function paint() {
      if (!context) return;
      var width = surface.width;
      var height = surface.height;
      context.clearRect(0, 0, width, height);
      var ratio = Math.min(window.devicePixelRatio || 1, 2);
      strokes.forEach(function (stroke) {
        var brush = stroke.brush;
        context.globalCompositeOperation = brush.erase ? "destination-out" : "source-over";
        context.globalAlpha = brush.alpha || 1;
        context.lineCap = context.lineJoin = "round";
        context.strokeStyle = brush.color;
        context.lineWidth = brush.width * ratio;
        context.beginPath();
        var start = stroke.points[0];
        context.moveTo(start[0] * width, start[1] * height);
        if (stroke.points.length === 1) context.lineTo(start[0] * width + .1, start[1] * height);
        stroke.points.slice(1).forEach(function (point) { context.lineTo(point[0] * width, point[1] * height); });
        context.stroke();
      });
      context.globalAlpha = 1;
      context.globalCompositeOperation = "source-over";
    }

    function point(event) {
      var rect = surface.getBoundingClientRect();
      return [(event.clientX - rect.left) / rect.width, (event.clientY - rect.top) / rect.height];
    }

    surface.addEventListener("pointerdown", function (event) {
      if (!mode || current || event.button !== 0) return;
      event.preventDefault();
      current = { pointer: event.pointerId, brush: mode, points: [point(event)] };
      strokes.push(current);
      surface.setPointerCapture(event.pointerId);
      paint();
    });
    surface.addEventListener("pointermove", function (event) {
      if (!current || current.pointer !== event.pointerId) return;
      event.preventDefault();
      current.points.push(point(event));
      paint();
    });
    ["pointerup", "pointercancel", "lostpointercapture"].forEach(function (type) {
      surface.addEventListener(type, function (event) {
        if (current && current.pointer === event.pointerId) current = null;
      });
    });
    surface.addEventListener("wheel", function (event) {
      if (mode) event.preventDefault();
    }, { passive: false });
    var observer = new ResizeObserver(function () {
      var ratio = Math.min(window.devicePixelRatio || 1, 2);
      var width = Math.max(1, Math.round(frame.clientWidth * ratio));
      var height = Math.max(1, Math.round(frame.clientHeight * ratio));
      if (surface.width === width && surface.height === height) return;
      surface.width = width;
      surface.height = height;
      paint();
    });
    observer.observe(frame);
    return { clear: clear, destroy: function () { observer.disconnect(); } };
  }

  function itemScreenId(cardId, itemIndex) {
    return "c:" + cardId + (itemIndex ? ":part:" + itemIndex : "");
  }

  function screensFor(deck, embedded) {
    var screens = [];
    if (!embedded && deck.opening) screens.push({ id: "opening", title: "考情与亮点表扬", opening: deck.opening });
    if (!embedded && deck.theme_diagnosis) {
      screens.push({ id: "theme-diagnosis", title: "本场通病诊断", theme: deck.theme_diagnosis });
    }
    deck.blocks.forEach(function (block) {
      if (!embedded && block.kind !== "supplement") screens.push({ id: "b:" + block.id, title: block.title, block: block });
      block.cards.forEach(function (cid) {
        var card = deck.cards[cid];
        card.items.forEach(function (item, itemIndex) {
          var title = "第 " + card.label + " 题";
          if (card.items.length > 1) title += " · " + DOM.shortPartLabel(item.label) + "问";
          screens.push({ id: itemScreenId(cid, itemIndex), title: title, topic: block.title,
            card: card, itemIndex: itemIndex, beats: DOM.beats(card, item) });
        });
      });
    });
    if (!embedded && deck.recap) screens.push({ id: "recap", title: "收尾复盘", recap: deck.recap });
    return screens;
  }

  function mount(root, deck, opts) {
    opts = opts || {};
    var embedded = opts.mode === "embedded";
    var screens = screensFor(deck, embedded);
    var initial = screens.findIndex(function (screen) { return screen.id === opts.initialId; });
    var index = Math.max(initial, 0);
    var beat = 0;
    var stage = DOM.el("main", "lp-stage-area");
    var frame = DOM.el("div", "lp-frame");
    frame.append(stage);
    var progress = DOM.el("span", "lp-progress");
    progress.setAttribute("aria-live", "polite");
    var foot = DOM.el("footer", "lp-foot");
    var dock = DOM.el("div", "lp-dock");
    var backward = DOM.button("‹ 上一步", function () { move(-1); root.focus({ preventScroll: true }); });
    var forward = DOM.button("下一步 ›", function () { move(1); root.focus({ preventScroll: true }); });
    var contents = DOM.button("目录", showDirectory);
    var variant = DOM.button("当堂变式题", showVariant);
    contents.setAttribute("aria-expanded", "false");
    variant.setAttribute("aria-expanded", "false");
    if (embedded) contents.hidden = true;
    foot.append(backward, forward, progress, dock);
    if (!embedded) dock.append(contents);
    dock.append(variant);
    var ink = embedded ? null : drawing(frame, dock);
    if (!embedded) dock.append(DOM.button("全屏", fullscreen));
    root.classList.add("lp-root");
    root.classList.toggle("lp-embedded", embedded);
    root.tabIndex = -1;
    root.replaceChildren(frame, foot);

    var directory = null;
    var variation = null;

    function enhanceStage(node) { enhance(node, deck.assets); }

    function render() {
      dismissDirectory();
      dismissVariant();
      var screen = screens[index];
      var card = screen && screen.card;
      var beats = screen && screen.beats || [];
      if (!screen) stage.replaceChildren(DOM.el("p", "lp-empty", "暂无安排的讲评题目"));
      else if (card) {
        stage.replaceChildren(DOM.cardScreen(card, screen.topic, screen.itemIndex, beats[beat], enhanceStage, function (itemIndex) {
          show(itemScreenId(card.id, itemIndex));
          root.focus({ preventScroll: true });
        }));
        enhanceStage(stage);
      } else if (screen.block) stage.replaceChildren(DOM.blockScreen(screen.block, deck.cards, show));
      else if (screen.opening) stage.replaceChildren(DOM.openingScreen(deck, screen.opening));
      else if (screen.theme) stage.replaceChildren(DOM.themeScreen(deck, screen.theme));
      else stage.replaceChildren(DOM.recapScreen(deck, screen.recap));
      progress.textContent = screen ? [screen.title, beats.length ? (beat + 1) + "/" + beats.length + " 拍" : "",
        embedded ? "" : (index + 1) + "/" + screens.length + " 屏"].filter(Boolean).join(" · ") : "";
      backward.disabled = index === 0 && beat === 0;
      forward.disabled = !screen || (index === screens.length - 1 && beat >= Math.max(0, beats.length - 1));
      variant.hidden = !card || !card.variants.length || beat !== beats.length - 1;
      if (screen && opts.onShow) opts.onShow(screen.id);
    }

    function setScreen(position, lastBeat) {
      if (position < 0 || position >= screens.length) return;
      if (position !== index && ink) ink.clear();
      index = position;
      var beats = screens[index].beats;
      beat = lastBeat && beats ? beats.length - 1 : 0;
      render();
    }

    function show(id) {
      var position = screens.findIndex(function (screen) { return screen.id === id; });
      setScreen(position, false);
    }

    function move(direction) {
      var screen = screens[index];
      var beats = screen && screen.beats ? screen.beats.length : 0;
      if (beat + direction >= 0 && beat + direction < beats) {
        beat += direction;
        render();
      } else setScreen(index + direction, direction < 0);
    }
    function dismissDirectory() {
      if (!directory) return;
      directory.remove();
      directory = null;
      contents.setAttribute("aria-expanded", "false");
    }

    function showDirectory() {
      if (directory) { dismissDirectory(); return; }
      dismissVariant();
      directory = DOM.el("nav", "lp-directory");
      directory.setAttribute("aria-label", "讲评目录");
      var heading = DOM.el("div", "lp-panel-head");
      heading.append(DOM.el("h2", "", "讲评目录"), DOM.button("关闭", function () {
        dismissDirectory();
        contents.focus();
      }));
      var list = DOM.el("div", "lp-directory-list");
      var active;
      screens.forEach(function (screen, position) {
        var row = DOM.button(screen.title, function () {
          setScreen(position, false);
          root.focus({ preventScroll: true });
        });
        if (position === index) {
          row.setAttribute("aria-current", "step");
          active = row;
        }
        list.append(row);
      });
      directory.append(heading, list);
      root.append(directory);
      contents.setAttribute("aria-expanded", "true");
      if (active) active.focus();
    }

    function dismissVariant() {
      if (!variation) return;
      variation.remove();
      variation = null;
      variant.setAttribute("aria-expanded", "false");
    }

    function showVariant() {
      if (variation) { dismissVariant(); return; }
      dismissDirectory();
      var card = screens[index] && screens[index].card;
      if (!card || !card.variants.length) return;
      variation = DOM.variationPanel(card.variants, function () {
        dismissVariant();
        variant.focus();
      }, enhanceStage);
      frame.append(variation);
      variant.setAttribute("aria-expanded", "true");
      variation.querySelector("button").focus();
    }

    function fullscreen() {
      if (document.fullscreenElement === root) void document.exitFullscreen().catch(function () {});
      else if (root.requestFullscreen) void root.requestFullscreen().catch(function () {});
    }

    function onKey(event) {
      var stack = window.__lpStack || [];
      if (event.defaultPrevented || event.altKey || event.ctrlKey || event.metaKey) return;
      var classroom = stack.findLast(function (player) { return player.classroom; });
      if (classroom ? classroom !== controller : !root.contains(document.activeElement)) return;
      if (event.key === "Escape" && (directory || variation)) {
        var control = directory ? contents : variant;
        dismissDirectory();
        dismissVariant();
        control.focus();
        event.preventDefault();
        event.stopPropagation();
        return;
      }
      var target = event.target;
      if (target.closest && target.closest("input, textarea, select, [contenteditable=true]")) return;
      if (event.key === " " && target.closest && target.closest("button, summary, a")) return;
      switch (event.key) {
        case "ArrowRight": case " ": case "PageDown": move(1); break;
        case "ArrowLeft": case "PageUp": move(-1); break;
        case "Home": setScreen(0, false); break;
        default: return;
      }
      event.preventDefault();
    }
    document.addEventListener("keydown", onKey);

    var controller = {
      classroom: !embedded,
      show: show,
      destroy: function () {
        document.removeEventListener("keydown", onKey);
        if (ink) ink.destroy();
        var stack = window.__lpStack;
        var position = stack.indexOf(controller);
        if (position >= 0) stack.splice(position, 1);
        root.replaceChildren();
      }
    };
    (window.__lpStack = window.__lpStack || []).push(controller);
    render();
    return controller;
  }

  window.LessonPlayer = { mount: mount };
})();
