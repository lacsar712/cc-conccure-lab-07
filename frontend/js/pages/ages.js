/* 混凝土试块养护台 · 龄期台账（conccure-07 冲正工作台） */
(function () {
  const api = "/api/ages";
  const title = "龄期台账";
  const $ = (id) => document.getElementById(id);
  const isWriter = () => !!(CU.user && CU.user.role === "dispatcher");

  function dump(el, obj) {
    if (!el) return;
    el.textContent = typeof obj === "string" ? obj : JSON.stringify(obj, null, 2);
  }

  function showResult(ok, html) {
    const box = $("corr-result");
    if (!box) return;
    box.classList.remove("hidden", "ok", "err");
    box.classList.add(ok ? "ok" : "err");
    box.innerHTML = html;
  }

  function codeChip(code, state) {
    if (!code) {
      if (state === "OK") return '<span class="chip ok">冲正三腿齐</span>';
      return '<span class="chip neutral">无冲正</span>';
    }
    const cls = code === "AGE_CORR_SHADOW_PENDING" ? "warn" : "bad";
    return `<span class="chip ${cls} code" title="统一拒码">${CU.esc(code)}</span>`;
  }

  function renderAgeRows(rows) {
    const el = $("data-table");
    if (!rows || !rows.length) { el.innerHTML = '<p class="muted">暂无数据</p>'; return; }
    const writer = isWriter();
    const head = ["ID", "龄期键", "强度等级", "现行天数", "状态", "冲正裁决（四表面同码）", "操作"];
    const body = rows.map((r) => {
      const chip = codeChip(r.corr_code, r.corr_state);
      const reason = r.corr_reason
        ? `<span class="corr-reason">${CU.esc(r.corr_reason)}</span>` : "";
      const corrBtn = writer
        ? `<button type="button" class="btn-mini" data-act="corr" data-id="${CU.esc(r.id)}"
             data-age="${CU.esc(r.age_no)}" data-days="${CU.esc(r.days)}">冲正</button>`
        : `<button type="button" class="btn-mini" disabled title="只读账号不可写">冲正</button>`;
      return `<tr>
        <td>${CU.esc(r.id)}</td>
        <td><b>${CU.esc(r.age_no)}</b></td>
        <td>${CU.esc(r.grade_no)}</td>
        <td><b>${CU.esc(r.days)}</b></td>
        <td>${CU.esc(r.status)}</td>
        <td>${chip}${reason}</td>
        <td>${corrBtn}
            <button type="button" class="btn-mini btn-secondary" data-act="detail" data-id="${CU.esc(r.id)}">详情</button>
        </td>
      </tr>`;
    }).join("");
    el.innerHTML = `<table><thead><tr>${head.map((h) => `<th>${h}</th>`).join("")}</tr></thead><tbody>${body}</tbody></table>`;
  }

  async function refresh() {
    const rows = await CU.get(api);
    renderAgeRows(rows.items || []);
    const sum = await CU.get(api + "/summary");
    $("summary-box").textContent = JSON.stringify(sum, null, 2);
  }

  function fillCorrForm(ageNo, days) {
    $("corr-age-no").value = ageNo || "";
    if (days !== undefined && days !== null && days !== "") $("corr-expect").value = days;
    $("corr-new").focus();
    showResult(true, `<div class="kv-line">已带入龄期键 <b>${CU.esc(ageNo)}</b> 的现行值 ${CU.esc(days)} 作为 <code>expect_days</code> 乐观锁期望值；请填写冲正后天数与事由。</div>`);
  }

  function readCorrBody() {
    const ageNo = $("corr-age-no").value.trim();
    const newRaw = $("corr-new").value.trim();
    const reason = $("corr-reason").value.trim();
    if (!ageNo) throw new Error("请填写龄期键 age_no");
    if (newRaw === "") throw new Error("请填写冲正后天数 new_days");
    const newDays = Number(newRaw);
    if (!Number.isFinite(newDays)) throw new Error("new_days 必须是数值");
    if (!reason) throw new Error("冲正事由 reason 不能为空（拒因须落账可查）");
    const body = { age_no: ageNo, new_days: newDays, reason: reason };
    const expRaw = $("corr-expect").value.trim();
    if (expRaw !== "") {
      const expect = Number(expRaw);
      if (!Number.isFinite(expect)) throw new Error("expect_days 必须是数值");
      body.expect_days = expect;
    }
    return body;
  }

  async function submitCorrection(kind, btn) {
    let body;
    try { body = readCorrBody(); }
    catch (e) { CU.flash(CU.errText(e), true); showResult(false, `<div class="kv-line">${CU.esc(CU.errText(e))}</div>`); return; }
    const url = kind === "alpha" ? "/api/ages/corrections" : "/api/ages/shadow-corrections";
    const btns = [$("btn-alpha"), $("btn-beta")];
    btns.forEach((b) => { b.disabled = true; });
    try {
      const data = await CU.post(url, body);
      if (kind === "alpha") {
        const v = data.voucher || data.correction || {};
        const e = data.edge || {};
        const a = data.archive || {};
        showResult(true,
          `<div class="kv-line"><b>甲路径正式冲正成立（三腿同事务已提交）</b> <span class="chip ok">${CU.esc(data.code)}</span></div>` +
          `<div class="kv-line">② 冲正凭证：<b>${CU.esc(v.voucher_no)}</b> · path=${CU.esc(v.path)} · 状态 ${CU.esc(v.status)}</div>` +
          `<div class="kv-line">① 改现行：${CU.esc(v.old_days)} → <b>${CU.esc(data.age ? data.age.days : v.new_days)}</b></div>` +
          `<div class="kv-line">③ 回写原日边：${CU.esc(e.edge_no || "-")} · 状态 <b>${CU.esc(e.status || "-")}</b> · 回写值 ${CU.esc(e.current_days ?? "-")}（挂凭证 ${CU.esc(e.correction_no || "-")}）</div>` +
          `<div class="kv-line">虚高现行沉只读归档：${CU.esc(a.archive_no || "-")} · 归档天数 ${CU.esc(a.days ?? "-")}</div>` +
          `<pre class="mono">${CU.esc(JSON.stringify(data, null, 2))}</pre>`);
        CU.flash(`冲正成立：凭证 ${v.voucher_no}，现行已改、原日边已回写`, false);
      } else {
        const s = data.shadow || {};
        const t = data.track || {};
        showResult(true,
          `<div class="kv-line"><b>乙路径影子冲正双写完成（正式 ages / 原日边零改）</b> <span class="chip ok">${CU.esc(data.code)}</span></div>` +
          `<div class="kv-line">影子票轨：<b>${CU.esc(s.shadow_no || data.shadow_no)}</b>（状态 ${CU.esc(s.status || "")}）</div>` +
          `<div class="kv-line">账轨：<b>${CU.esc(t.track_no || data.track_no)}</b> · rail=${CU.esc(t.rail || "账轨")} · 票轨/账轨同内容双写</div>` +
          `<div class="kv-line">意图值：${CU.esc(s.old_days)} → ${CU.esc(s.new_days)}；升正前报告不得据此签发</div>` +
          `<pre class="mono">${CU.esc(JSON.stringify(data, null, 2))}</pre>`);
        CU.flash(`影子冲正已双写：${s.shadow_no || data.shadow_no}（待升正）`, false);
      }
      $("corr-reason").value = "";
      await refresh();
      await loadShadows();
      await loadReconcile();
    } catch (e) {
      // 缺凭证/缺回写/争抢/影子门：后端整笔回滚，现行保持不变 —— 刷新列表让同一拒码可见
      showResult(false,
        `<div class="kv-line"><b>冲正被拒，未齐部分已一并回滚</b></div>` +
        `<div class="kv-line">${CU.esc(CU.errText(e))}</div>` +
        `<div class="muted">台账现行值保持点击前的原值；列表 / 详情 / 凭证附页 / 原日明细使用同一拒码。</div>` +
        (e.data ? `<pre class="mono">${CU.esc(JSON.stringify(e.data, null, 2))}</pre>` : ""));
      CU.flash(CU.errText(e), true);
      await refresh().catch(() => {});
      await loadShadows().catch(() => {});
    } finally {
      btns.forEach((b) => { b.disabled = false; });
      if (btn) btn.disabled = false;
    }
  }

  function renderShadows(items) {
    const el = $("shadow-table");
    if (!items || !items.length) { el.innerHTML = '<p class="muted">暂无影子冲正票（乙路径发起后在此双轨列示）</p>'; return; }
    const writer = isWriter();
    const head = ["影子票号", "账轨号", "龄期键", "旧→新", "事由", "状态", "正式凭证", "操作"];
    const body = items.map((s) => {
      const pending = s.status === "影子待升正";
      const statusChip = pending
        ? '<span class="chip warn">影子待升正</span>'
        : '<span class="chip ok">已升正</span>';
      const act = pending
        ? (writer
            ? `<button type="button" class="btn-mini" data-act="promote" data-no="${CU.esc(s.shadow_no)}">升正</button>`
            : `<button type="button" class="btn-mini" disabled>升正</button>`)
        : '<span class="muted">—</span>';
      return `<tr>
        <td><b>${CU.esc(s.shadow_no)}</b></td>
        <td>${CU.esc(s.track_no)}</td>
        <td>${CU.esc(s.age_no)}</td>
        <td>${CU.esc(s.old_days)} → <b>${CU.esc(s.new_days)}</b></td>
        <td>${CU.esc(s.reason || "")}</td>
        <td>${statusChip}</td>
        <td>${CU.esc(s.formal_voucher_no || "—")}</td>
        <td>${act}</td>
      </tr>`;
    }).join("");
    el.innerHTML = `<table><thead><tr>${head.map((h) => `<th>${h}</th>`).join("")}</tr></thead><tbody>${body}</tbody></table>`;
  }

  async function loadShadows() {
    const data = await CU.get("/api/ages/shadow-corrections");
    renderShadows(data.items || []);
  }

  async function promoteShadow(no, btn) {
    if (btn) btn.disabled = true;
    try {
      const data = await CU.post(`/api/ages/shadow-corrections/${encodeURIComponent(no)}/promote`, {});
      const v = data.voucher || data.correction || {};
      CU.flash(`影子票 ${no} 已升正：正式凭证 ${v.voucher_no}，报告改读已冲正集合`, false);
      await Promise.all([refresh(), loadShadows(), loadReconcile()]);
    } catch (e) {
      CU.flash("升正被拒：" + CU.errText(e), true);
      showResult(false, `<div class="kv-line">影子升正失败：${CU.esc(CU.errText(e))}</div>`);
      if (btn) btn.disabled = false;
    }
  }

  function renderReconcile(rep) {
    const box = $("recon-box");
    if (!rep) { box.innerHTML = ""; return; }
    const badge = rep.balanced
      ? '<span class="badge-balance ok">✔ 跨表对账平衡：凭证 ↔ 原日边 ↔ 现行，影子票轨 ↔ 账轨</span>'
      : '<span class="badge-balance bad">✘ 跨表对账不平（存在双写差异）</span>';
    const c = rep.counts || {};
    const pairs = (rep.voucher_edge_pairs || []).map((p) =>
      `<tr><td>${CU.esc(p.voucher_no)}</td><td>${CU.esc(p.age_no)}</td><td>${CU.esc(p.path)}</td>` +
      `<td>${p.joined ? CU.esc(p.edge_no) : '<span style="color:#e07a6b">缺回写</span>'}</td>` +
      `<td>${CU.esc(p.old_days)}→${CU.esc(p.new_days)}</td></tr>`).join("");
    const rails = (rep.shadow_rails || []).map((r) =>
      `<tr><td>${CU.esc(r.shadow_no)}</td><td>${CU.esc(r.track_no)}</td><td>${CU.esc(r.age_no)}</td>` +
      `<td>${CU.esc(r.status)}</td><td>${r.rails_match ? '<span class="chip ok">两轨一致</span>' : '<span class="chip bad">两轨不符</span>'}</td></tr>`).join("");
    const mis = (rep.mismatches || []).map((m) =>
      `<div class="mismatch-item">✘ [${CU.esc(m.code || "")}] ${CU.esc(m.kind)} · ${CU.esc(m.age_no || "")} · ${CU.esc(m.ref || "")}：${CU.esc(m.detail || "")}</div>`).join("");
    box.innerHTML =
      `<div>${badge}</div>` +
      `<div class="kv-line">计数：凭证 <b>${c.vouchers ?? 0}</b> · 原日边 <b>${c.day_edges ?? 0}</b> · 影子票 <b>${c.shadows ?? 0}</b> · 账轨 <b>${c.tracks ?? 0}</b> · 归档 <b>${c.archives ?? 0}</b></div>` +
      (mis ? `<div style="margin:8px 0">${mis}</div>` : '<div class="kv-line muted">无差异项。</div>') +
      (pairs ? `<h3 class="muted" style="font-size:13px">凭证 ↔ 原日边联查对</h3><table><thead><tr><th>凭证号</th><th>龄期键</th><th>路径</th><th>原日边</th><th>旧→新</th></tr></thead><tbody>${pairs}</tbody></table>` : "") +
      (rails ? `<h3 class="muted" style="font-size:13px">影子双轨对账</h3><table><thead><tr><th>影子票</th><th>账轨</th><th>龄期键</th><th>状态</th><th>轨一致性</th></tr></thead><tbody>${rails}</tbody></table>` : "");
  }

  async function loadReconcile() {
    const rep = await CU.get("/api/ages/corrections/reconcile");
    renderReconcile(rep);
    return rep;
  }

  async function lookupVoucher() {
    const no = $("case-voucher").value.trim();
    if (!no) { CU.flash("请输入冲正凭证号", true); return; }
    try {
      const data = await CU.get("/api/ages/corrections/" + encodeURIComponent(no));
      dump($("case-out"), data);
      CU.flash(`凭证附页 ${no} 三腿齐`, false);
    } catch (e) {
      dump($("case-out"), { code: e.code, status: e.status, reason: e.message, envelope: e.data });
      CU.flash("凭证附页同拒：" + CU.errText(e), true);
    }
  }

  async function lookupEdges() {
    const ageNo = $("edge-age").value.trim();
    if (!ageNo) { CU.flash("请输入龄期键", true); return; }
    try {
      const data = await CU.get("/api/ages/day-edges?age_no=" + encodeURIComponent(ageNo));
      dump($("case-out"), data);
      CU.flash(`原日明细 ${ageNo}：${(data.items || []).length} 条`, false);
    } catch (e) {
      // 原日明细表面对不成立冲正返回同一稳定拒码（如 AGE_CORR_NO_DAY_EDGE）
      dump($("case-out"), { code: e.code, status: e.status, reason: e.message, envelope: e.data });
      CU.flash("原日明细同拒：" + CU.errText(e), true);
    }
  }

  async function lookupVouchers() {
    const ageNo = $("edge-age").value.trim();
    const qs = ageNo ? "?age_no=" + encodeURIComponent(ageNo) : "";
    const data = await CU.get("/api/ages/corrections" + qs);
    dump($("case-out"), data);
    CU.flash(`凭证列表 ${(data.items || []).length} 张`, false);
  }

  async function runReconcileButton() {
    try {
      const rep = await loadReconcile();
      dump($("case-out"), rep);
      CU.flash(rep.balanced ? "跨表对账平衡" : `对账不平：${(rep.mismatches || []).length} 处差异`, !rep.balanced);
    } catch (e) { CU.flash(CU.errText(e), true); }
  }

  async function lookupDetail(id) {
    try {
      const data = await CU.get("/api/ages/detail/" + encodeURIComponent(id));
      dump($("case-out"), data);
      const v = data.item && data.item.verdict;
      CU.flash(v ? `详情裁决：${v.code || v.state}` : "详情已加载", false);
    } catch (e) {
      dump($("case-out"), { code: e.code, status: e.status, reason: e.message, envelope: e.data });
      CU.flash("详情表面同拒：" + CU.errText(e), true);
    }
  }

  function bind() {
    CU.wireChrome();
    $("btn-refresh").onclick = () => refresh().catch((e) => CU.flash(e, true));
    $("btn-shadow-refresh").onclick = () => loadShadows().catch((e) => CU.flash(e, true));

    $("btn-alpha").onclick = (e) => submitCorrection("alpha", e.currentTarget);
    $("btn-beta").onclick = (e) => submitCorrection("beta", e.currentTarget);
    $("btn-corr-clear").onclick = () => {
      ["corr-age-no", "corr-expect", "corr-new", "corr-reason"].forEach((id) => { $(id).value = ""; });
      $("corr-result").classList.add("hidden");
    };

    $("action-form").onsubmit = async (e) => {
      e.preventDefault();
      try {
        const fd = new FormData(e.target);
        const body = {};
        fd.forEach((v, k) => { body[k] = v; });
        await CU.post(api, body);
        CU.flash(title + "已写入（含原日边）", false);
        e.target.reset();
        await refresh();
      } catch (ex) { CU.flash(ex, true); }
    };

    $("btn-cross").onclick = async () => {
      try {
        const ref = $("cross-ref").value.trim();
        const out = await CU.get("/api/gate/snapshot?ref=" + encodeURIComponent(ref));
        $("cross-out").textContent = JSON.stringify(out, null, 2);
        CU.renderReadiness($("readiness-box"), out.readiness);
      } catch (ex) { CU.flash(ex, true); }
    };

    $("btn-voucher").onclick = lookupVoucher;
    $("btn-edges").onclick = lookupEdges;
    $("btn-vouchers").onclick = lookupVouchers;
    $("btn-reconcile").onclick = runReconcileButton;

    // 事件委托：列表行内「冲正 / 详情」
    $("data-table").addEventListener("click", (e) => {
      const btn = e.target.closest("button[data-act]");
      if (!btn) return;
      if (btn.dataset.act === "corr") fillCorrForm(btn.dataset.age, btn.dataset.days);
      if (btn.dataset.act === "detail") lookupDetail(btn.dataset.id);
    });
    // 事件委托：影子票「升正」
    $("shadow-table").addEventListener("click", (e) => {
      const btn = e.target.closest('button[data-act="promote"]');
      if (btn) promoteShadow(btn.dataset.no, btn);
    });
  }

  function start() {
    bind();
    setTimeout(async () => {
      try {
        await CU.boot(title);
        await refresh();
        await loadShadows();
        await loadReconcile();
      } catch (e) { CU.flash(e, true); }
    }, 50);
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start);
  else start();
})();
