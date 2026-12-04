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
    return rate == null ? "—" : Math.round(rate * 100) + "%";
  }

  function hasPart(item) {
    return item.parts.some(function (part) { return part.included; });
  }

  function buildBlockScreen(entry, cards, show) {
    var screen = el("div", "lp-screen lp-block-screen");
    if (entry.volume) screen.appendChild(el("div", "lp-kicker", entry.volume));
    screen.appendChild(el("h1", "lp-block-title", entry.title));
    if (entry.rate != null) {
      screen.appendChild(el("p", "lp-block-rate", "模块得分率 " + pct(entry.rate)));
    }
    if (!cards.length) {
      screen.appendChild(el("p", "lp-note", "本模块暂无安排的题目"));
      return screen;
    }
    var list = el("div", "lp-block-list");
    list.appendChild(el("h2", "lp-stage-title", "本模块共 " + cards.length + " 题"));
    cards.forEach(function (card) {
      var row = el("button", "lp-block-card");
      row.type = "button";
      row.appendChild(el("span", "lp-block-q", "第 " + card.label + " 题"));
      row.appendChild(el("span", "lp-tier lp-tier-" + card.tier, card.tier));
      row.appendChild(el("span", "lp-block-score", "得分率 " + pct(card.rate)));
      row.addEventListener("click", function () { show("c:" + card.id); });
      list.appendChild(row);
    });
    screen.appendChild(list);
    return screen;
  }

  function stemBody(card) {
    var body = el("div", "lp-stem-body");
    if (card.stem_html) {
      var rich = el("div", "lp-stem-item lp-rich-stem");
      rich.innerHTML = card.stem_html;
      body.appendChild(rich);
      return body;
    }
    card.stems.forEach(function (html, index) {
      var stem = el("div", "lp-stem-item");
      if (card.stems.length > 1) {
        stem.appendChild(el("div", "lp-item-label", card.items[index] && card.items[index].label));
      }
      var block = el("div");
      block.innerHTML = html;
      stem.appendChild(block);
      body.appendChild(stem);
    });
    (card.figures_q || []).forEach(function (figure) {
      var image = el("img", "lp-fig");
      image.src = figure.src;
      image.alt = "题目配图";
      body.appendChild(image);
    });
    return body;
  }

  function buildCardScreen(card, unarranged) {
    var screen = el("div", "lp-screen lp-card-screen");
    var stem = el("div", "lp-stem");
    stem.appendChild(stemBody(card));
    screen.appendChild(stem);
    var side = el("div", "lp-side");
    var strip = el("div", "lp-strip");
    strip.appendChild(el("span", "lp-strip-question", "第 " + card.label + " 题"));
    strip.appendChild(el("span", "lp-tier lp-tier-" + card.tier, card.tier));
    strip.appendChild(el("span", "lp-strip-item", "得分率 " + pct(card.rate)));
    if (unarranged) strip.appendChild(el("span", "lp-strip-item", "未安排讲评"));
    side.appendChild(strip);
    var reveal = el("div", "lp-reveal");
    side.appendChild(reveal);
    screen.appendChild(side);
    return { el: screen, reveal: reveal };
  }

  function newStage(title, cls) {
    var stage = el("section", "lp-stage " + cls);
    stage.hidden = true;
    stage.appendChild(el("h2", "lp-stage-title", title));
    return stage;
  }

  function appendItemLabel(section, card, item) {
    if (card.items.length > 1) section.appendChild(el("h3", "lp-item-label", "第 " + item.label + " 题"));
  }

  function answerStage(card, items) {
    var stage = newStage("参考答案", "lp-answer");
    var figures = items.length === card.items.length ? (card.figures_a || []) : [];
    items.forEach(function (item) {
      appendItemLabel(stage, card, item);
      if (item.answer_html) {
        var answer = el("div", "lp-answer-text");
        answer.innerHTML = item.answer_html;
        stage.appendChild(answer);
      } else if (!figures.length) {
        stage.appendChild(el("p", "lp-note", "暂无已保存的参考答案"));
      }
    });
    figures.forEach(function (figure) {
      var image = el("img", "lp-fig");
      image.loading = "lazy";
      image.src = figure.src;
      image.alt = "参考答案配图";
      stage.appendChild(image);
    });
    return stage;
  }

  function wrongRow(group, studentName) {
    var row = el("div", "lp-wrong-row");
    if (group.title) row.appendChild(el("p", "lp-wrong-title", group.title));
    var line = el("span", "lp-wrong-line");
    var answer = el("span", "lp-wrong-answer");
    answer.innerHTML = group.answer_html;
    line.appendChild(answer);
    line.appendChild(el("span", "lp-count", group.count + " 人"));
    if (studentName && group.student_ids && group.student_ids.length) {
      var details = el("details", "lp-wrong-students");
      var summary = el("summary");
      summary.appendChild(line);
      var names = el("p", "lp-student-names");
      details.append(summary, names);
      details.addEventListener("toggle", function () {
        var students = details.open ? group.student_ids.map(studentName).filter(Boolean) : [];
        names.textContent = details.open ? (students.join("、") || "暂未读取到学生姓名") : "";
      });
      row.appendChild(details);
    } else {
      row.appendChild(line);
    }
    return row;
  }

  function appendSample(row, sample) {
    if (!sample || !sample.crop) return;
    var button = el("button", "lp-thumb-button");
    button.type = "button";
    button.setAttribute("aria-label", "放大查看原卷题区");
    var image = el("img", "lp-thumb");
    image.loading = "lazy";
    image.alt = "学生原卷题区";
    image.addEventListener("error", function () { button.remove(); }, { once: true });
    if (sample.crop.startsWith("asset:")) image.dataset.lessonAsset = sample.crop.slice(6);
    else image.src = sample.crop;
    button.appendChild(image);
    row.appendChild(button);
  }

  function otherAnswers(groups, studentName) {
    var details = el("details", "lp-other-answers");
    details.appendChild(el("summary", "", "其他错误答案 · " + groups.length + " 类"));
    groups.forEach(function (group) {
      details.appendChild(wrongRow(group, studentName));
    });
    return details;
  }

  function wrongAnswerGroups(item) {
    if (item.wrong_answers) return item.wrong_answers;

    var groups;
    if (item.distribution) {
      groups = item.distribution.groups.filter(function (group) {
        return !group.blank && group.count > 0;
      });
    } else {
      var errors = item.parts.filter(function (part) { return part.included; })
        .flatMap(function (part) { return part.steps || []; })
        .flatMap(function (step) { return step.errors || []; })
        .concat(item.errors_unplaced || []);
      groups = errors.filter(function (error) {
        return !error.predicted && error.count > 0 && error.transcript_html;
      }).map(function (error) {
        return { title: error.title, answer_html: error.transcript_html, count: error.count };
      });
    }
    groups.sort(function (a, b) { return b.count - a.count; });
    var frequentCount = Math.min(3, groups.filter(function (group) { return group.count >= 2; }).length);
    return { frequent: groups.slice(0, frequentCount), other: groups.slice(frequentCount) };
  }

  function wrongStage(card, items, studentName) {
    var entries = items.map(function (item) {
      return { item: item, groups: wrongAnswerGroups(item) };
    });
    var frequent = entries.some(function (entry) {
      return entry.groups.frequent.length > 0;
    });
    var stage = newStage(frequent ? "高频错答" : "错答", "lp-wrong-stage");
    entries.forEach(function (entry) {
      var item = entry.item;
      var groups = entry.groups;
      if (!item.lost && !groups.frequent.length && !groups.other.length) return;
      var section = el("div", "lp-wrong-section");
      appendItemLabel(section, card, item);
      groups.frequent.forEach(function (group) {
        var row = wrongRow(group, studentName);
        if (card.kind !== "choice") appendSample(row, group.sample);
        section.appendChild(row);
      });
      if (groups.other.length) section.appendChild(otherAnswers(groups.other, studentName));
      if (!groups.frequent.length && !groups.other.length) {
        section.appendChild(el("p", "lp-note", "暂无可核对的错答记录"));
      }
      stage.appendChild(section);
    });
    return stage.children.length > 1 ? stage : null;
  }

  function cardStages(card, studentName) {
    var items = card.items.filter(hasPart);
    if (!items.length) return [];
    var stages = [answerStage(card, items)];
    var wrong = wrongStage(card, items, studentName);
    if (wrong) stages.push(wrong);
    return stages;
  }

  window.LessonPlayerDOM = {
    el: el, hasPart: hasPart, buildBlockScreen: buildBlockScreen,
    buildCardScreen: buildCardScreen, cardStages: cardStages,
  };
})();
