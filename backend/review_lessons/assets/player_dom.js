/* Classroom screens shared by in-app preview and offline HTML. */
(function () {
  "use strict";

  function el(tag, cls, text) {
    var node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text != null) node.textContent = text;
    return node;
  }

  function pct(rate) {
    return rate == null ? "" : Math.round(rate * 100) + "%";
  }

  function button(label, action) {
    var control = el("button", "lp-button", label);
    control.type = "button";
    control.addEventListener("click", function (event) {
      action(event);
      if (event.detail && document.activeElement === control) {
        var player = control.closest(".lp-root");
        if (player) player.focus({ preventScroll: true });
      }
    });
    return control;
  }

  function html(parent, markup, cls) {
    if (!markup) return;
    var block = el("div", cls);
    block.innerHTML = markup;
    parent.append(block);
  }

  function image(key, alt) {
    var node = el("img");
    node.dataset.lessonAsset = key;
    node.alt = alt;
    return node;
  }

  function section(body, title) {
    var group = el("section", "lp-group");
    group.append(el("h3", "lp-group-title", title));
    body.append(group);
    return group;
  }

  function overviewPage(deck, title) {
    var screen = el("article", "lp-overview");
    screen.append(el("p", "lp-kicker", deck.class_name + " · " + deck.title), el("h1", "lp-screen-title", title));
    return screen;
  }

  function openingScreen(deck, data) {
    var screen = overviewPage(deck, "考情与亮点表扬");
    var content = el("div", "lp-overview-grid");
    var stats = data.stats;
    var values = [["参考人数", stats.present == null ? null : stats.present + " 人"],
      ["平均分", stats.avg == null ? null : stats.avg + (stats.full_score ? " / " + stats.full_score : " 分")],
      ["中位数", stats.median == null ? null : stats.median + " 分"],
      ["及格率", pct(stats.pass_rate)]].filter(function (row) { return row[1] != null && row[1] !== ""; });
    if (values.length) {
      var grid = el("dl", "lp-stats");
      values.forEach(function (row) {
        var stat = el("div", "lp-stat");
        stat.append(el("dt", "", row[0]), el("dd", "", row[1]));
        grid.append(stat);
      });
      screen.append(grid);
    }
    if (data.praise.length) {
      var praise = section(content, "进步与亮点");
      data.praise.forEach(function (entry) {
        var label = entry.label + (entry.question ? " · 第 " + entry.question + " 题" : "");
        var row = el("p", "lp-topic");
        row.append(el("b", "", label), el("span", "", entry.names.length ? entry.names.join("、") : entry.count + " 人"));
        praise.append(row);
      });
    }
    if (data.agenda.length) {
      var agenda = section(content, "本课议程");
      data.agenda.forEach(function (entry) {
        var row = el("p", "lp-topic");
        row.append(el("b", "", entry.title), el("span", "", "第 " + entry.questions.join("、") + " 题"));
        agenda.append(row);
      });
    }
    screen.append(content);
    return screen;
  }

  function themeScreen(deck, data) {
    var screen = overviewPage(deck, "本场通病诊断");
    if (!data.themes.length) {
      screen.append(el("p", "lp-muted", "本场暂未整理出跨题反复通病。"));
      return screen;
    }
    var list = el("div", "lp-topic-list");
    data.themes.forEach(function (topic) {
      var entry = el("section", "lp-group lp-theme");
      entry.append(el("h2", "lp-group-title", topic.title),
        el("p", "lp-theme-count", "第 " + topic.questions.join("、") + " 题 · 涉及 " + topic.count + " 人"));
      if (topic.names.length) entry.append(el("p", "lp-theme-names", topic.names.join("、")));
      list.append(entry);
    });
    screen.append(list);
    return screen;
  }

  function recapScreen(deck, data) {
    var screen = overviewPage(deck, "收尾复盘");
    var group = section(screen, "订正清单");
    var list = el("ul", "lp-corrections");
    data.corrections.forEach(function (entry) {
      var parts = entry.parts.map(shortPartLabel);
      list.append(el("li", "", "订正第 " + entry.question + " 题" + (parts.length ? " · " + parts.join("、") + "问" : "")));
    });
    group.append(list);
    return screen;
  }

  function blockScreen(block, cards, show) {
    var screen = el("article", "lp-overview");
    screen.append(el("h1", "lp-screen-title", block.title));
    var list = el("div", "lp-block-list");
    block.cards.forEach(function (cid) {
      var card = cards[cid];
      var title = "第 " + card.label + " 题 · " + card.tier;
      list.append(button(title, function () { show("c:" + cid); }));
    });
    screen.append(list);
    return screen;
  }

  function beats(card, item) {
    if (card.tier === "精讲") return card.kind === "choice"
      ? ["看病灶", "落通法 · 明规范"] : ["看病灶", "看真卷 · 找茬对比", "落通法 · 明规范"];
    var hasDiagnosis = item.distribution.length || item.diagnosis.length || item.causes.length ||
      item.avoid || item.blank || item.review || (card.kind === "choice" && item.correct_answer_html);
    var hasAnswer = item.answer_html || item.shared_answer_html || item.solution.length ||
      card.figures_a.length || card.solution_html;
    if (!hasDiagnosis) return ["参考答案"];
    return hasAnswer ? ["作答分布与避坑", "参考答案"] : ["作答分布与避坑"];
  }

  function shortPartLabel(label) {
    var part = label.match(/[（(]([^）)]+)[）)]$/);
    return part ? "（" + part[1] + "）" : label;
  }

  function track(value, total, cls) {
    var bar = el("div", "lp-track " + (cls || ""));
    var fill = el("span");
    fill.style.width = Math.max(0, Math.min(100, total ? value / total * 100 : 0)) + "%";
    bar.append(fill);
    return bar;
  }

  function distribution(body, item) {
    var chart = el("div", "lp-distribution");
    chart.append(el("p", "lp-chart-caption", item.has_distribution ? "作答分布" : "常见错答"));
    var max = Math.max.apply(null, item.distribution.map(function (g) { return g.count; }));
    item.distribution.forEach(function (group) {
      var correct = group.correct;
      var row = el("div", correct ? "lp-bar-row lp-bar-correct" : "lp-bar-row");
      html(row, group.answer_html, "lp-bar-answer");
      row.append(track(group.count, item.distribution_total || max, correct ? "lp-track-correct" : ""),
        el("span", "lp-bar-count", group.count + " 人"));
      if (group.tag || group.explanation) {
        var note = el("div", "lp-bar-note");
        if (group.tag) note.append(el("strong", "lp-bar-tag", group.tag));
        if (group.explanation) note.append(el("span", "lp-bar-explanation", group.explanation));
        row.append(note);
      }
      chart.append(row);
    });
    body.append(chart);
  }

  function staircase(body, item) {
    var chart = el("div", "lp-staircase");
    var title = "逐步骤达成";
    if (item.first_total) title += " · 可定位首次失分 " + item.first_total + " 人";
    chart.append(el("p", "lp-chart-caption", title));
    item.diagnosis.forEach(function (step, index) {
      var row = el("div", "lp-step-row");
      row.style.setProperty("--lp-step-inset", Math.min(index, 4) * 5 + "px");
      row.append(el("strong", "", step.label), track(step.met, step.total),
        el("span", "", "达成 " + step.met + "/" + step.total));
      if (item.first_total) row.append(el("span", "lp-first-loss", "首次失分 " + step.first + " 人"));
      chart.append(row);
    });
    body.append(chart);
  }

  function diagnosis(card, item, body) {
    var group = el("section", "lp-item");
    if (card.kind === "choice" && item.correct_answer_html) {
      var correct = el("div", "lp-correct-answer");
      correct.append(el("strong", "", "正确答案"));
      html(correct, item.correct_answer_html, "lp-correct-value");
      if (item.correct != null) correct.append(el("span", "", "· 答对 " + item.correct + " 人"));
      group.append(correct);
    }
    if (card.kind === "solution" && item.diagnosis.length) staircase(group, item);
    else if (item.distribution.length) distribution(group, item);
    if (item.causes.length) {
      var causes = el("div", "lp-causes");
      causes.append(el("h3", "lp-group-title", "已整理错因"));
      item.causes.forEach(function (cause) {
        var row = el("div", "lp-cause");
        row.append(el("strong", "", cause.title), el("span", "lp-cause-count", "涉及 " + cause.count + " 人"));
        if (cause.example) row.append(el("p", "lp-cause-example", cause.example));
        causes.append(row);
      });
      group.append(causes);
    }
    var state = [item.blank && "空白 " + item.blank + " 人", item.review && "待核对 " + item.review + " 人"].filter(Boolean);
    if (state.length) group.append(el("p", "lp-muted", state.join(" · ")));
    if (card.tier === "略讲" && item.avoid && !item.causes.length &&
        !item.distribution.some(function (entry) { return entry.tag === item.avoid; })) {
      group.append(el("p", "lp-avoid", "避坑 · " + item.avoid));
    }
    if (!group.childNodes.length) group.append(el("p", "lp-muted", "本问暂无可展示的作答分布或步骤诊断。"));
    body.append(group);
  }

  function answer(card, item, body) {
    var group = el("section", "lp-item lp-solution");
    if (item.answer_html) {
      var reference = el("div", "lp-answer-box");
      reference.append(el("h3", "lp-group-title", "参考答案"));
      html(reference, item.answer_html, "lp-answer");
      group.append(reference);
    } else if (item.shared_answer_html) {
      var shared = el("details", "lp-answer-box");
      shared.append(el("summary", "lp-group-title", "参考答案（整题）"));
      html(shared, item.shared_answer_html, "lp-answer");
      group.append(shared);
    }
    if (item.analysis_html && item.analysis_html.length) {
      var analysis = el("section");
      analysis.append(el("h3", "lp-group-title", "解题思路"));
      item.analysis_html.forEach(function (fragment) { html(analysis, fragment, "lp-solution-text"); });
      group.append(analysis);
    }
    if (item.solution.length) {
      var steps = el("section", "lp-solution-steps");
      steps.append(el("h3", "lp-group-title", "规范解答"));
      item.solution.forEach(function (step) {
        var row = el("div", "lp-solution-step");
        row.append(el("h4", "", step.label));
        step.html.forEach(function (fragment) { html(row, fragment, "lp-solution-text"); });
        steps.append(row);
      });
      group.append(steps);
    }
    if (card.items[card.items.length - 1] === item && (card.solution_html || card.figures_a.length)) {
      var whole = group;
      if (card.items.length > 1) {
        whole = el("details", "lp-whole-solution");
        whole.append(el("summary", "lp-group-title", "整题解答资料"));
        group.append(whole);
      }
      html(whole, card.solution_html, "lp-solution-text");
      card.figures_a.forEach(function (key) { whole.append(image(key, "参考解答图")); });
    }
    if (!group.childNodes.length) group.append(el("p", "lp-muted", "本问暂无可用参考答案。"));
    body.append(group);
    if (card.method) body.append(el("p", "lp-avoid", "方法点评 · " + card.method));
    if (card.shenzhen_match) body.append(el("p", "lp-reference", "深圳中考同型"));
  }

  function samplePane(sample, marked, onZoom) {
    var figure = el("figure", "lp-sample");
    figure.append(el("figcaption", "", sample.label));
    if (sample.image) {
      var crop = el("div", "lp-sample-crop");
      var picture = image(sample.image, sample.label);
      var frame = button("", function () {
        var zoom = frame.getAttribute("aria-pressed") !== "true";
        if (zoom && !picture.naturalWidth) return;
        if (zoom) frame.style.setProperty("--lp-zoom-width", Math.ceil(picture.clientWidth * 1.7) + "px");
        frame.setAttribute("aria-pressed", String(zoom));
        frame.setAttribute("aria-label", (zoom ? "还原" : "放大") + sample.label);
        if (!zoom) { crop.scrollTop = 0; crop.scrollLeft = 0; }
        onZoom(figure, zoom);
      });
      frame.className = "lp-sample-image";
      frame.setAttribute("aria-pressed", "false");
      frame.setAttribute("aria-label", "放大" + sample.label);
      picture.addEventListener("load", function () {
        frame.style.setProperty("--lp-native-width", picture.naturalWidth + "px");
        frame.style.setProperty("--lp-image-ratio", String(picture.naturalWidth / picture.naturalHeight));
      });
      frame.append(picture);
      if (marked) {
        sample.frames.forEach(function (group) {
          var box = group.rect;
          var border = el("span", "lp-mark grading-mark");
          border.classList.toggle("is-below", box[1] < .12 && box[1] + box[3] < .88);
          border.classList.toggle("is-right", box[0] > .55);
          border.dataset.tone = group.tone;
          border.setAttribute("aria-hidden", "true");
          border.append(el("span", "grading-mark__id", group.label));
          ["left", "top", "width", "height"].forEach(function (property, index) {
            border.style[property] = box[index] * 100 + "%";
          });
          frame.append(border);
        });
      }
      crop.append(frame);
      figure.append(crop);
    } else html(figure, sample.answer_html, "lp-transcript");
    if (marked) {
      var notes = sample.marks.filter(function (mark) { return mark.brief; });
      if (notes.length) {
        var list = el("ul", "grading-notes");
        notes.forEach(function (mark) {
          var row = el("li", "grading-note");
          row.dataset.tone = mark.tone;
          row.append(el("strong", "", mark.label + (mark.tone === "warning" ? " 待核" : "")),
                     el("span", "", mark.brief + (mark.boxes.length ? "" : "（未定位笔迹）")));
          list.append(row);
        });
        figure.append(list);
      }
    }
    return figure;
  }

  function comparison(item, body, split, enhance) {
    var samples = item.samples;
    if (!samples || !(samples.wrong.length || samples.comparison.length || item.wrong_answers.length)) {
      body.append(el("p", "lp-muted", "本问暂无可用原卷或错答文字。"));
      return;
    }
    var group = el("section", "lp-item");
    var controls = el("div", "lp-sample-controls");
    var materials = el("div", "lp-sample-materials");
    var current = 0;
    var example = samples.comparison[0];
    var compared = !!example;
    var marked = false;

    function zoom(figure, active) {
      materials.classList.toggle("lp-sample-zoomed", active);
      Array.from(materials.children).forEach(function (child) { child.hidden = active && child !== figure; });
    }

    function refresh() {
      materials.replaceChildren();
      materials.classList.remove("lp-sample-zoomed");
      var wrong = samples.wrong[current];
      if (wrong) materials.append(samplePane(wrong, marked, zoom));
      else if (item.wrong_answers.length) {
        var transcript = el("figure", "lp-sample");
        transcript.append(el("figcaption", "", "典型错答"));
        html(transcript, item.wrong_answers[0].answer_html, "lp-transcript");
        materials.append(transcript);
      }
      if (example && compared) materials.append(samplePane(example, marked, zoom));
      materials.classList.toggle("lp-sample-pair", materials.children.length === 2);
      choose.forEach(function (control, index) { control.setAttribute("aria-pressed", String(index === current)); });
      if (compare) compare.setAttribute("aria-pressed", String(compared));
      if (mark) mark.setAttribute("aria-pressed", String(marked));
      enhance(materials);
    }

    var choose = samples.wrong.length < 2 ? [] : samples.wrong.map(function (_sample, index) {
      return button("样本 " + (index + 1), function () { current = index; refresh(); });
    });
    var compare = example ? button("对照卷", function () { compared = !compared; refresh(); }) : null;
    var allSamples = samples.wrong.concat(samples.comparison);
    var withMarks = allSamples.some(function (sample) { return sample.marks.length; });
    var mark = withMarks ? button("步骤红框与批注", function () { marked = !marked; refresh(); }) : null;
    controls.append.apply(controls, choose);
    if (compare) controls.append(compare);
    if (mark) controls.append(mark);
    if (allSamples.some(function (sample) { return sample.image; })) {
      var wide = button("加宽答卷", function () {
        wide.setAttribute("aria-pressed", String(split.classList.toggle("lp-split-wide")));
      });
      wide.setAttribute("aria-pressed", "false");
      controls.append(wide);
    }
    if (controls.childNodes.length) group.append(controls);
    group.append(materials);
    refresh();
    body.append(group);
  }

  function cardScreen(card, title, itemIndex, caption, enhance, selectItem) {
    var item = card.items[itemIndex];
    var frame = el("article", "lp-question");
    var heading = el("header", "lp-question-head");
    heading.append(el("p", "lp-kicker", title), el("h1", "lp-screen-title", "第 " + card.label + " 题"),
      el("span", "lp-level", [card.tier, pct(card.rate)].filter(Boolean).join(" · ")));
    frame.append(heading);
    var split = el("div", "lp-split");
    var stem = el("section", "lp-stem");
    stem.setAttribute("aria-label", "题干");
    if (card.stem_html) html(stem, card.stem_html, "lp-stem-text");
    else card.stems.forEach(function (fragment) { html(stem, fragment, "lp-stem-text"); });
    card.figures_q.forEach(function (key) { stem.append(image(key, "题图")); });
    if (!stem.childNodes.length) stem.append(el("p", "lp-muted", "本题暂无题面图文。"));
    var pane = el("section", "lp-pane");
    if (item.subquestion || card.items.length > 1) {
      pane.append(el("p", "lp-item-label", "当前小问 " + shortPartLabel(item.label)));
    }
    if (card.items.length > 1) {
      var tabs = el("div", "lp-part-switch");
      tabs.setAttribute("role", "group");
      tabs.setAttribute("aria-label", "小问快捷切换");
      card.items.forEach(function (part, index) {
        var control = button(shortPartLabel(part.label), function () { selectItem(index); });
        control.setAttribute("aria-pressed", String(index === itemIndex));
        tabs.append(control);
      });
      pane.append(tabs);
    }
    pane.append(el("h2", "lp-beat-title", caption));
    if (caption === "看真卷 · 找茬对比") comparison(item, pane, split, enhance);
    else if (caption === "参考答案" || caption === "落通法 · 明规范") answer(card, item, pane);
    else diagnosis(card, item, pane);
    split.append(stem, pane);
    frame.append(split);
    return frame;
  }

  function variationPanel(variants, close, enhance) {
    var panel = el("section", "lp-variation");
    panel.setAttribute("aria-label", "当堂变式题");
    var header = el("div", "lp-panel-head");
    header.append(el("h2", "", "当堂变式题"), button("关闭", close));
    var tabs = el("div", "lp-sample-controls");
    var body = el("div", "lp-variation-body");
    function show(index) {
      var variant = variants[index];
      body.replaceChildren(el("p", "lp-chart-caption", variant.label));
      html(body, variant.stem_html, "lp-stem-text");
      if (variant.answer_html) {
        var answerNode = el("div", "lp-answer");
        answerNode.hidden = true;
        var toggle = button("显示答案", function () {
          answerNode.hidden = !answerNode.hidden;
          toggle.textContent = answerNode.hidden ? "显示答案" : "隐藏答案";
          toggle.setAttribute("aria-expanded", String(!answerNode.hidden));
          if (!answerNode.hidden && !answerNode.childNodes.length) {
            answerNode.innerHTML = variant.answer_html;
            enhance(answerNode);
          }
        });
        toggle.setAttribute("aria-expanded", "false");
        body.append(toggle, answerNode);
      }
      Array.from(tabs.children).forEach(function (tab, position) {
        tab.setAttribute("aria-pressed", String(position === index));
      });
      enhance(body);
    }
    if (variants.length > 1) variants.forEach(function (_variant, index) {
      tabs.append(button("变式 " + (index + 1), function () { show(index); }));
    });
    panel.append(header, tabs, body);
    show(0);
    return panel;
  }

  window.LessonPlayerDOM = {
    el: el, button: button, beats: beats, shortPartLabel: shortPartLabel, blockScreen: blockScreen,
    openingScreen: openingScreen, themeScreen: themeScreen, recapScreen: recapScreen,
    cardScreen: cardScreen, variationPanel: variationPanel
  };
})();
