/* 钟表游丝校准台 · 位差测 */
(function () {
  const api = "/api/positions";
  const title = "位差测";
  async function refresh() {
    const rows = await WH.get(api);
    WH.renderTable(document.getElementById("data-table"), rows.items || [], ["id", "status", "note"]);
    const sum = await WH.get(api + "/summary");
    document.getElementById("summary-box").textContent = JSON.stringify(sum, null, 2);
    const intents = await WH.get(api + "/intents");
    document.getElementById("intents-box").textContent = JSON.stringify(intents.items || [], null, 2);
    const rec = await WH.get(api + "/th-reconcile");
    document.getElementById("reconcile-box").textContent = "账实联查: " + JSON.stringify(rec, null, 2);
    const badge = document.getElementById("upgrade-badge");
    if (rec.ok) { badge.className = "chip ok"; badge.textContent = "账实平"; }
    else { badge.className = "chip warn"; badge.textContent = "账实不符 " + (rec.mismatches || []).length + " 笔"; }
  }
  function thBody(fd) {
    return { status: fd.get("status"), th_pair: { temp_c: fd.get("temp_c"), rh_pct: fd.get("rh_pct") } };
  }
  function bind() {
    WH.wireChrome();
    document.getElementById("btn-refresh").onclick = () => refresh().catch((e) => WH.flash(e, true));
    document.getElementById("action-form").onsubmit = async (e) => {
      e.preventDefault();
      try {
        const fd = new FormData(e.target);
        const body = {};
        fd.forEach((v, k) => { body[k] = v; });
        await WH.post(api, body);
        WH.flash(title + "已写入", false);
        e.target.reset();
        await refresh();
      } catch (ex) { WH.flash(ex, true); }
    };
    document.getElementById("upgrade-form").onsubmit = async (e) => {
      e.preventDefault();
      try {
        const fd = new FormData(e.target);
        await WH.post(api + "/" + fd.get("pos_id") + "/upgrade", thBody(fd));
        WH.flash("升档已落账（档位+采样对同笔）", false);
        await refresh();
      } catch (ex) { WH.flash(ex, true); }
    };
    document.getElementById("btn-intent").onclick = async () => {
      try {
        const fd = new FormData(document.getElementById("upgrade-form"));
        const out = await WH.post(api + "/" + fd.get("pos_id") + "/upgrade-intent", thBody(fd));
        WH.flash("升档意图已落凭证 " + (out.item && out.item.voucher_no), false);
        await refresh();
      } catch (ex) { WH.flash(ex, true); }
    };
    document.getElementById("btn-promote").onclick = async () => {
      try {
        const iid = document.getElementById("intent-id").value.trim();
        await WH.post(api + "/intents/" + iid + "/promote", {});
        WH.flash("已升正，采样对已物化", false);
        await refresh();
      } catch (ex) { WH.flash(ex, true); }
    };
    document.getElementById("btn-refresh-intents").onclick = () => refresh().catch((e) => WH.flash(e, true));
    document.getElementById("btn-cross").onclick = async () => {
      try {
        const ref = document.getElementById("cross-ref").value.trim();
        const out = await WH.get("/api/gate/snapshot?ref=" + encodeURIComponent(ref));
        document.getElementById("cross-out").textContent = JSON.stringify(out, null, 2);
        WH.renderReadiness(document.getElementById("readiness-box"), out.readiness);
      } catch (ex) { WH.flash(ex, true); }
    };
  }
  function start() {
    bind();
    setTimeout(async () => {
      try { await WH.boot(title); await refresh(); }
      catch (e) { WH.flash(e, true); }
    }, 50);
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start);
  else start();
})();
