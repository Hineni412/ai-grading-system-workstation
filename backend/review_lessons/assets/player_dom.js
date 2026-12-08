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

  function topics(body, entries) {
    if (!entries.length) return;
    var group = section(body, "跨题通病");
    entries.forEach(function (topic) {
      var row = el("p", "lp-topic");
      row.append(el("b", "", topic.title), el("span", "", "第 " + topic.questions.join("、") + " 题"));
      group.append(row);
    });
  }

  function overview(deck, data, opening) {
    var screen = el("article", "lp-overview");
    screen.append(el("p", "lp-kicker", deck.class_name + " · " + deck.title),
      el("h1", "lp-screen-title", opening ? "考情与议程" : "收尾复盘"));
    var content = el("div", "lp-overview-grid");
    if (opening) {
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
    }
    topics(content, data.themes);
    if (data.agenda.length && (opening || !data.themes.length)) {
      var agenda = section(content, opening ? "本课议程" : "本课回顾");
      data.agenda.forEach(function (entry) {
        var row = el("p", "lp-topic");
        row.append(el("b", "", entry.title), el("span", "", "第 " + entry.questions.join("、") + " 题"));
        agenda.append(row);
      });
    }
    screen.append(content);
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

  function beats(card) {
    if (card.tier === "精讲") return ["看病灶", "看真卷 · 找茬对比", "落通法 · 明规范"];
    var hasDiagnosis = card.items.some(function (item) {
      return item.distribution.length || item.diagnosis.length || item.avoid || item.blank || item.review;
    });
    var hasAnswer = card.figures_a.length || card.items.some(function (item) {
      return item.answer_html || item.solution.length;
    });
    if (!hasDiagnosis) return ["参考答案"];
    return hasAnswer ? ["作答分布与避坑", "参考答案"] : ["作答分布与避坑"];
  }

  function itemLabel(card, item, body) {
    if (card.items.length > 1) body.append(el("h4", "lp-item-label", "第 " + item.label + " 问"));
  }

  function track(value, total, cls) {
    var bar = el("div", "lp-track " + (cls || ""));
    var fill = el("span");
    fill.style.width = Math.max(0, Math.min(100, total ? value / total * 100 : 0)) + "%";
    bar.append(fill);
    return bar;
  }

  function distribution(body, item, reveal) {
    var chart = el("div", "lp-distribution");
    chart.append(el("p", "lp-chart-caption", item.has_distribution ? "作答分布" : "常见错答"));
    var max = Math.max.apply(null, item.distribution.map(function (g) { return g.count; }));
    item.distribution.forEach(function (group) {
      var row = el("div", "lp-bar-row");
      var correct = reveal && group.correct;
      html(row, correct ? group.revealed_html : group.answer_html, "lp-bar-answer");
      row.append(track(group.count, item.distribution_total || max, correct ? "lp-track-correct" : ""),
        el("span", "lp-bar-count", group.count + " 人" + (correct ? " · 正解" : "")));
      if (group.tag) row.append(el("span", "lp-bar-tag", group.tag));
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
    if (item.first_total) {
      var first = item.diagnosis.find(function (step) { return step.first > 0; });
      var spread = item.diagnosis.filter(function (step) { return step.first > 0; }).length;
      if (first) chart.append(el("p", "lp-muted", spread === 1
        ? "首次失分集中在" + first.label + "，可先核对这一步的局部失误。"
        : "首次失分分散在多步，可从整体解题方法排查。"));
    }
    body.append(chart);
  }

  function diagnosis(card, body, brief) {
    var available = false;
    card.items.forEach(function (item) {
      if (!(item.distribution.length || item.diagnosis.length || item.blank || item.review || (brief && item.avoid))) return;
      available = true;
      var group = el("section", "lp-item");
      itemLabel(card, item, group);
      if (card.kind === "solution" && item.diagnosis.length && (!brief || !item.distribution.length)) staircase(group, item);
      else if (item.distribution.length) distribution(group, item);
      var state = [item.blank && "空白 " + item.blank + " 人", item.review && "待核对 " + item.review + " 人"].filter(Boolean);
      if (state.length) group.append(el("p", "lp-muted", state.join(" · ")));
      if (brief && item.avoid) group.append(el("p", "lp-avoid", "避坑 · " + item.avoid));
      body.append(group);
    });
    if (!available) body.append(el("p", "lp-muted", "本题暂无可展示的作答分布或步骤诊断。"));
  }
  function answer(card, body, deep) {
    var shown = false;
    if (deep && card.solution_html) {
      html(body, card.solution_html, "lp-solution");
      shown = true;
    } else {
      card.items.forEach(function (item) {
        var fragments = (deep || !item.answer_html) && item.solution.length;
        if (!fragments && !item.answer_html) return;
        shown = true;
        var group = el("section", "lp-item lp-solution");
        itemLabel(card, item, group);
        if (fragments) {
          item.solution.forEach(function (step) {
            var row = el("div", "lp-solution-step");
            row.append(el("h4", "", step.label));
            step.html.forEach(function (fragment) { html(row, fragment, "lp-solution-text"); });
            group.append(row);
          });
        } else html(group, item.answer_html, "lp-answer");
        if (card.kind !== "solution" && item.distribution.some(function (row) { return row.correct; })) {
          distribution(group, item, true);
        }
        body.append(group);
      });
    }
    card.figures_a.forEach(function (key) { body.append(image(key, "参考解答图")); });
    if (!shown && !card.figures_a.length) body.append(el("p", "lp-muted", "本题暂无可用参考答案。"));
    if (card.method) body.append(el("p", "lp-avoid", "方法点评 · " + card.method));
    if (card.shenzhen_match) body.append(el("p", "lp-reference", "深圳中考同型"));
  }

  function samplePane(sample, marked) {
    var figure = el("figure", "lp-sample");
    figure.append(el("figcaption", "", sample.label));
    if (sample.image) {
      var frame = el("div", "lp-sample-image");
      frame.append(image(sample.image, sample.label + "题区"));
      if (marked) {
        sample.marks.forEach(function (mark) {
          mark.boxes.forEach(function (box) {
            var border = el("span", "lp-mark", String(mark.step));
            border.setAttribute("aria-hidden", "true");
            ["left", "top", "width", "height"].forEach(function (property, index) {
              border.style[property] = box[index] * 100 + "%";
            });
            frame.append(border);
          });
        });
      }
      figure.append(frame);
    } else html(figure, sample.answer_html, "lp-transcript");
    if (marked) {
      var notes = sample.marks.filter(function (mark) { return mark.brief; });
      if (notes.length) {
        var list = el("ul", "lp-mark-notes");
        notes.forEach(function (mark) { list.append(el("li", "", "第 " + mark.step + " 步 · " + mark.brief)); });
        figure.append(list);
      }
    }
    return figure;
  }

  function comparison(card, body, split, enhance) {
    var any = false;
    card.items.forEach(function (item) {
      var samples = item.samples;
      if (!samples || !(samples.wrong.length || samples.comparison.length || item.wrong_answers.length)) return;
      any = true;
      var group = el("section", "lp-item");
      itemLabel(card, item, group);
      var controls = el("div", "lp-sample-controls");
      var materials = el("div", "lp-sample-materials");
      var current = 0;
      var compared = false;
      var marked = false;

      function refresh() {
        materials.replaceChildren();
        var wrong = samples.wrong[current];
        var example = samples.comparison[0];
        if (wrong) materials.append(samplePane(wrong, marked));
        else if (item.wrong_answers.length) {
          html(materials, item.wrong_answers[0].answer_html, "lp-transcript");
        }
        if (example && compared) materials.append(samplePane(example, marked));
        materials.classList.toggle("lp-sample-pair", !!wrong && !!example && compared);
        choose.forEach(function (control, index) { control.setAttribute("aria-pressed", String(index === current)); });
        if (compare) compare.setAttribute("aria-pressed", String(compared));
        if (mark) mark.setAttribute("aria-pressed", String(marked));
        enhance(materials);
      }

      var choose = samples.wrong.length < 2 ? [] : samples.wrong.map(function (_sample, index) {
        return button("样本 " + (index + 1), function () { current = index; refresh(); });
      });
      var compare = samples.comparison.length ? button("对照卷", function () { compared = !compared; refresh(); }) : null;
      var withMarks = samples.wrong.concat(samples.comparison).some(function (sample) { return sample.marks.length; });
      var mark = withMarks ? button("步骤红框与批注", function () { marked = !marked; refresh(); }) : null;
      var hasImage = samples.wrong.concat(samples.comparison).some(function (sample) { return sample.image; });
      controls.append.apply(controls, choose);
      if (compare) controls.append(compare);
      if (mark) controls.append(mark);
      if (hasImage) controls.append(button("加宽答卷", function (event) {
        var wide = split.classList.toggle("lp-split-wide");
        event.currentTarget.setAttribute("aria-pressed", String(wide));
      }));
      group.append(controls, materials);
      refresh();
      body.append(group);
    });
    if (!any) body.append(el("p", "lp-muted", "本题暂无可用原卷或错答文字。"));
  }

  function cardScreen(card, title, beat, enhance) {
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
    var caption = beats(card)[beat];
    pane.append(el("h2", "lp-beat-title", caption));
    if (caption === "看真卷 · 找茬对比") comparison(card, pane, split, enhance);
    else if (caption === "参考答案" || caption === "落通法 · 明规范") answer(card, pane, card.tier === "精讲");
    else diagnosis(card, pane, card.tier === "略讲");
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
    el: el, button: button, beats: beats, overview: overview, blockScreen: blockScreen,
    cardScreen: cardScreen, variationPanel: variationPanel
  };
})();
