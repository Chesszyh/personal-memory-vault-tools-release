"use strict";

window.relateCandidate = null;

function renderLifecycle(detail) {
  const target = document.getElementById("lifecycle-controls");
  clear(target);
  const candidate = detail.candidate;
  const life = candidate.lifecycle;
  const sourceLabels = {
    direct_statement: "用户历史消息",
    model_summary: "模型总结",
    activity_observation: "活动观察",
  };

  const headerInfo = node("div", "section-heading");
  const kindBadge = node("span", "source-kind-pill", `证据来源：${sourceLabels[candidate.source_kind] || candidate.source_kind}`);
  headerInfo.append(kindBadge);
  target.append(headerInfo);

  const form = node("form", "lifecycle-form");
  const grid1 = node("div", "lifecycle-grid");
  const grid2 = node("div", "lifecycle-grid");

  function field(label, name, type, value, choices, parent = form) {
    const wrapper = node("label", "", label);
    const input = node(choices ? "select" : "input");
    input.name = name;
    if (choices) {
      for (const [key, title] of choices) {
        const option = node("option", "", title);
        option.value = key;
        input.append(option);
      }
    } else {
      input.type = type;
    }
    input.value = value || "";
    wrapper.append(input);
    parent.append(wrapper);
    return input;
  }

  const scope = field("作用域", "scope_type", "text", life.scope_type, [
    ["unknown", "待确认"],
    ["global", "全局"],
    ["project", "项目"],
    ["relationship", "关系"],
    ["device", "设备"],
    ["conversation", "会话"],
  ], grid1);

  const key = field("作用域名称", "scope_key", "text", life.scope_key, null, grid1);
  field("开始日期（含）", "valid_from", "date", life.valid_from, null, grid2);
  field("结束日期（不含）", "valid_until", "date", life.valid_until, null, grid2);

  form.append(grid1, grid2);

  const row3 = node("div", "lifecycle-grid");
  field("适用状态", "applicability", "text", life.applicability, [
    ["unknown", "待确认"],
    ["active", "适用"],
    ["ended", "已结束"],
  ], row3);

  const saveWrapper = node("div", "");
  saveWrapper.style.display = "flex";
  saveWrapper.style.alignItems = "flex-end";
  const save = node("button", "primary-button compact", "保存适用范围");
  save.type = "submit";
  saveWrapper.append(save);
  row3.append(saveWrapper);
  form.append(row3);

  function updateKey() {
    key.disabled = ["unknown", "global"].includes(scope.value);
  }
  scope.addEventListener("change", updateKey);
  updateKey();

  async function change(path, data) {
    try {
      await api(path, { method: "POST", body: JSON.stringify(data) });
      await openDetail(candidate.candidate_id);
      toast("已保存更新");
    } catch (error) {
      toast(error.message, true);
    }
  }

  window.relateCandidate = async function (otherId, relation) {
    other.value = otherId;
    if (relation === "supersedes") {
      relationDetails.open = true;
      effective.required = true;
      effective.focus();
      effective.scrollIntoView({block: "nearest"});
      toast("请选择生效日期，再点击“由该候选替代本条”。");
      return;
    }
    await change("/api/relations", {
      candidate_id: candidate.candidate_id,
      other_id: otherId,
      relation,
      effective_from: null,
    });
  };

  form.addEventListener("submit", (event) => {
    event.preventDefault();
    const data = Object.fromEntries(new FormData(form));
    for (const name of ["scope_key", "valid_from", "valid_until"]) {
      data[name] = data[name] || null;
    }
    change("/api/lifecycle", { ...data, candidate_id: candidate.candidate_id });
  });
  target.append(form);

  if (life.replacement) {
    const repNotice = node("div", "rail-note");
    repNotice.style.marginBottom = "10px";
    repNotice.append(
      node("strong", "", "已由后续候选替代"),
      node("p", "", `自 ${life.replacement.effective_from || "即日起"} 起由 ${life.replacement.candidate_id} 替代`),
    );
    target.append(repNotice);
  }

  const relationDetails = node("details", "original-disclosure");
  relationDetails.append(node("summary", "", "手动关联另一条候选（替代/冲突）"));
  const relationForm = node("form", "lifecycle-form");
  const otherLabel = node("label", "", "另一条候选 ID");
  const other = node("input");
  other.placeholder = "memc_...";
  other.required = true;
  otherLabel.append(other);
  relationForm.append(otherLabel);

  const dateLabel = node("label", "", "替代生效日期（替代时必填）");
  const effective = node("input");
  effective.type = "date";
  dateLabel.append(effective);
  relationForm.append(dateLabel);

  relationForm.addEventListener("submit", (event) => event.preventDefault());
  const btnRow = node("div", "modal-actions");
  btnRow.style.marginTop = "8px";
  for (const [relation, label] of [
    ["supersedes", "由该候选替代本条"],
    ["conflict", "标记冲突"],
    ["resolve_conflict", "解除冲突"],
  ]) {
    const button = node("button", "quiet-button compact", label);
    button.type = "button";
    button.addEventListener("click", () => {
      if (!other.value.trim()) {
        other.reportValidity();
        return;
      }
      if (relation === "supersedes" && !effective.value) {
        effective.required = true;
        effective.reportValidity();
        return;
      }
      change("/api/relations", {
        candidate_id: candidate.candidate_id,
        other_id: other.value.trim(),
        relation,
        effective_from: effective.value || null,
      });
    });
    btnRow.append(button);
  }
  relationForm.append(btnRow);
  relationDetails.append(relationForm);
  target.append(relationDetails);

  for (const [id, active] of Object.entries(life.conflicts)) {
    if (active) {
      const conflictBox = node("div", "rail-note");
      conflictBox.style.borderColor = "var(--danger)";
      conflictBox.style.marginBottom = "8px";
      conflictBox.append(
        node("strong", "", "存在未解决冲突"),
        node("p", "", `与候选 ${id} 冲突`),
      );
      target.append(conflictBox);
    }
  }

  const history = node("details", "decision-history-section");
  history.append(node("summary", "", "适用范围与来源变更历史"));
  const historyList = node("div", "decision-history");
  for (const event of detail.lifecycle_history) {
    const line = node("div", "decision-event");
    line.append(node("span", "", `${event.occurred_at} · ${event.action}`));
    if (["lifecycle", "supersedes", "conflict", "resolve_conflict"].includes(event.action)) {
      const undo = node("button", "text-button", "撤销");
      undo.type = "button";
      undo.addEventListener("click", () => change("/api/undo", { event_id: event.id }));
      line.append(undo);
    }
    historyList.append(line);
  }
  history.append(historyList);
  target.append(history);

  if (detail.context.evidence) {
    for (const reference of detail.context.evidence) {
      const section = node("details", "original-disclosure");
      const kindLabel = {
        unknown_summary: "十分钟摘要（形成方式未记录）",
        model_summary: "模型总结",
        activity_observation: "活动观察",
        user_edit: "用户编辑",
      }[reference.kind] || reference.kind;
      section.append(node("summary", "", `${kindLabel} · ${reference.source_id}`));
      section.append(node("pre", "", reference.content || reference.note || `外部引用，未离线验证：${reference.external_ref}`));
      target.append(section);
    }
  }
}
