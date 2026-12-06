/* 混凝土试块养护台 · 报告签发（conccure-07 冲正签发门闩） */
(function () {
  const api = "/api/reports";
  const title = "报告签发";
  const $ = (id) => document.getElementById(id);

  function dump(el, obj) {
    if (!el) return;
    el.textContent = typeof obj === "string" ? obj : JSON.stringify(obj, null, 2);
  }

  function setSignResult(ok, html) {
    const box = $("sign-out");
    box.classList.remove("hidden", "ok", "err");
    box.classList.add(ok ? "ok" : "err");
    box.innerHTML = html;
  }

  async function refresh() {
    const rows = await CU.get(api);
    CU.renderTable($("data-table"), rows.items || [], ["id", "report_no", "age_no", "status", "note"]);
    const sum = await CU.get(api + "/summary");
    $("summary-box").textContent = JSON.stringify(sum, null, 2);
  }

  async function signReport() {
    const idRaw = $("sign-id").value.trim();
    if (!idRaw || !Number.isFinite(Number(idRaw))) {
      CU.flash("请填写有效的报告 ID", true);
      return;
    }
    const id = Number(idRaw);
    const btn = $("btn-sign");
    btn.disabled = true;
    try {
      const data = await CU.post(`/api/reports/${id}/sign`, {});
      const item = data.item || {};
      setSignResult(true,
        `<div class="kv-line"><b>报告签发成功</b> <span class="chip ok">已签发</span></div>` +
        `<div class="kv-line">报告 ${CU.esc(item.report_no)}（id=${CU.esc(item.id)}）龄期键 ${CU.esc(item.age_no)} → 状态 <b>${CU.esc(item.status)}</b></div>` +
        `<pre class="mono">${CU.esc(JSON.stringify(data, null, 2))}</pre>`);
      CU.flash(`报告 ${item.report_no} 已签发（冲正门闩通过）`, false);
      await refresh();
    } catch (e) {
      // 影子假绿 / 缺凭证 / 缺回写 / 争抢：同一稳定拒码，报告保持草稿
      setSignResult(false,
        `<div class="kv-line"><b>签发被冲正门闩拒绝，报告状态不变（仍为草稿）</b></div>` +
        `<div class="kv-line">${CU.esc(CU.errText(e))}</div>` +
        (e.data ? `<pre class="mono">${CU.esc(JSON.stringify(e.data, null, 2))}</pre>` : ""));
      CU.flash("签发拒绝：" + CU.errText(e), true);
      await refresh().catch(() => {});
    } finally {
      btn.disabled = false;
    }
  }

  async function correctionRead() {
    const ageNo = $("read-age").value.trim();
    if (!ageNo) { CU.flash("请填写龄期键", true); return; }
    try {
      const data = await CU.get("/api/reports/correction-read?age_no=" + encodeURIComponent(ageNo));
      const box = $("corr-read-box");
      if (data.formal) {
        box.innerHTML =
          `<div class="result-box ok"><div class="kv-line">报告侧读到<b>已冲正集合</b>：` +
          `<span class="chip ok">formal=true</span></div>` +
          `<div class="kv-line">龄期键 ${CU.esc(data.age_no)} · 冲正后天数 <b>${CU.esc(data.days)}</b> · 凭证 ${CU.esc(data.voucher_no)}</div>` +
          `<div class="muted">${CU.esc(data.reason || "")}</div></div>`;
      } else {
        box.innerHTML =
          `<div class="result-box err"><div class="kv-line">报告侧<b>读冲正为空</b>，不得据此签发（防假绿）：` +
          `<span class="chip bad code">${CU.esc(data.code || "NONE")}</span></div>` +
          `<div class="kv-line">${CU.esc(data.reason || "")}</div></div>`;
      }
      CU.flash(data.formal ? `correction-read：正式冲正 days=${data.days}` : `correction-read：${data.code}（读空）`, !data.formal);
    } catch (e) {
      $("corr-read-box").innerHTML =
        `<div class="result-box err"><div class="kv-line">${CU.esc(CU.errText(e))}</div></div>`;
      CU.flash(CU.errText(e), true);
    }
  }

  function renderCorrGate(gate) {
    const box = $("corr-gate-box");
    if (!gate) { box.innerHTML = ""; return; }
    const badge = gate.balanced
      ? '<span class="badge-balance ok">冲正三账对账平衡</span>'
      : '<span class="badge-balance bad">对账不平</span>';
    const checks = (gate.checks || []).map((c) =>
      `<div class="kv-line">${c.ok ? '<span class="chip ok">可签</span>' : `<span class="chip bad code">${CU.esc(c.code || "RED")}</span>`}` +
      ` <b>${CU.esc(c.age_no)}</b> <span class="muted">${CU.esc(c.state || "")} · ${CU.esc(c.reason || "")}</span></div>`).join("");
    box.innerHTML =
      `<div style="margin-top:10px"><h3 style="font-size:14px;margin:6px 0">冲正门闩快照（red=${gate.red ?? 0} / total=${gate.total ?? 0}）</h3>${badge}</div>` +
      (checks || '<p class="muted">暂无冲正活动的龄期键。</p>');
  }

  async function loadCorrGate() {
    const snap = await CU.get("/api/gate/snapshot");
    renderCorrGate(snap.correction_gate);
    return snap;
  }

  function bind() {
    CU.wireChrome();
    $("btn-refresh").onclick = () => refresh().catch((e) => CU.flash(e, true));
    $("btn-sign").onclick = signReport;
    $("btn-corr-read").onclick = correctionRead;
    $("btn-corr-gate").onclick = () => loadCorrGate()
      .then(() => CU.flash("冲正门闩快照已刷新", false))
      .catch((e) => CU.flash(e, true));

    $("action-form").onsubmit = async (e) => {
      e.preventDefault();
      try {
        const fd = new FormData(e.target);
        const body = {};
        fd.forEach((v, k) => { body[k] = v; });
        await CU.post(api, body);
        CU.flash(title + "已写入", false);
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
        renderCorrGate(out.correction_gate);
      } catch (ex) { CU.flash(ex, true); }
    };
  }
  function start() {
    bind();
    setTimeout(async () => {
      try {
        await CU.boot(title);
        await refresh();
        await loadCorrGate().catch(() => {});
      } catch (e) { CU.flash(e, true); }
    }, 50);
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start);
  else start();
})();
