/* Settings dialog (G3, G5, G7). What it changes is either kept in this browser (theme, default model), goes through
 * /api/settings (the engine's own retention of old conversations), /api/permissions* (G5: the default permission mode of new
 * conversations and the remembered "总是允许" rules) or /api/models* (G7: providers, models, the vision model, the default effort
 * and API keys - which are WRITE-ONLY: typed here, saved to a file only the local gateway reads, never shown again). "测试连接"
 * only asks the provider for its model list, which costs nothing.
 *
 * CF.openSettings(ctx, section) -> dialog. ctx (from app.js):
 *   theme(), setTheme(pref), modes {id: {label, desc}}, state() (= /api/state), defaults() -> {mode, profile}, setMode(id),
 *   setProfile(id), ensureGateway() -> Promise<gateway state>, onHistory() (the sidebar must re-read the list), engine() -> version,
 *   refresh() (re-read /api/state), quit() */
(function () {
  "use strict";
  const CF = window.CF;
  const h = CF.h;

  const sec = (id, title, ...kids) => h("section", { class: "set-sec", "data-sec": id }, h("h3", { text: title }), ...kids);
  const row = (title, desc, control) => h("div", { class: "set-row" },
    h("div", { class: "set-l" }, h("div", { class: "set-t", text: title }), desc ? h("div", { class: "set-d", text: CF.os(desc) }) : null),
    h("div", { class: "set-c" }, control));
  const note = (text, cls) => h("p", { class: "set-note" + (cls ? " " + cls : ""), text: CF.os(text) });
  const btn = (label, on, cls) => {
    const b = h("button", { class: "btn" + (cls ? " " + cls : ""), type: "button", text: label });
    b.addEventListener("click", on);
    return b;
  };

  function seg(options, value, pick) {
    const el = h("div", { class: "seg", role: "radiogroup" });
    options.forEach(([v, label]) => {
      const b = h("button", { type: "button", role: "radio", class: v === value ? "on" : "", "aria-checked": v === value ? "true" : "false", text: label });
      b.addEventListener("click", () => {
        pick(v);
        Array.from(el.children).forEach((c) => { const on = c === b; c.classList.toggle("on", on); c.setAttribute("aria-checked", on ? "true" : "false"); });
      });
      el.append(b);
    });
    return el;
  }

  function select(options, value, pick, label) {
    const el = h("select", { class: "sel", "aria-label": label });
    options.forEach(([v, text]) => el.append(h("option", { value: v, text })));
    el.value = value;
    el.addEventListener("change", () => pick(el.value));
    return el;
  }

  CF.openSettings = function (ctx, focusSection) {
    let data = null, problem = "", loading = true;
    let perm = null, permProblem = "";                 // GET /api/permissions: the "总是允许" rules and the default mode
    let md = null, mdProblem = "";                     // G7: GET /api/models
    let cat = null;                                    // the model list fetched from one provider: {pid, rows, q, busy, error}
    let addOpen = "";                                  // "provider" | "model": which add form is open
    const drafts = {};                                 // what was typed into a key box, until it is saved (never shown back)
    let cn = null, cnProblem = "";                     // G8: GET /api/connectors
    const cnTest = {};                                 // connector id -> the last 测试连接 result ({busy} while it runs)
    const dlg = CF.dialog({ title: "设置", wide: true, body: null });
    const bodyEl = () => dlg.el.querySelector(".modal-body");

    async function load() {
      try { data = await CF.api.get("/api/settings"); problem = ""; }
      catch (e) { problem = e.message || "读取失败"; }
      loading = false;
      render(true);
    }
    async function loadModels() {
      try { md = await CF.api.get("/api/models"); mdProblem = ""; }
      catch (e) { mdProblem = e.message || "读取失败"; }
      render(true);
    }

    /* ---- G7: models and providers ---- */
    async function modelsPost(what, body, okText) {
      try {
        const r = await CF.api.post("/api/models/" + what, body);
        md = r;
        if (okText) CF.toast(typeof okText === "function" ? okText(r) : okText);
        if (ctx.refresh) await ctx.refresh();
        render(true);
        return r;
      } catch (e) {
        CF.toast(e.message || "保存失败");
        return null;
      }
    }

    function slug(modelId, taken) {
      let b = String(modelId).split("/").pop().toLowerCase().replace(/[^a-z0-9_-]+/g, "-").replace(/^[-_]+|[-]+$/g, "").slice(0, 28) || "model";
      let id = b, n = 2;
      while (taken.has(id)) id = b.slice(0, 26) + "-" + n++;
      return id;
    }

    function capsText(p) {
      const bits = [];
      if (p.context_window || p.context) bits.push("上下文 " + kfmt(p.context_window || p.context));
      if (p.max_output) bits.push("输出 " + kfmt(p.max_output));
      if (p.price) bits.push("$" + p.price[0] + " / $" + p.price[1] + " 每百万 token");
      return bits.join(" · ");
    }
    const kfmt = (n) => n >= 1000000 ? (n / 1048576 >= 0.98 && n % 1048576 === 0 ? n / 1048576 + "M" : Math.round(n / 100000) / 10 + "M") : Math.round(n / 1024) + "K";

    async function saveKey(pv, input, b) {
      const v = (input.value || "").trim();
      if (!v) { CF.toast("先把 key 粘贴进框里"); return; }
      b.disabled = true;
      delete drafts[pv.id];                            // before the re-render, so the new box comes back empty
      input.value = "";
      const r = await modelsPost("key", { provider: pv.id, key: v }, null);
      b.disabled = false;
      if (r && r.has_key) CF.toast("已保存「" + pv.name + "」的 key（这里不会再显示它）· 不用重启，下一次请求就生效");
    }

    async function clearKey(pv) {
      const ok = await CF.confirm({ title: "删除「" + pv.name + "」的 key？", text: "删除后，用这个服务商的模型就发不出请求了，直到你重新填一个。", ok: "删除", danger: true });
      if (ok) modelsPost("key", { provider: pv.id, key: null }, "已删除 key");
    }

    async function testProvider(pv, b) {
      b.disabled = true;
      CF.toast("正在连接「" + pv.name + "」…");
      try {
        const r = await CF.api.post("/api/models/test", { provider: pv.id });
        if (!r.has_key) CF.toast("还没填 key");
        else if (r.ok) CF.toast(r.public_catalog ? "连得上 · 注意：它的模型目录不用 key 也能看，key 对不对要发一条消息才知道" : "连接成功，key 有效");
        else CF.toast("连接失败：" + (r.status ? "服务商回答 " + r.status + (r.status === 401 || r.status === 403 ? "（key 不对，或没开兼容模式）" : "") : r.error || "连不上"));
      } catch (e) { CF.toast(e.message || "测试失败"); }
      b.disabled = false;
    }

    async function fetchCatalog(pv) {
      cat = { pid: pv.id, name: pv.name, rows: null, q: "", busy: true, error: "" };
      render(true);
      try {
        const r = await CF.api.post("/api/models/catalog", { provider: pv.id });
        if (!cat || cat.pid !== pv.id) return;
        cat.busy = false;
        if (r.ok) cat.rows = r.models || [];
        else cat.error = "服务商没有给出模型列表" + (r.status ? "（" + r.status + "）" : "") + (r.error ? "：" + r.error : "");
      } catch (e) {
        if (!cat) return;
        cat.busy = false;
        cat.error = e.message || "拉取失败";
      }
      render(true);
    }

    function addFromCatalog(pv, row, b) {
      const taken = new Set((md.profiles || []).map((p) => p.id));
      b.disabled = true;
      const fields = { name: row.name || row.id, upstream: pv.id, model: row.id, vision: !!row.vision, uncensored: !!row.uncensored,
        tools: row.tools === false ? "off" : "on", effort: row.effort ? CF.EFFORTS.slice() : [] };
      if (row.context) fields.context_window = row.context;
      if (row.max_output) fields.max_output = row.max_output;
      if (row.price) fields.price = row.price;
      modelsPost("profile", { id: slug(row.id, taken), create: true, fields }, "已添加「" + fields.name + "」，模型菜单里就能选");
    }

    function catalogEl(pv) {
      if (!cat || cat.pid !== pv.id) return null;
      const close = btn("收起", () => { cat = null; render(true); }, "ghost");
      if (cat.busy) return h("div", { class: "cat" }, note("正在向「" + pv.name + "」要模型列表…"));
      if (cat.error) return h("div", { class: "cat" }, note(cat.error, "warn"), close);
      const have = new Set((md.profiles || []).filter((p) => p.upstream === pv.id).map((p) => p.model));
      const q = h("input", { class: "cat-q", type: "search", placeholder: "在 " + cat.rows.length + " 个模型里搜索（例如 glm、vision、uncensored）", value: cat.q });
      const list = h("div", { class: "cat-list" });
      const fill = () => {
        const words = cat.q.toLowerCase().split(/\s+/).filter(Boolean);
        const rows = cat.rows.filter((r) => words.every((w) => (r.id + " " + r.name + (r.vision ? " vision 看图" : "")).toLowerCase().includes(w))).slice(0, 150);
        list.replaceChildren(...rows.map((r) => {
          const added = have.has(r.id);
          const b = btn(added ? "已添加" : "添加", () => addFromCatalog(pv, r, b), added ? "ghost" : "");
          b.disabled = added;
          return h("div", { class: "cat-row" },
            h("div", { class: "cl" },
              h("div", { class: "ct" }, h("span", { text: r.name }), r.vision ? h("span", { class: "chip", text: "看图" }) : null,
                r.effort ? h("span", { class: "chip", text: "强度" }) : null, r.uncensored ? h("span", { class: "ubadge", text: "U" }) : null),
              h("div", { class: "cd", text: r.id + (capsText(r) ? " · " + capsText(r) : "") })), b);
        }));
        if (!rows.length) list.append(note("没有匹配的模型"));
      };
      q.addEventListener("input", () => { cat.q = q.value; fill(); });
      fill();
      return h("div", { class: "cat" }, q, list, close);
    }

    function providerEl(pv) {
      const chips = [h("span", { class: "chip", text: pv.host || "—" })];
      if (pv.protocol === "anthropic") chips.push(h("span", { class: "chip", text: "Anthropic 原生接口", title: "请求按 Anthropic 格式原样转发：思考、缓存都是原生的" }));
      if (pv.source === "env") chips.push(h("span", { class: "chip ok", text: "key 在 endpoint.env 里" }));
      else chips.push(h("span", { class: "chip " + (pv.has_key ? "ok" : "warn"), text: pv.has_key ? "已填 key" : "还没填 key" }));
      const kids = [h("div", { class: "prov-h" }, h("span", { class: "prov-n", text: pv.name }), ...chips)];
      if (pv.note) kids.push(note(pv.note));
      if (pv.problem) kids.push(note("地址有问题：" + pv.problem, "warn"));
      if (pv.editable) {
        const inp = h("input", { type: "password", autocomplete: "off", spellcheck: "false", "aria-label": pv.name + " 的 API key",
          placeholder: pv.has_key ? "粘贴新的 key 会替换现在的" : "粘贴 " + pv.name + " 的 API key" });
        inp.value = drafts[pv.id] || "";
        inp.addEventListener("input", () => { drafts[pv.id] = inp.value; });
        const save = btn("保存 key", () => saveKey(pv, inp, save));
        inp.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); saveKey(pv, inp, save); } });
        kids.push(h("div", { class: "key-row" }, inp, save, pv.has_key ? btn("删除 key", () => clearKey(pv), "ghost danger-text") : null));
      }
      const test = btn("测试连接", () => testProvider(pv, test), "ghost");
      const acts = [test, btn("从服务商拉取模型…", () => fetchCatalog(pv), "ghost")];
      if (pv.editable && !(pv.used_by || []).length) {
        acts.push(btn("删除服务商", async () => {
          if (await CF.confirm({ title: "删除服务商「" + pv.name + "」？", text: "连同它的 key 一起删除。", ok: "删除", danger: true }))
            modelsPost("provider_remove", { id: pv.id }, "已删除");
        }, "ghost danger-text"));
      }
      kids.push(h("div", { class: "set-actions" }, ...acts));
      const c = catalogEl(pv);
      if (c) kids.push(c);
      return h("div", { class: "prov" }, ...kids);
    }

    function modelEl(p, def, vision) {
      const chips = [];
      if (p.uncensored) chips.push(h("span", { class: "ubadge", text: "U" }));
      if (p.vision) chips.push(h("span", { class: "chip", text: p.id === vision ? "看图模型" : "看图" }));
      if (p.effort && p.effort.length) chips.push(h("span", { class: "chip", text: "强度 " + p.effort.map(CF.effortLabel).join("/") }));
      if (p.tools === "off") chips.push(h("span", { class: "chip", text: "工具关闭" }));
      if (p.ready === false) chips.push(h("span", { class: "chip warn", text: "还没填 key" }));
      if (p.id === def) chips.push(h("span", { class: "chip", text: "默认" }));
      const del = btn("删除", async () => {
        if (await CF.confirm({ title: "从模型菜单里删掉「" + p.name + "」？", text: "只删这条设置；服务商和 key 不动，以后可以再添加。", ok: "删除", danger: true }))
          modelsPost("profile_remove", { id: p.id }, "已删除");
      }, "ghost danger-text");
      del.disabled = (md.profiles || []).length <= 1 || p.legacy;
      return h("div", { class: "mdl" },
        h("div", { class: "mdl-h" }, h("span", { class: "mdl-n", text: p.name }), ...chips, h("span", { class: "sp" }), del),
        h("div", { class: "set-d", text: [p.provider_name || p.upstream, p.model, capsText(p)].filter(Boolean).join(" · ") }));
    }

    function addProviderForm() {
      const name = h("input", { placeholder: "名称，例如 OpenRouter", "aria-label": "服务商名称" });
      const id = h("input", { placeholder: "ID（小写英文），例如 openrouter", "aria-label": "服务商 ID" });
      const url = h("input", { class: "full", placeholder: "OpenAI 兼容接口地址，例如 https://openrouter.ai/api/v1", "aria-label": "接口地址" });
      name.addEventListener("input", () => { if (!id.dataset.touched) id.value = name.value.toLowerCase().replace(/[^a-z0-9_-]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 32); });
      id.addEventListener("input", () => { id.dataset.touched = "1"; });
      let proto = "openai";
      const protoSel = select([["openai", "OpenAI 兼容接口（大多数服务商）"], ["anthropic", "Anthropic 原生接口（/messages，原样转发）"]], proto,
        (v) => { proto = v; url.placeholder = v === "anthropic" ? "Anthropic 兼容接口地址，例如 https://api.deepseek.com/anthropic" : "OpenAI 兼容接口地址，例如 https://openrouter.ai/api/v1"; },
        "接口格式");
      protoSel.classList.add("full");
      const go = btn("添加", async () => {
        const r = await modelsPost("provider", { id: id.value.trim(), name: name.value.trim(), base_url: url.value.trim(), protocol: proto }, "已添加服务商，接着填 key、拉取模型");
        if (r) { addOpen = ""; render(true); }
      });
      return h("div", { class: "add-form" }, name, id, protoSel, url, h("div", { class: "set-actions full" }, go, btn("取消", () => { addOpen = ""; render(true); }, "ghost")));
    }

    function addModelForm() {
      const provs = (md.providers || []);
      const up = select(provs.map((x) => [x.id, x.name]), provs[0] ? provs[0].id : "", () => {}, "服务商");
      const model = h("input", { placeholder: "服务商那边的模型 ID，例如 z-ai/glm-5.3-flash-uncensored", "aria-label": "模型 ID", class: "full" });
      const name = h("input", { placeholder: "显示名（可不填）", "aria-label": "显示名" });
      const box = (label) => { const c = h("input", { type: "checkbox" }); return [c, h("label", { class: "set-inline" }, c, h("span", { text: label }))]; };
      const [vis, visL] = box("能看图"), [eff, effL] = box("能调思考强度"), [unc, uncL] = box("Uncensored");
      const go = btn("添加", async () => {
        const taken = new Set((md.profiles || []).map((p) => p.id));
        const fields = { name: name.value.trim() || model.value.trim(), upstream: up.value, model: model.value.trim(), vision: vis.checked,
          uncensored: unc.checked, tools: "on", effort: eff.checked ? CF.EFFORTS.slice() : [] };
        const r = await modelsPost("profile", { id: slug(model.value.trim() || "model", taken), create: true, fields }, "已添加");
        if (r) { addOpen = ""; render(true); }
      });
      return h("div", { class: "add-form" }, up, name, model, h("div", { class: "set-inline full" }, visL, effL, uncL),
        h("div", { class: "set-actions full" }, go, btn("取消", () => { addOpen = ""; render(true); }, "ghost")));
    }

    function modelSecs() {
      if (!md) {
        return [sec("models", "模型", mdProblem ? note("读不到模型设置：" + mdProblem, "warn") : note("正在读取…"),
          mdProblem ? btn("重试", () => { mdProblem = ""; render(true); loadModels(); }) : null)];
      }
      const profs = md.profiles || [];
      const visionable = profs.filter((p) => p.vision);
      const visSel = select([["", "不用（图片会被省略）"]].concat(visionable.map((p) => [p.id, p.name])), md.vision || "",
        (v) => modelsPost("options", { vision: v }, v ? "有新图片的那一轮会交给「" + visionable.find((p) => p.id === v).name + "」看" : "不再自动换模型看图"), "看图模型");
      const effSel = select(CF.EFFORTS.map((e) => [e, CF.effortLabel(e) + (e === "medium" ? "（推荐）" : "")]), md.default_effort || "medium",
        async (v) => { const r = await modelsPost("options", { default_effort: v }, "新对话的思考强度：" + CF.effortLabel(v)); if (r && ctx.setEffort) ctx.setEffort(v); }, "新对话的思考强度");
      const gw = md.gateway;
      const gwNote = gw === "ok" ? null : h("div", {},
        note(gw === "gateway_old" ? "运行中的本地网关是旧版本：测试连接、拉取模型列表要用新版本。重启网关后就好（不影响对话记录；正在进行的回复会中断）。"
          : "本地网关没在运行：测试连接和拉取模型列表要用到它。", "warn"),
        h("div", { class: "set-actions" }, btn(gw === "gateway_old" ? "重启网关" : "启动网关", async (e) => {
          const b = e.currentTarget;
          b.disabled = true;
          try {
            const r = gw === "gateway_old" && ctx.restartGateway ? await ctx.restartGateway() : await ctx.ensureGateway();
            CF.toast(r && r.up ? "网关在运行" : "网关没有起来：" + ((r && r.error) || "未知原因"));
          } catch (err) { CF.toast(err.message || "失败"); }
          loadModels();
        })));
      const hasAnon = (md.providers || []).some((x) => x.preset === "anonrouter" || x.id === "anonrouter");
      const hasDs = (md.providers || []).some((x) => x.preset === "deepseek" || x.id === "deepseek");
      const adders = h("div", { class: "set-actions" },
        hasAnon ? null : btn("添加 AnonRouter（含 GLM-5.3 Flash Uncensored 和看图用的 Qwen3-VL）", () => modelsPost("provider", { preset: "anonrouter", with_glm: true }, "已添加 AnonRouter、GLM 和 Qwen3-VL：接着在下面填 key")),
        hasDs ? null : btn("添加 DeepSeek 官方（原生接口，含 V4.1 Flash）", () => modelsPost("provider", { preset: "deepseek", with_model: true }, "已添加 DeepSeek 官方和 V4.1 Flash：接着在下面填 key"), "ghost"),
        btn("添加其他服务商…", () => { addOpen = addOpen === "provider" ? "" : "provider"; render(true); }, "ghost"),
        btn("手动添加模型…", () => { addOpen = addOpen === "model" ? "" : "model"; render(true); }, "ghost"));
      return [
        sec("models", "模型",
          gwNote,
          row("看图模型", "对话照常用你选的模型；某一轮出现新图片（你贴的图、截图）时，这一轮改由它来看，回答下面会标出来，之后自动换回来。只带最近 3 张图，省用量。", visSel),
          row("新对话的思考强度", "每个对话可以在输入框旁边单独改；模型不支持的档位会变灰。", effSel),
          h("div", { class: "set-t rule-h", text: "模型菜单里的模型" }),
          h("div", { class: "mdl-list" }, profs.map((p) => modelEl(p, md.default, md.vision))),
          (md.problems || []).map((t) => note("配置有问题：" + t, "warn"))),
        sec("providers", "服务商和 API key",
          h("div", { class: "prov-list" }, (md.providers || []).map(providerEl)),
          adders,
          addOpen === "provider" ? addProviderForm() : null,
          addOpen === "model" ? addModelForm() : null,
          note("key 只写不读：保存后这个界面再也看不到它，只显示「已填 / 还没填」。它存在 " + (md.keys_dir || "cc-free 配置目录的 keys 文件夹")
            + "，只有本地网关会读，并且只发给它自己的服务商；改了服务商地址（换了域名）key 会被删掉。endpoint.env 里的服务商，key 还在那个文件里改。"
            + "引擎和模型都读不到这些文件。")),
      ];
    }

    /* ---- G8: connectors (GitHub ...). The token is write-only like the API keys: typed here, saved to the keys folder, never
     * shown again; the engine gets it only through cc-free's own header helper. ---- */
    async function loadConn() {
      try { cn = (await CF.api.get("/api/connectors")).connectors; cnProblem = ""; }
      catch (e) { cnProblem = e.message || "读取失败"; }
      render(true);
    }
    async function connPost(what, body, okText) {
      try {
        const r = await CF.api.post("/api/connectors/" + what, body);
        cn = r.connectors;
        if (what !== "options" || body.mode) delete cnTest[body.id];
        if (okText) CF.toast(okText);
        if (ctx.refresh) await ctx.refresh();
        render(true);
        return r;
      } catch (e) {
        CF.toast(e.message || "保存失败");
        render(true);
        return null;
      }
    }
    async function saveToken(c, input, b) {
      const v = (input.value || "").trim();
      if (!v) { CF.toast("先把令牌粘贴进框里"); return; }
      b.disabled = true;
      delete drafts["conn:" + c.id];
      input.value = "";
      const r = await connPost("token", { id: c.id, token: v }, null);
      b.disabled = false;
      if (r) {
        CF.toast("已保存 " + c.name + " 令牌（这里不会再显示它）· 正在测试连接…");
        testConn(c);
      }
    }
    async function testConn(c) {
      cnTest[c.id] = { busy: true };
      render(true);
      try { cnTest[c.id] = await CF.api.post("/api/connectors/test", { id: c.id }); }
      catch (e) { cnTest[c.id] = { ok: false, error: e.message || "测试失败" }; }
      render(true);
    }
    const PAT_STEPS = [
      "在 GitHub 网页右上角头像 → Settings → Developer settings → Personal access tokens → Fine-grained tokens，点 Generate new token（或直接点下面的链接）。",
      "Token name 随便起（例如 cc-free）；Expiration 选 30 或 90 天，到期再换一个。",
      "Repository access：选 Only select repositories，只勾你想让它看的仓库（想让它看全部就选 All repositories）。",
      "Permissions → Repository permissions：只读用法给 Contents、Issues、Pull requests 选 Read-only（Metadata 会自动带上只读）；想看 CI 再给 Actions 选 Read-only。",
      "以后想让它建 issue、发评论，再把 Issues 改成 Read and write；推送文件、合并 PR 要 Contents、Pull requests 的 Read and write——同时把这里切到「读写」。",
      "点 Generate token，复制那串以 github_pat_ 开头的令牌，粘到上面的框里保存。不要发到任何对话里。",
    ];
    function connEl(c) {
      if (c.local) {                                   // G9: computer control - nothing to fill in, only what it does
        return h("div", { class: "prov" },
          h("div", { class: "prov-h" }, CF.iconEl("monitor"), h("span", { class: "prov-n", text: c.name }),
            h("span", { class: "chip " + (c.ready ? "ok" : "warn"), text: c.ready ? "可用" : (c.why ? c.why.split("（")[0] : "这台电脑上用不了") }), h("span", { class: "chip", text: "默认关闭" })),
          c.why ? note(c.why + "。", "warn") : null,
          ...(c.notes ? c.notes.map((t) => note(t)) : [
          note("让助手看屏幕、用鼠标和键盘操作别的应用（cc-free 自己的小服务器，只在本机运行）。在输入框的「+」里按对话打开，每次打开都会先问你。"),
          note("安全：点击、打字和按键只进你在卡片上授权过的应用；终端、注册表编辑器、任务管理器和 cc-free 自己的窗口永远不能授权；"
            + "标准的密码框里不会打字。「自动」模式下截图和授权过的操作直接执行，「手动」模式每一步都问。"),
          note("停止：屏幕顶部有红条时就在操控中。按 Ctrl+Alt+Q，或把鼠标推到屏幕左上角，会立刻停下并在这个对话里关掉电脑操控。"),
          note("截图会发给看图模型（设置 → 模型），所以操控期间别在屏幕上留敏感内容。")]));
      }
      const t = cnTest[c.id];
      const chips = [h("span", { class: "chip " + (c.has_token ? "ok" : "warn"), text: c.has_token ? "已填令牌" : "还没填令牌" })];
      if (c.has_token && t && !t.busy) chips.push(h("span", { class: "chip " + (t.ok ? "ok" : "err"), text: t.ok ? "已连接" + (t.login ? " · " + t.login : "") : "出错" }));
      else if (c.has_token && !t) chips.push(h("span", { class: "chip", text: "未测试" }));
      chips.push(h("span", { class: "chip", text: c.mode === "readwrite" ? "读写" : "只读" }));
      const kids = [h("div", { class: "prov-h" }, CF.iconEl("plug"), h("span", { class: "prov-n", text: c.name }), ...chips)];
      kids.push(note("让模型查看你的仓库、文件、issue 和 PR（通过 GitHub 官方的 MCP 服务器 " + (c.host || "api.githubcopilot.com") + "）。在输入框左边的「+」里按对话打开或关闭。"));
      if (t && t.busy) kids.push(note("正在测试连接…"));
      else if (t && !t.ok) kids.push(note("测试连接：" + (t.error || "失败") + (t.status === 401 || t.status === 403 ? "。检查令牌有没有过期、有没有给要用的仓库授权。" : ""), "warn"));
      else if (t && t.ok) kids.push(note("测试连接成功：能用 " + t.tools + " 个工具" + (t.login ? "，账号 " + t.login : "") + "。"));
      const did = "conn:" + c.id;
      const inp = h("input", { type: "password", autocomplete: "off", spellcheck: "false", "aria-label": c.name + " 令牌",
        placeholder: c.has_token ? "粘贴新的令牌会替换现在的" : "粘贴 " + c.name + " 令牌（github_pat_…）" });
      inp.value = drafts[did] || "";
      inp.addEventListener("input", () => { drafts[did] = inp.value; });
      const save = btn("保存令牌", () => saveToken(c, inp, save));
      inp.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); saveToken(c, inp, save); } });
      kids.push(h("div", { class: "key-row" }, inp, save, c.has_token ? btn("删除令牌", async () => {
        if (await CF.confirm({ title: "删除 " + c.name + " 令牌？", text: "删除后所有对话里的 " + c.name + " 连接器都会关掉，直到你重新填一个。", ok: "删除", danger: true }))
          connPost("token", { id: c.id, token: "" }, "已删除");
      }, "ghost danger-text") : null));
      kids.push(row("权限", c.mode === "readwrite"
        ? "读写：查看类操作照常；新建 issue、评论、推送文件、合并 PR、删除等改动，每次都先问你（「自动」和「跳过权限确认」模式下也一样）。令牌本身也要有写权限。"
        : "只读（推荐）：用 GitHub 的只读服务器，模型只能查看，改不了任何东西。",
        seg([["readonly", "只读（推荐）"], ["readwrite", "读写"]], c.mode, (v) => connPost("options", { id: c.id, mode: v },
          v === "readwrite" ? "已切到读写 · 改动前都会先问你" : "已切到只读"))));
      const sets = h("div", { class: "tsets" });
      (c.all_toolsets || []).forEach((ts) => {
        const cb = h("input", { type: "checkbox" });
        cb.checked = (c.toolsets || []).includes(ts.id);
        cb.addEventListener("change", () => {
          const now = Array.from(sets.querySelectorAll("input")).map((x, i) => x.checked ? c.all_toolsets[i].id : null).filter(Boolean);
          if (!now.length) { cb.checked = true; CF.toast("至少留一组"); return; }
          connPost("options", { id: c.id, toolsets: now }, null);
        });
        sets.append(h("label", { class: "tset" }, cb, h("span", { text: ts.label })));
      });
      kids.push(row("工具", "只给模型需要的几组，工具越少它越不容易用错。改了立即生效。", sets));
      kids.push(row("新对话默认打开", "关掉的话，要在输入框的「+」里手动打开。",
        seg([["on", "打开"], ["off", "关闭"]], c.default_on ? "on" : "off", (v) => connPost("options", { id: c.id, default_on: v === "on" }, null))));
      const test = btn("测试连接", () => testConn(c), "ghost");
      test.disabled = !c.has_token || !!(t && t.busy);
      kids.push(h("div", { class: "set-actions" }, test));
      const howto = h("details", { class: "howto" }, h("summary", { text: "怎么建一个 GitHub 令牌（细粒度，最小权限）" }),
        h("ol", {}, PAT_STEPS.map((s) => h("li", { text: s }))),
        h("p", {}, h("a", { href: c.token_url, target: "_blank", rel: "noopener noreferrer", text: "打开 GitHub 的新建令牌页面 ↗" })));
      if (!c.has_token) howto.open = true;
      kids.push(howto);
      return h("div", { class: "prov" }, ...kids);
    }
    function connSec() {
      if (!cn) return sec("connectors", "连接器", cnProblem ? note("读不到连接器设置：" + cnProblem, "warn") : note("正在读取…"));
      return sec("connectors", "连接器",
        h("div", { class: "prov-list" }, cn.map(connEl)),
        note("令牌只写不读：保存后这里再也看不到它，只显示「已填 / 还没填」。它存在 cc-free 配置目录的 keys 文件夹里，"
          + "引擎每次连接时由 cc-free 自己的小脚本读出来放进请求头，不进配置文件、命令行和日志；模型读不到这个文件夹。"
          + "cc-free 只用自己的连接器设置，不读你项目里的 .mcp.json，也不碰你原来 Claude / VS Code 的 MCP 配置。"));
    }

    /* ---- the memory helper: after each turn a cheap API model (deepseek flash by default) picks out what is worth
     * remembering and writes it to the engine's own memory folder; every so often it tidies the folder. Every write is
     * backed up first, so each line of the log can be undone. ---- */
    let mem = null, memProblem = "", memView = null, memPoll = 0;
    async function loadMem() {
      try { mem = await CF.api.get("/api/memory"); memProblem = ""; }
      catch (e) { memProblem = e.message || "读取失败"; }
      render(true);
      clearTimeout(memPoll);
      if (mem && (mem.busy || mem.queued) && dlg.el.isConnected) memPoll = setTimeout(loadMem, 2000);
    }
    dlg.done.then(() => clearTimeout(memPoll));
    async function memPost(what, body, okText) {
      try {
        const r = await CF.api.post("/api/memory/" + what, body);
        if (r && r.ok === false) CF.toast(r.error || "没有成功");
        else if (okText) CF.toast(okText);
      } catch (e) { CF.toast(e.message || "失败"); }
      loadMem();
    }
    async function memOpen(dir, n) {
      if (memView && memView.dir === dir && memView.file === n.file) { memView = null; render(true); return; }
      memView = { dir, file: n.file, busy: true };
      render(true);
      try { Object.assign(memView, await CF.api.get("/api/memory/note?dir=" + encodeURIComponent(dir) + "&file=" + encodeURIComponent(n.file)), { busy: false }); }
      catch (e) { memView = { dir, file: n.file, error: e.message || "读不到" }; }
      render(true);
    }
    const MEM_TYPE = { user: "关于你", feedback: "做事方式", project: "项目", reference: "资料" };
    const MEM_OP = { extract: "记住", consolidate: "整理", delete: "删除", undo: "撤销" };
    const projOf = (dir) => String(dir || "").replace(/[\\/]+memory[\\/]*$/i, "").split(/[\\/]/).pop();
    function memNoteEl(f, n) {
      const open = memView && memView.dir === f.dir && memView.file === n.file;
      const del = btn("删除", async () => {
        if (await CF.confirm({ title: "删除记忆「" + (n.name || n.file) + "」？", text: "删除前会自动备份，可以在下面的「最近的操作」里撤销。", ok: "删除", danger: true }))
          memPost("delete", { dir: f.dir, file: n.file }, "已删除");
      }, "ghost danger-text");
      const kids = [h("div", { class: "mdl-h" },
        h("span", { class: "mdl-n", text: n.name || n.file }),
        n.type ? h("span", { class: "chip", text: MEM_TYPE[n.type] || n.type }) : null,
        h("span", { class: "sp" }), btn(open ? "收起" : "查看", () => memOpen(f.dir, n), "ghost"), del)];
      if (n.description) kids.push(h("div", { class: "set-d", text: n.description }));
      if (open) {
        if (memView.busy) kids.push(note("正在读取…"));
        else if (memView.error) kids.push(note(memView.error, "warn"));
        else kids.push(h("pre", { class: "eg-pre mem-pre", text: memView.text || "" }));
      }
      return h("div", { class: "mdl" }, ...kids);
    }
    function memLogEl(e) {
      const what = MEM_OP[e.op] || e.op;
      let text;
      if (e.error) text = what + "没有完成：" + e.error;
      else if (e.op === "extract") text = e.titles && e.titles.length ? "记住了：" + e.titles.join("；") : e.bad_answer ? "模型的回答看不懂，这一轮没记" : "这一轮没有要记的";
      else if (e.op === "consolidate") text = (e.files && e.files.length) || (e.deleted && e.deleted.length)
        ? "整理：改写 " + (e.files || []).length + " 条，合并/删掉 " + (e.deleted || []).length + " 条" : "整理：没有要改的";
      else if (e.op === "delete") text = "删除了：" + (e.files || []).join("、");
      else if (e.op === "undo") text = "撤销了一次改动";
      else text = what;
      const nref = Array.isArray(e.refused) ? e.refused.length : Number(e.refused) || 0;
      if (nref) text += "（没写 " + nref + " 条：像密钥或格式不对）";
      const tok = e.tokens_in != null ? CF.fullTime(e.t) + " · " + e.tokens_in + " + " + (e.out || 0) + " tokens" : CF.fullTime(e.t);
      const undo = e.backup ? btn("撤销", async () => {
        if (await CF.confirm({ title: "撤销这次" + what + "？", text: "「" + projOf(e.dir) + "」的记忆文件夹会回到这次" + what + "之前的样子；在它之后的改动也会一起退回。撤销本身也会备份，可以再撤销回来。", ok: "撤销" }))
          memPost("undo", { backup: e.backup }, "已撤销");
      }, "ghost") : null;
      return h("div", { class: "rule" },
        h("div", { class: "rule-l" }, h("div", { class: "rule-t" + (e.error ? " warn-text" : ""), text: text }),
          h("div", { class: "rule-d", text: projOf(e.dir) + " · " + tok })), undo);
    }
    function memSec() {
      if (!mem) return sec("memory", "记忆", memProblem ? note("读不到记忆设置：" + memProblem, "warn") : note("正在读取…"),
        memProblem ? btn("重试", () => { memProblem = ""; render(true); loadMem(); }) : null);
      const s = mem.settings || {};
      const profs = mem.profiles || [];
      const used = profs.find((p) => p.id === s.profile_used);
      const out = [
        note("每轮对话结束后，cc-free 让一个便宜的模型看一眼这一轮，把值得长期记住的事（你的偏好、项目情况、你纠正过的做法）写进引擎的记忆文件夹；"
          + "新对话开始时引擎会读这些记忆。不需要你说「记住」。无痕对话从来不读。"),
        row("自动记忆", "关掉后只在你明确让模型「记住」时才记。", seg([["on", "打开"], ["off", "关闭"]], s.enabled ? "on" : "off",
          (v) => memPost("settings", { enabled: v === "on" }, v === "on" ? "已打开自动记忆" : "已关闭自动记忆"))),
        row("用哪个模型", "每轮一次请求，只带这一轮的文字和现有记忆的目录（几千 token），不带引擎的长提示词。",
          select([["", "默认模型（" + (used ? used.name : s.profile_used || "—") + "）"]].concat(profs.map((p) => [p.id, p.name])), s.profile || "",
            (v) => memPost("settings", { profile: v || null }, null), "记忆用的模型")),
        row("自动整理", "新记住这么多条后，合并重复的、改掉过时的。0 = 只在你点「立即整理」时整理。",
          select([[0, "不自动"], [10, "每 10 条"], [15, "每 15 条"], [30, "每 30 条"], [60, "每 60 条"]].map(([v, t]) => [String(v), t]),
            String(s.consolidate_every != null ? s.consolidate_every : 15), (v) => memPost("settings", { consolidate_every: Number(v) }, null), "自动整理频率")),
      ];
      if (mem.busy) out.push(note("正在" + (MEM_OP[mem.busy.kind] || "处理") + "…" + (mem.queued ? "（还有 " + mem.queued + " 件排着）" : "")));
      const folders = mem.folders || [];
      if (!folders.length) out.push(note("还没有记忆。"));
      folders.forEach((f) => {
        out.push(h("div", { class: "rule-grp" },
          h("div", { class: "rule-cwd" }, CF.iconEl("folder"), h("span", { text: f.project + " · " + f.notes.length + " 条" }), h("span", { class: "sp" }),
            btn("立即整理", () => memPost("consolidate", { dir: f.dir }, "已开始整理「" + f.project + "」"), "ghost")),
          h("div", { class: "mdl-list" }, f.notes.map((n) => memNoteEl(f, n)))));
      });
      const log = mem.log || [];
      if (log.length) {
        out.push(h("div", { class: "set-t rule-h", text: "最近的操作" }));
        out.push(h("div", {}, log.slice(0, 15).map(memLogEl)));
      }
      out.push(h("div", { class: "set-actions" }, btn("刷新", () => loadMem(), "ghost")));
      out.push(note("记忆是 cc-free 配置目录下 projects\\<项目>\\memory 里的 .md 文件，只在这台电脑上。像密钥的内容不会被写进去。每次改动前都会备份（保留最近 30 次）。"));
      return sec("memory", "记忆", ...out);
    }

    async function loadPerm() {
      try { perm = await CF.api.get("/api/permissions"); permProblem = ""; }
      catch (e) { permProblem = e.message || "读取失败"; }
      render(true);
    }

    /* ---- permissions: the default mode of new conversations, the remembered "总是允许" rules ---- */
    async function setDefaultMode(id, sel) {
      sel.disabled = true;
      try {
        const r = await CF.api.postRetry("/api/permissions/default", { mode: id });
        ctx.setMode(r.default_mode);
        if (perm) perm.default_mode = r.default_mode;
        CF.toast("新对话默认用「" + CF.modeLabel(r.default_mode) + "」模式");
        if (ctx.refresh) ctx.refresh();
      } catch (e) {
        CF.toast(e.message || "保存失败");
        if (perm) sel.value = perm.default_mode;
      }
      sel.disabled = false;
    }

    async function removeRule(cwd, r, b) {
      b.disabled = true;
      try {
        const res = await CF.api.postRetry("/api/permissions/remove", { cwd, rule: r.rule });
        CF.toast(res.removed ? "已删除：以后遇到它会重新问你（打开着的对话会自动重启引擎让它生效）" : "这条规则已经不在了");
      } catch (e) {
        CF.toast(e.message || "删除失败");
        b.disabled = false;
        return;
      }
      loadPerm();
    }

    function ruleEl(cwd, r) {
      const del = btn("删除", () => removeRule(cwd, r, del), "ghost danger-text");
      return h("div", { class: "rule" },
        h("div", { class: "rule-l" },
          h("div", { class: "rule-t", text: r.label || r.rule }),
          h("code", { text: r.rule }),
          r.added ? h("div", { class: "rule-d", text: "添加于 " + CF.fullTime(r.added) }) : null),
        del);
    }

    function permSec() {
      const ids = Object.keys(ctx.modes).filter((id) => id !== "skip");
      const cur = (perm && perm.default_mode) || ctx.defaults().mode;
      const sel = select(ids.map((id) => [id, ctx.modes[id].label]), cur, (v) => setDefaultMode(v, sel), "新对话的默认模式");
      const out = [row("新对话的默认模式", "新开的对话一开始用哪种权限模式；开始之后随时可以在输入框里改（Shift+Tab）。「跳过权限确认」只能在对话里单独打开。", sel)];
      if (!perm) {
        out.push(permProblem ? note("读不到权限规则：" + permProblem, "warn") : note("正在读取…"));
        if (permProblem) out.push(btn("重试", () => { permProblem = ""; render(true); loadPerm(); }));
        return sec("perm", "权限", ...out);
      }
      if (perm.problem) out.push(note("规则文件读不了（" + perm.problem + "），现在按没有规则处理；之后的改动会重写这个文件。", "warn"));
      const groups = (perm.projects || []).filter((p) => p.rules && p.rules.length).map((p) => ({ cwd: p.cwd, rules: p.rules }));
      if (perm.global && perm.global.length) groups.push({ cwd: null, rules: perm.global });
      out.push(h("div", { class: "set-t rule-h", text: "总是允许的规则" }));
      if (!groups.length) out.push(note("还没有。在询问卡片上点「总是允许 …」，规则就会记在这里；以后在同一个项目里遇到同类操作不再问你。"));
      groups.forEach((g) => out.push(h("div", { class: "rule-grp" },
        h("div", { class: "rule-cwd" }, CF.iconEl(g.cwd ? "folder" : "globe"), h("span", { text: g.cwd || "所有项目" })),
        g.rules.map((r) => ruleEl(g.cwd, r)))));
      out.push(note("这些规则只由 cc-free 使用，存在 " + perm.file + "，不会写进项目文件夹，你的 VS Code 和桌面版 Claude 都看不到。"
        + "读写密钥文件和不可逆的破坏，在任何模式下都不会被规则放行。删除规则后，打开着的对话会自动重启引擎让它生效（对话接着原来的）。"));
      return sec("perm", "权限", ...out);
    }

    /* ---- DESIGN 9t: the auto-mode judge. In 自动, what the rules can not call routine goes to a model first (a fast
     * yes / no, a careful second look only for a no); a card only when it keeps saying no or does not answer. ---- */
    let judge = null, judgeProblem = "";
    async function loadJudge() {
      try { judge = await CF.api.get("/api/autojudge"); judgeProblem = ""; }
      catch (e) { judgeProblem = e.message || "读取失败"; }
      render(true);
    }
    async function judgePost(body, okText) {
      try { await CF.api.post("/api/autojudge/settings", body); if (okText) CF.toast(okText); }
      catch (e) { CF.toast(e.message || "失败"); }
      loadJudge();
    }
    const JUDGE_DEC = { allow: "放行", block: "拦下", none: "没判出来" };
    function judgeSec() {
      if (!judge) return sec("judge", "自动模式", judgeProblem ? note("读不到自动判断的设置：" + judgeProblem, "warn") : note("正在读取…"),
        judgeProblem ? btn("重试", () => { judgeProblem = ""; render(true); loadJudge(); }) : null);
      const s = judge.settings || {}, t = judge.today || {};
      const profs = judge.profiles || [];
      const used = profs.find((p) => p.id === s.profile_used);
      const out = [
        note("自动模式下，例行的操作直接做，危险的直接拒绝；拿不准的（上网、装依赖、读项目外的文件、推送、不认识的命令）先让一个模型按你说过的话判断："
          + "符合你的意图就直接做，不符合就把理由告诉模型让它换个做法。同一轮连续拦 3 次、或累计拦 20 次，才弹卡片问你。"
          + "判断时只看你的消息和要做的操作，不看网页和文件的内容，像密钥的字符串会先抹掉。连接器的写操作和电脑操控照样问你。"),
        row("自动判断", "关掉后，拿不准的操作像以前一样弹卡片问你。", seg([["on", "打开"], ["off", "关闭"]], s.enabled ? "on" : "off",
          (v) => judgePost({ enabled: v === "on" }, v === "on" ? "已打开自动判断" : "已关闭自动判断"))),
        row("用哪个模型", "只在拿不准时调用：快速判一次约 1–3 千 token 输入、几个输出 token；判成拦才再细看一次。",
          select([["", "默认模型（" + (used ? used.name : s.profile_used || "—") + "）"]].concat(profs.map((p) => [p.id, p.name])), s.profile || "",
            (v) => judgePost({ profile: v || null }, null), "自动判断用的模型")),
        note("今天：调用模型 " + (t.calls || 0) + " 次 · 放行 " + (t.allow || 0) + " · 拦下 " + (t.block || 0) + " · 没判出来 " + (t.fail || 0)
          + " · " + CF.fmtNum(t.tokens_in || 0) + " + " + CF.fmtNum(t.tokens_out || 0) + " tokens"),
      ];
      if (judge.active === false) out.push(note("这次启动关掉了自动判断（测试配置）。", "warn"));
      const log = (judge.log || []).slice(0, 12);
      if (log.length) {
        out.push(h("div", { class: "set-t rule-h", text: "最近的判断" }));
        log.forEach((e) => out.push(h("div", { class: "rule" },
          h("div", { class: "rule-l" },
            h("div", { class: "rule-t", text: (JUDGE_DEC[e.decision] || e.decision) + " · " + e.action }),
            h("div", { class: "rule-d", text: CF.fullTime(e.t) + (e.cached ? " · 沿用之前的判断" : e.stage === 2 ? " · 细看过" : "")
              + (e.reason ? " · " + e.reason : "") })))));
      }
      return sec("judge", "自动模式", ...out);
    }

    /* ---- DESIGN 9u: experience. The seed pack and the per-model notes go into every engine's system prompt; rules learned
     * from the user's corrections become active after they come up twice or when adopted here; with each message the
     * memory notes and rules that fit it are delivered; before a turn ends, the finish check asks for a test once. ---- */
    let exp = null, expProblem = "", expPoll = 0, expSeed = false, expEdit = null, expAdd = false;
    async function loadExp() {
      try { exp = await CF.api.get("/api/experience"); expProblem = ""; }
      catch (e) { expProblem = e.message || "读取失败"; }
      render(true);
      clearTimeout(expPoll);
      if (exp && (exp.busy || exp.queued) && dlg.el.isConnected) expPoll = setTimeout(loadExp, 2000);
    }
    dlg.done.then(() => clearTimeout(expPoll));
    async function expPost(what, body, okText) {
      let r = null;
      try {
        r = await CF.api.post("/api/experience/" + what, body);
        if (r && r.ok === false) CF.toast(r.error || "没有成功");
        else if (okText) CF.toast(okText);
      } catch (e) { CF.toast(e.message || "失败"); }
      await loadExp();
      return r;
    }
    const EXP_SRC = { learned: "从纠正里学到", user: "你加的", import: "导入的" };
    const EXP_ST = { active: "生效", candidate: "候选", off: "已关" };
    const splitKw = (v) => String(v || "").split(/[,，、;；\n]+/).map((x) => x.trim()).filter(Boolean);
    function expWhen(r) {
      const w = r.when || {};
      const bits = [];
      if ((w.keywords || []).length) bits.push("提到 " + w.keywords.join("、"));
      if ((w.tools || []).length) bits.push("用 " + w.tools.join("、"));
      if ((w.paths || []).length) bits.push("碰到 " + w.paths.join("、"));
      return bits.length ? bits.join(" 或 ") + " 时" : "每次都带";
    }
    function expRuleEl(r) {
      if (expEdit && expEdit.id === r.id) {
        const doEl = h("textarea", { rows: "3", class: "full", "aria-label": "经验内容", value: expEdit.do });
        doEl.value = expEdit.do;
        doEl.addEventListener("input", () => { expEdit.do = doEl.value; });
        const kw = h("input", { class: "full", placeholder: "什么时候送（关键词、文件、工具名，逗号分隔；空 = 每次都带）", "aria-label": "触发词", value: expEdit.kw });
        kw.addEventListener("input", () => { expEdit.kw = kw.value; });
        const save = btn("保存", async () => {
          const words = splitKw(expEdit.kw);
          const when = { keywords: words.filter((x) => !/[*\\/.]/.test(x) && !/^[A-Z]\w+$/.test(x)),
            paths: words.filter((x) => /[*\\/.]/.test(x)), tools: words.filter((x) => /^[A-Z]\w+$/.test(x)) };
          const res = await expPost("rule", { id: r.id, do: expEdit.do.trim(), when }, "已保存");
          if (res && res.ok !== false) { expEdit = null; render(true); }
        });
        return h("div", { class: "mdl" }, h("div", { class: "add-form" }, doEl, kw,
          h("div", { class: "set-actions full" }, save, btn("取消", () => { expEdit = null; render(true); }, "ghost"))));
      }
      const chips = [h("span", { class: "chip" + (r.status === "active" ? " ok" : ""), text: EXP_ST[r.status] || r.status })];
      if (r.stale) chips.push(h("span", { class: "chip warn", text: "很久没用到" }));
      const acts = [];
      if (r.status !== "active") acts.push(btn(r.status === "candidate" ? "采纳" : "打开", () => expPost("rule", { id: r.id, status: "active" }, "已生效"), "ghost"));
      else acts.push(btn("关闭", () => expPost("rule", { id: r.id, status: "off" }, "已关闭"), "ghost"));
      acts.push(btn("编辑", () => {
        const w = r.when || {};
        expEdit = { id: r.id, do: r.do, kw: [].concat(w.keywords || [], w.paths || [], w.tools || []).join("，") };
        render(true);
      }, "ghost"));
      acts.push(btn("删除", async () => {
        if (await CF.confirm({ title: "删除这条经验？", text: r.do, ok: "删除", danger: true })) expPost("rule", { id: r.id, delete: true }, "已删除");
      }, "ghost danger-text"));
      const meta = [expWhen(r), EXP_SRC[r.source] || r.source, "用到 " + (r.hits || 0) + " 次"];
      if (r.source === "learned") meta.push("出现 " + (r.count || 1) + " 次");
      if (r.why) meta.push("原因：" + r.why);
      return h("div", { class: "mdl" },
        h("div", { class: "mdl-h" }, ...chips, h("span", { class: "sp" }), ...acts),
        h("div", { class: "rule-t", text: r.do }),
        h("div", { class: "set-d", text: meta.join(" · ") }));
    }
    function expAddForm() {
      const doEl = h("textarea", { rows: "3", class: "full", placeholder: "做法，例如：这个项目的测试用 python -X utf8 run_tests.py 跑", "aria-label": "新经验" });
      const kw = h("input", { class: "full", placeholder: "什么时候送（关键词、文件、工具名，逗号分隔；空 = 每次都带）", "aria-label": "触发词" });
      const go = btn("添加", async () => {
        const words = splitKw(kw.value);
        const when = { keywords: words.filter((x) => !/[*\\/.]/.test(x) && !/^[A-Z]\w+$/.test(x)),
          paths: words.filter((x) => /[*\\/.]/.test(x)), tools: words.filter((x) => /^[A-Z]\w+$/.test(x)) };
        const res = await expPost("add", { do: doEl.value.trim(), when }, "已添加，马上生效");
        if (res && res.ok) { expAdd = false; render(true); }
      });
      return h("div", { class: "add-form" }, doEl, kw, h("div", { class: "set-actions full" }, go, btn("取消", () => { expAdd = false; render(true); }, "ghost")));
    }
    function expExport() {
      const rules = (exp.rules || []).map((r) => ({ when: r.when, do: r.do, why: r.why, status: r.status }));
      const blob = new Blob([JSON.stringify({ cc_free_experience: 1, rules }, null, 1)], { type: "application/json" });
      const a = h("a", { href: URL.createObjectURL(blob), download: "cc-free-experience.json" });
      document.body.append(a);
      a.click();
      setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 1000);
    }
    function expImport() {
      const f = h("input", { type: "file", accept: ".json,application/json" });
      f.addEventListener("change", async () => {
        const file = f.files && f.files[0];
        if (!file) return;
        let doc;
        try { doc = JSON.parse(await file.text()); } catch (e) { CF.toast("不是 JSON 文件"); return; }
        const rules = Array.isArray(doc) ? doc : doc && Array.isArray(doc.rules) ? doc.rules : null;
        if (!rules) { CF.toast("文件里没有经验列表"); return; }
        const r = await expPost("import", { rules }, null);
        if (r && r.ok) CF.toast("导入了 " + r.added + " 条（没标状态的先作为候选）");
      });
      f.click();
    }
    const EXP_LOG_SIG = { correction: "你纠正了它", fixed: "出错后改对", stopped: "你中途停下" };
    function expSec() {
      if (!exp) return sec("experience", "经验", expProblem ? note("读不到经验设置：" + expProblem, "warn") : note("正在读取…"),
        expProblem ? btn("重试", () => { expProblem = ""; render(true); loadExp(); }) : null);
      const s = exp.settings || {};
      const onoff = (key, title, desc, onText, offText) => row(title, desc, seg([["on", "打开"], ["off", "关闭"]], s[key] ? "on" : "off",
        (v) => expPost("settings", { [key]: v === "on" }, v === "on" ? onText : offText)));
      const out = [
        note("让模型少走弯路：一份写好的「经验包」（Windows 路径、编码、先读再改、改完要验证…）和按模型准备的提醒，每个对话一开始就带上；"
          + "你纠正过它的地方会被提炼成一条条经验，同一条出现两次、或你点了「采纳」才生效；你每发一条消息，cc-free 会把相关的记忆和经验一起送给模型，不用它自己去翻。"),
        onoff("seed", "经验包", "每个对话的系统提示词里带上下面这份经验包和这个模型的提醒（约 1 千 token，服务商会缓存）。新开的对话生效。", "已打开经验包", "已关闭经验包"),
        onoff("deliver_memory", "每条消息送上相关记忆", "按你这条消息里的词和文件名挑最相关的几条记忆，连同正文送给模型；同一条在一个对话里只送一次。不调用模型。", "已打开", "已关闭"),
        onoff("finish_check", "结束前自检", "这一轮改了代码却没跑过测试或程序，就请模型先验证再结束；每轮最多提醒一次。", "已打开结束前自检", "已关闭结束前自检"),
        onoff("learn", "从纠正里学习", "一轮里你纠正了它、它出错后又改对、或你中途停下时，让记忆用的模型提炼经验（每次约 2–4 千 token）。", "已打开学习", "已关闭学习"),
        h("div", { class: "set-actions" }, btn(expSeed ? "收起经验包" : "查看经验包", () => { expSeed = !expSeed; render(true); }, "ghost")),
      ];
      if (expSeed) out.push(h("pre", { class: "eg-pre mem-pre", text: exp.seed || "" }));
      if (exp.active === false) out.push(note("这次启动关掉了经验（测试配置）。", "warn"));
      if (exp.busy || exp.queued) out.push(note("正在提炼经验…" + (exp.queued ? "（还有 " + exp.queued + " 件排着）" : "")));
      const rules = (exp.rules || []).slice().sort((a, b) => (a.status === "candidate" ? 0 : a.status === "active" ? 1 : 2)
        - (b.status === "candidate" ? 0 : b.status === "active" ? 1 : 2) || (b.updated || 0) - (a.updated || 0));
      out.push(h("div", { class: "set-t rule-h", text: "学到的经验" + (rules.length ? "（" + rules.length + " 条）" : "") }));
      if (!rules.length) out.push(note("还没有。你纠正过它几次之后，这里会出现候选的经验。"));
      else out.push(h("div", { class: "mdl-list" }, rules.map(expRuleEl)));
      if (expAdd) out.push(expAddForm());
      out.push(h("div", { class: "set-actions" },
        expAdd ? null : btn("添加一条", () => { expAdd = true; render(true); }, "ghost"),
        btn("导入…", expImport, "ghost"), rules.length ? btn("导出", expExport, "ghost") : null, btn("刷新", () => loadExp(), "ghost")));
      const log = (exp.log || []).filter((e) => e.op === "learn").slice(0, 10);
      if (log.length) {
        out.push(h("div", { class: "set-t rule-h", text: "最近的学习" }));
        log.forEach((e) => {
          const text = e.error ? "没有完成：" + e.error
            : (e.added || []).length || (e.repeated || []).length
              ? [(e.added || []).length ? "新候选：" + e.added.join("；") : "", (e.repeated || []).length ? "又出现：" + e.repeated.join("；") : ""].filter(Boolean).join(" · ")
              : "这一轮没有新经验";
          const sig = (e.signals || []).map((k) => EXP_LOG_SIG[k] || k).join("、");
          out.push(h("div", { class: "rule" }, h("div", { class: "rule-l" },
            h("div", { class: "rule-t" + (e.error ? " warn-text" : ""), text: text }),
            h("div", { class: "rule-d", text: CF.fullTime(e.t) + (sig ? " · " + sig : "") + (e.tokens_in != null ? " · " + e.tokens_in + " + " + (e.out || 0) + " tokens" : "") }))));
        });
      }
      out.push(note("经验存在 cc-free 的 gui\\experience.json，只在这台电脑上；像密钥的内容不会被记下。生效的经验带触发条件的在相关时刻送给模型，没有条件的在新对话开始时进系统提示词。"));
      return sec("experience", "经验", ...out);
    }

    /* ---- DESIGN 9v: prompt help. The ✨ button in the composer rewrites a draft; short / vague messages get context. ---- */
    let pr = null, prProblem = "";
    async function loadPrompt() {
      try { pr = await CF.api.get("/api/prompt"); prProblem = ""; }
      catch (e) { prProblem = e.message || "读取失败"; }
      render(true);
    }
    async function prPost(body, okText) {
      try { await CF.api.post("/api/prompt/settings", body); if (okText) CF.toast(okText); }
      catch (e) { CF.toast(e.message || "失败"); }
      loadPrompt();
    }
    function promptSec() {
      if (!pr) return sec("prompt", "提示词", prProblem ? note("读不到提示词设置：" + prProblem, "warn") : note("正在读取…"),
        prProblem ? btn("重试", () => { prProblem = ""; render(true); loadPrompt(); }) : null);
      const s = pr.settings || {}, t = pr.today || {};
      const profs = pr.profiles || [];
      const used = profs.find((p) => p.id === s.profile_used);
      return sec("prompt", "提示词",
        note("输入框里写了字之后，右下角会出现 ✨：点它（或按 Ctrl+Shift+E），cc-free 会结合这个对话、项目里的文件和相关记忆，把你的话改写得更具体、"
          + "有范围、说清楚怎样算完成。改写结果放回输入框，你看过、改过再发送；不满意点「撤销」。"),
        row("优化用的模型", "只在你点 ✨ 时调用一次，约 2–6 千 token。",
          select([["", "记忆助手的模型（" + (used ? used.name : s.profile_used || "—") + "）"]].concat(profs.map((p) => [p.id, p.name])), s.profile || "",
            (v) => prPost({ profile: v || null }, null), "优化用的模型")),
        row("短消息自动补充上下文", "消息很短、或者只说「这个」「还是不行」时，发出时附上它最可能指的东西（这个对话改过的文件、上一步做了什么、消息里提到的文件），"
          + "并提醒模型不清楚就先问你。不改你的原话，不调用模型。", seg([["on", "打开"], ["off", "关闭"]], s.vague_context ? "on" : "off",
          (v) => prPost({ vague_context: v === "on" }, v === "on" ? "已打开" : "已关闭"))),
        note("今天优化了 " + (t.calls || 0) + " 次" + (t.failed ? "（没成 " + t.failed + " 次）" : "") + " · "
          + CF.fmtNum(t.tokens_in || 0) + " + " + CF.fmtNum(t.tokens_out || 0) + " tokens"));
    }

    /* ---- DESIGN 9w: skills and plugins. Two steps: 查看 shows what a thing carries (scripts, hooks, MCP servers), then 安装. ---- */
    let lib = null, libProblem = "", libRep = null, libBusy = false, libPick = null;
    const libSel = {};                                 // skill name -> checked (kind skills)
    let libSrc = "";
    const libAllow = { hooks: false, mcp: false };
    async function loadLib() {
      try { lib = await CF.api.get("/api/library"); libProblem = ""; }
      catch (e) { libProblem = e.message || "读取失败"; }
      render(true);
    }
    async function libPost(what, body, okText) {
      try { const r = await CF.api.post("/api/library/" + what, body); lib = r.library || r; if (okText) CF.toast(okText); return r; }
      catch (e) { CF.toast(e.message || "失败"); return null; }
      finally { render(true); }
    }
    const isPath = (v) => /^[A-Za-z]:[\\/]|^\\\\/.test(v) || (CF.MAC && /^(\/|~\/)/.test(v));       // macOS: /Users/..., ~/...
    async function libInspect(v) {
      v = String(v || "").trim();
      if (!v) { CF.toast("先填一个 GitHub 地址或本地文件夹"); return; }
      libBusy = true; libRep = null; libPick = null; libAllow.hooks = libAllow.mcp = false;
      render(true);
      try {
        libRep = await CF.api.post("/api/library/inspect", isPath(v) ? { path: v } : { url: v });
        (libRep.skills || []).forEach((s) => { libSel[s.name] = true; });
      } catch (e) { CF.toast(e.message || "查看失败"); }
      libBusy = false;
      render(true);
    }
    async function libInstall() {
      const r = libRep;
      const body = { stage: r.stage, hooks: libAllow.hooks, mcp: libAllow.mcp };
      if (r.kind === "skills") body.pick = (r.skills || []).map((s) => s.name).filter((n) => libSel[n]);
      if (r.kind === "marketplace") body.pick = libPick;
      if (r.kind === "skills" && !body.pick.length) { CF.toast("至少选一个技能"); return; }
      libBusy = true; render(true);
      let res = null;
      try { res = await CF.api.post("/api/library/install", body); }
      catch (e) {
        if (e.code === "exists" && await CF.confirm({ title: "替换已经装好的同名项目？", text: (e.message || "") + "。旧的会挪到 cc-free 配置目录的 gui\\trash 里，不会直接删掉。", ok: "替换" })) {
          try { res = await CF.api.post("/api/library/install", Object.assign(body, { replace: true })); }
          catch (e2) { CF.toast(e2.message || "安装失败"); }
        } else if (e.code !== "exists") CF.toast(e.message || "安装失败");
      }
      libBusy = false;
      if (res) {
        lib = res.library;
        CF.toast("已安装：" + res.installed.map((i) => i.name).join("、") + " · 新开的对话生效");
        if (r.kind !== "marketplace") libRep = null;
      }
      render(true);
    }
    const chips = (arr, cls) => (arr || []).map((t) => h("span", { class: "chip" + (cls ? " " + cls : ""), text: t }));
    function skillEl(s, pickable) {
      const head = [h("span", { class: "mdl-n", text: s.title || s.name })];
      if (pickable) {
        const cb = h("input", { type: "checkbox", "aria-label": "安装 " + s.name });
        cb.checked = !!libSel[s.name];
        cb.addEventListener("change", () => { libSel[s.name] = cb.checked; });
        head.unshift(cb);
      }
      if (s.scripts && s.scripts.length) head.push(h("span", { class: "chip warn", text: s.scripts.length + " 个脚本" }));
      const kids = [h("div", { class: "mdl-h" }, ...head)];
      if (s.description) kids.push(h("div", { class: "set-d", text: s.description }));
      if (s.tools && s.tools.length) kids.push(h("div", { class: "lib-line" }, h("span", { class: "set-d", text: "要用的工具：" }), ...chips(s.tools)));
      if (s.scripts && s.scripts.length) kids.push(h("div", { class: "set-d", text: "带的脚本：" + s.scripts.slice(0, 12).join("、") + (s.scripts.length > 12 ? " …" : "") }));
      if (s.binaries && s.binaries.length) kids.push(note("带了可执行文件：" + s.binaries.join("、") + "。模型用它们时照样要过权限这一关。", "warn"));
      return h(pickable ? "label" : "div", { class: "mdl lib-skill" }, ...kids);
    }
    function hookList(hooks) {
      return h("div", { class: "lib-hooks" }, hooks.map((k) => h("div", { class: "lib-hook" },
        h("div", { class: "set-d", text: k.event + (k.matcher ? "（" + k.matcher + "）" : "") + (k.type !== "command" ? " · " + k.type : "") }),
        h("pre", { class: "eg-pre lib-cmd", text: k.command || "(空)" }))));
    }
    function mcpList(mcp) {
      return h("div", { class: "lib-hooks" }, mcp.map((m) => h("div", { class: "lib-hook" },
        h("div", { class: "set-d", text: m.name + " · " + m.type + (m.env && m.env.length ? " · 环境变量 " + m.env.join("、") : "") }),
        h("pre", { class: "eg-pre lib-cmd", text: m.command || m.url || "" }))));
    }
    function allowBox(key, label) {
      const cb = h("input", { type: "checkbox" });
      cb.checked = libAllow[key];
      cb.addEventListener("change", () => { libAllow[key] = cb.checked; });
      return h("label", { class: "tset lib-allow" }, cb, h("span", { text: label }));
    }
    function pluginParts(p, review) {
      const out = [];
      if (p.description) out.push(h("div", { class: "set-d", text: p.description }));
      const bits = [];
      if ((p.skills || []).length) bits.push("技能 " + p.skills.map((s) => s.name).join("、"));
      if ((p.commands || []).length) bits.push("命令 " + p.commands.map((c) => "/" + p.name + ":" + c).join("、"));
      if ((p.agents || []).length) bits.push("子代理 " + p.agents.join("、"));
      if (bits.length) out.push(h("div", { class: "set-d", text: bits.join(" · ") }));
      if (review) (p.skills || []).filter((s) => (s.scripts || []).length || (s.tools || []).length).forEach((s) => out.push(skillEl(s, false)));
      if ((p.hooks || []).length) {
        out.push(h("div", { class: "set-t rule-h", text: review ? "Hooks：会在这些时候自动运行命令，不再问你（" + p.hooks.length + " 条）"
          : "Hooks（" + p.hooks.length + " 条）" }), hookList(p.hooks));
        if (review) out.push(allowBox("hooks", "允许运行这些命令（不勾就不装 hooks，其它照常能用）"));
      }
      if ((p.mcp || []).length) {
        out.push(h("div", { class: "set-t rule-h", text: review ? "MCP 服务器：会在这台电脑上启动这些程序（" + p.mcp.length + " 个）"
          : "MCP 服务器（" + p.mcp.length + " 个）" }), mcpList(p.mcp));
        if (review) out.push(allowBox("mcp", "允许启动这些 MCP 服务器（它们的工具用的时候照样要过权限）"));
      }
      (p.unsupported || []).forEach((u) => out.push(note("不支持：" + u.what + "——" + u.why, "warn")));
      return out;
    }
    const KIND = { skill: "技能", skills: "一组技能", plugin: "Claude Code 插件", marketplace: "插件市场", dsh: "DeepSeek Harness 插件" };
    function reviewEl() {
      const r = libRep;
      const kids = [h("div", { class: "prov-h" }, CF.iconEl("box"), h("span", { class: "prov-n", text: r.name }), h("span", { class: "chip", text: KIND[r.kind] || r.kind }),
        r.version ? h("span", { class: "chip", text: "v" + r.version }) : null)];
      kids.push(h("div", { class: "set-d wrap", text: "来源：" + r.source }));
      if (r.kind === "skill" || r.kind === "skills") {
        if (r.kind === "skills") kids.push(note("勾选要安装的技能："));
        kids.push(h("div", { class: "mdl-list" }, (r.skills || []).map((s) => skillEl(s, r.kind === "skills"))));
      } else if (r.kind === "marketplace") {
        if (r.description) kids.push(h("div", { class: "set-d", text: r.description }));
        kids.push(note("这个市场里有 " + (r.plugins || []).length + " 个插件，选一个："));
        kids.push(h("div", { class: "mdl-list" }, (r.plugins || []).map((it) => {
          const on = libPick === it.name;
          const act = it.url ? btn("查看（在另一个仓库）", () => libInspect(it.url), "ghost")
            : it.problem ? h("span", { class: "chip err", text: "装不了" })
              : btn(on ? "已选" : "选这个", () => { libPick = on ? null : it.name; libAllow.hooks = libAllow.mcp = false; render(true); }, on ? "" : "ghost");
          const k = [h("div", { class: "mdl-h" }, h("span", { class: "mdl-n", text: it.name }), h("span", { class: "sp" }), act)];
          if (it.description) k.push(h("div", { class: "set-d", text: it.description }));
          if (it.problem) k.push(note(it.problem, "warn"));
          if (on && it.plugin) k.push(...pluginParts(it.plugin, true));
          return h("div", { class: "mdl" + (on ? " on" : "") }, ...k);
        })));
      } else kids.push(...pluginParts(r, true));
      const go = btn(libBusy ? "正在安装…" : "安装", libInstall);
      go.disabled = libBusy || (r.kind === "marketplace" && !libPick);
      kids.push(h("div", { class: "set-actions" }, go, btn("取消", () => { libRep = null; render(true); }, "ghost")));
      return h("div", { class: "prov lib-review" }, ...kids);
    }
    function installedSkillEl(s) {
      const kids = [h("div", { class: "mdl-h" }, h("span", { class: "mdl-n", text: s.name }),
        s.scripts && s.scripts.length ? h("span", { class: "chip", text: s.scripts.length + " 个脚本" }) : null,
        h("span", { class: "sp" }),
        seg([["on", "开"], ["off", "关"]], s.enabled ? "on" : "off", (v) => libPost("skill", { name: s.name, enabled: v === "on" }, v === "on" ? "已打开 · 新开的对话生效" : "已关闭 · 新开的对话生效")),
        btn("删除", async () => {
          if (await CF.confirm({ title: "删除技能「" + s.name + "」？", text: "它会挪到 cc-free 配置目录的 gui\\trash 里。", ok: "删除", danger: true }))
            libPost("skill_remove", { name: s.name }, "已删除");
        }, "ghost danger-text"))];
      if (s.description) kids.push(h("div", { class: "set-d", text: s.description }));
      if (s.source) kids.push(h("div", { class: "set-d wrap", text: "来源：" + s.source }));
      return h("div", { class: "mdl" }, ...kids);
    }
    function installedPluginEl(p) {
      const kids = [h("div", { class: "mdl-h" }, h("span", { class: "mdl-n", text: p.name }),
        h("span", { class: "chip", text: KIND[p.kind] || "插件" }), p.version ? h("span", { class: "chip", text: "v" + p.version }) : null,
        h("span", { class: "sp" }),
        seg([["on", "开"], ["off", "关"]], p.enabled ? "on" : "off", (v) => libPost("plugin", { name: p.name, enabled: v === "on" }, v === "on" ? "已打开 · 新开的对话生效" : "已关闭 · 新开的对话生效")),
        btn("删除", async () => {
          if (await CF.confirm({ title: "删除插件「" + p.name + "」？", text: "它会挪到 cc-free 配置目录的 gui\\trash 里。", ok: "删除", danger: true }))
            libPost("plugin_remove", { name: p.name }, "已删除");
        }, "ghost danger-text"))];
      kids.push(...pluginParts(p, false));
      if ((p.hooks || []).length) kids.push(row("Hooks", p.allow_hooks ? "允许：上面的命令会自动运行。" : "没允许：这个插件的 hooks 不装。",
        seg([["on", "允许"], ["off", "不允许"]], p.allow_hooks ? "on" : "off", async (v) => {
          if (v === "on" && !await CF.confirm({ title: "允许「" + p.name + "」的 hooks？", text: "这些命令会在对应的时候自动运行，不再问你：", detail: p.hooks.map((k) => k.event + ": " + k.command).join("\n"), ok: "允许" })) { render(true); return; }
          libPost("plugin", { name: p.name, hooks: v === "on" }, null);
        })));
      if ((p.mcp || []).length) kids.push(row("MCP 服务器", p.allow_mcp ? "允许：新开的对话会启动它们。" : "没允许：不启动。",
        seg([["on", "允许"], ["off", "不允许"]], p.allow_mcp ? "on" : "off", async (v) => {
          if (v === "on" && !await CF.confirm({ title: "允许「" + p.name + "」的 MCP 服务器？", text: "新开的对话会在这台电脑上启动：", detail: p.mcp.map((m) => m.name + ": " + (m.command || m.url)).join("\n"), ok: "允许" })) { render(true); return; }
          libPost("plugin", { name: p.name, mcp: v === "on" }, null);
        })));
      if (p.source) kids.push(h("div", { class: "set-d wrap", text: "来源：" + p.source }));
      return h("div", { class: "mdl" }, ...kids);
    }
    function libSec() {
      if (!lib) return sec("library", "技能和插件", libProblem ? note("读不到：" + libProblem, "warn") : note("正在读取…"),
        libProblem ? btn("重试", () => { libProblem = ""; render(true); loadLib(); }) : null);
      const inp = h("input", { type: "text", spellcheck: "false", "aria-label": "GitHub 地址或本地文件夹", placeholder: "https://github.com/owner/repo 或 E:\\some\\folder" });
      inp.value = libSrc;
      inp.addEventListener("input", () => { libSrc = inp.value; });
      inp.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); libInspect(inp.value); } });
      const look = btn(libBusy && !libRep ? "正在查看…" : "查看", () => libInspect(inp.value));
      look.disabled = libBusy;
      const out = [
        note("技能是一份说明书（SKILL.md，可以带脚本），模型需要时自己加载；插件可以带技能、/命令、子代理、hooks 和 MCP 服务器。"
          + "Claude Code、DeepSeek Harness 和 agents 用的是同一种技能格式。先「查看」它带了什么，再决定装不装；hooks 和 MCP 服务器会在这台电脑上运行程序，要你单独允许。"),
        h("div", { class: "key-row" }, inp, look),
      ];
      if (libRep) out.push(reviewEl());
      const sk = lib.skills || [], pl = lib.plugins || [];
      out.push(h("div", { class: "set-t rule-h", text: "技能" + (sk.length ? "（" + sk.length + "）" : "") }));
      out.push(sk.length ? h("div", { class: "mdl-list" }, sk.map(installedSkillEl)) : note("还没有装技能。引擎自带的技能（code-review、debug、verify…）不在这里列出，一直可用。"));
      out.push(h("div", { class: "set-t rule-h", text: "插件" + (pl.length ? "（" + pl.length + "）" : "") }));
      out.push(pl.length ? h("div", { class: "mdl-list" }, pl.map(installedPluginEl)) : note("还没有装插件。"));
      out.push(note("改动在新开的对话里生效。技能装在 cc-free 配置目录的 skills 里，插件在 gui\\plugins 里，都不碰你原来的 Claude Code。"
        + "官方插件市场在 Google 云上，出网守门不让引擎连，所以只从 GitHub 或本地文件夹装；从 GitHub 装时由 cc-free 下载一次（最大 30 MB）。"));
      return sec("library", "技能和插件", ...out);
    }

    /* ---- DESIGN 9w 5d: web search for models whose own WebSearch can not work through the gateway ---- */
    let ws = null, wsProblem = "", wsTest = null;
    async function loadWs() {
      try { ws = await CF.api.get("/api/websearch"); wsProblem = ""; }
      catch (e) { wsProblem = e.message || "读取失败"; }
      render(true);
    }
    async function wsPost(what, body, okText) {
      try { ws = await CF.api.post("/api/websearch/" + what, body); if (okText) CF.toast(okText); }
      catch (e) { CF.toast(e.message || "失败"); }
      render(true);
    }
    function wsSec() {
      if (!ws) return sec("websearch", "网页搜索", wsProblem ? note("读不到：" + wsProblem, "warn") : note("正在读取…"),
        wsProblem ? btn("重试", () => { wsProblem = ""; render(true); loadWs(); }) : null);
      const s = ws.settings || {}, t = ws.today || {};
      const pv = (ws.providers || []).find((p) => p.id === s.provider);
      const out = [
        note("引擎自带的 WebSearch 要靠 Anthropic 的服务器，经过网关转换就用不了。用「Anthropic 原生」接口的服务商（比如 DeepSeek 官方）时，引擎的 WebSearch 照常交给服务商去搜；"
          + "其它模型可以在这里选一个搜索服务，cc-free 会给模型一个 web_search 工具，由 cc-free 自己去查，key 不经过模型和引擎。"),
        row("搜索服务", "不选的话，这些模型就没有网页搜索（还可以用 WebFetch 打开你给的网址）。",
          select([["", "不用"]].concat((ws.providers || []).map((p) => [p.id, p.name])), s.provider || "", (v) => wsPost("settings", { provider: v || null }, null), "搜索服务")),
      ];
      if (pv && pv.key) {
        const did = "ws:" + pv.id;
        const inp = h("input", { type: "password", autocomplete: "off", spellcheck: "false", "aria-label": pv.name + " key",
          placeholder: pv.has_key ? "粘贴新的 key 会替换现在的" : "粘贴 " + pv.name + " 的 API key" });
        inp.value = drafts[did] || "";
        inp.addEventListener("input", () => { drafts[did] = inp.value; });
        const saveIt = async () => {
          const v = (inp.value || "").trim();
          if (!v) { CF.toast("先把 key 粘贴进框里"); return; }
          delete drafts[did]; inp.value = "";
          await wsPost("key", { provider: pv.id, key: v }, "已保存 key（这里不会再显示它）· 新开的对话生效");
        };
        const save = btn("保存 key", saveIt);
        inp.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); saveIt(); } });
        out.push(row("API key", (pv.has_key ? "已填。" : "还没填。") + "只写不读，存在 cc-free 配置目录的 keys 文件夹里；模型读不到这个文件夹。",
          h("div", { class: "key-row" }, inp, save, pv.has_key ? btn("删除 key", async () => {
            if (await CF.confirm({ title: "删除 " + pv.name + " 的 key？", text: "删除后模型就没有网页搜索了，直到你重新填一个。", ok: "删除", danger: true }))
              wsPost("key", { provider: pv.id, key: "" }, "已删除");
          }, "ghost danger-text") : null)));
        out.push(h("p", { class: "set-note" }, h("a", { href: pv.site, target: "_blank", rel: "noopener noreferrer", text: "去 " + pv.name + " 申请 key ↗" })));
      }
      if (pv && pv.id === "searxng") {
        const inp = h("input", { type: "text", spellcheck: "false", "aria-label": "SearXNG 地址", placeholder: "http://127.0.0.1:8888" });
        inp.value = s.searxng_url || "";
        const save = btn("保存", () => wsPost("settings", { searxng_url: inp.value.trim() }, "已保存"));
        out.push(row("SearXNG 地址", "要在它的设置里打开 JSON 格式（search.formats 加上 json）。", h("div", { class: "key-row" }, inp, save)));
      }
      if (pv) out.push(row("每次结果数", "", select([[3, "3 条"], [6, "6 条"], [10, "10 条"]].map(([v, l]) => [String(v), l]), String(s.count || 6),
        (v) => wsPost("settings", { count: Number(v) }, null), "每次结果数")));
      if (pv) {
        const test = btn(wsTest && wsTest.busy ? "正在测试…" : "测试一次", async () => {
          wsTest = { busy: true }; render(true);
          try { wsTest = await CF.api.post("/api/websearch/test", {}); } catch (e) { wsTest = { ok: false, error: e.message }; }
          render(true);
        }, "ghost");
        test.disabled = !ws.ready || !!(wsTest && wsTest.busy);
        out.push(h("div", { class: "set-actions" }, test));
        if (wsTest && !wsTest.busy) out.push(note(wsTest.ok ? "能用：搜到 " + wsTest.results + " 条" + (wsTest.first ? "，第一条「" + wsTest.first + "」" : "") : "没成功：" + wsTest.error, wsTest.ok ? "" : "warn"));
        out.push(note((ws.ready ? "已就绪 · 新开的对话里模型会有 web_search 工具。" : "还没就绪。") + " 今天搜了 " + (t.calls || 0) + " 次" + (t.failed ? "（失败 " + t.failed + " 次）" : "") + "。测试也算一次，会用掉服务商的一点额度。"));
      }
      return sec("websearch", "网页搜索", ...out);
    }

    let focusUntil = 0;                                // opened at a section: keep it in view while the sections above load
    function render(keepScroll) {
      const el = bodyEl();
      const top = keepScroll && el ? el.scrollTop : 0;
      dlg.setBody(...build());
      if (el) el.scrollTop = top;
      if (focusSection && Date.now() < focusUntil) {
        const t = dlg.el.querySelector('[data-sec="' + focusSection + '"]');
        if (t) t.scrollIntoView({ block: "start" });
      }
    }

    /* ---- history: where it is, how long the engine keeps it, clearing ---- */
    async function clearHistory(scope) {
      const body = scope === "older" ? { scope: "older", days: data.cleanup_days } : { scope: "all" };
      let dry;
      try { dry = await CF.api.post("/api/history/clear", Object.assign({ dry_run: true }, body)); }
      catch (e) { CF.toast(e.message || "清理失败"); return; }
      if (!dry.count) { CF.toast(dry.kept_open ? "没有可清理的对话（正开着的 " + dry.kept_open + " 条会保留）" : "没有可清理的对话"); return; }
      const ok = await CF.confirm({
        title: scope === "all" ? "清除全部历史？" : "清理超期的历史？",
        text: "将从这台电脑上删除 " + dry.count + " 条对话（" + CF.fmtBytes(dry.bytes) + "）"
          + (scope === "older" ? "，它们都已超过 " + data.cleanup_days + " 天没有更新" : "") + "，删除后无法恢复。"
          + (dry.kept_open ? "正开着的 " + dry.kept_open + " 条会保留。" : ""),
        detail: "删除的是引擎保存的对话记录（连同它的附属缓存），不会动你的项目文件。",
        ok: "删除", danger: true,
      });
      if (!ok) return;
      try {
        const r = await CF.api.post("/api/history/clear", Object.assign({ confirm: true }, body));
        CF.toast("已删除 " + r.count + " 条对话" + (r.failed && r.failed.length ? "，有 " + r.failed.length + " 条没删掉（文件被占用）" : ""));
      } catch (e) { CF.toast(e.message || "清理失败"); }
      ctx.onHistory();
      load();
    }

    function historySec() {
      if (loading) return sec("history", "历史记录", note("正在读取…"));
      if (!data) return sec("history", "历史记录", note("读不到历史记录的设置：" + problem, "warn"), btn("重试", () => { loading = true; render(true); load(); }));
      const hs = data.history, ex = data.expiring, bad = !!data.problem;
      const days = h("input", { class: "num", type: "number", min: "1", max: "3650", step: "1", value: String(data.cleanup_days), "aria-label": "保留天数", disabled: bad });
      const save = btn("保存", async () => {
        const n = Number(days.value);
        if (!Number.isInteger(n) || n < 1 || n > 3650) { CF.toast("天数要在 1 到 3650 之间"); return; }
        save.disabled = true;
        try {
          data = await CF.api.post("/api/settings", { cleanup_days: n });
          CF.toast("已保存：超过 " + n + " 天没更新的对话，引擎启动时会清掉");
          ctx.onHistory();
          render(true);
        } catch (e) { CF.toast(e.message || "保存失败"); save.disabled = false; }
      });
      save.disabled = bad;
      const copy = btn("复制路径", async () => {
        try { await navigator.clipboard.writeText(data.projects); CF.toast("已复制"); }
        catch (e) { CF.toast("复制失败，请手动选中路径"); }
      }, "ghost");
      return sec("history", "历史记录",
        h("div", { class: "set-stat" }, h("b", { text: String(hs.count) }), " 条对话 · 占用 " + CF.fmtBytes(hs.bytes)),
        h("div", { class: "set-path" }, h("code", { text: data.projects }), copy),
        note("对话记录由引擎以明文保存在这台电脑上，这个界面不会把它们传到任何地方。你的 API 服务商是否在云端留存请求内容，取决于它自己的政策，cc-free 管不了。"),
        row("自动清理", "引擎启动时，会删除超过这么多天没有更新的对话记录。" + (data.cleanup_explicit ? "" : "你还没设置过，现在是默认值。"),
          h("div", { class: "set-inline" }, days, h("span", { text: "天" }), save)),
        bad ? note("引擎的设置文件读不了（" + data.problem + "），为了不弄坏它，这里先不改。", "warn") : null,
        ex.count > 0
          ? note("按现在的设置，有 " + ex.count + " 条对话（" + CF.fmtBytes(ex.bytes) + "）已超过 " + data.cleanup_days + " 天没有更新，引擎下次启动时会把它们清掉。想留着的话，把天数调大再保存。", "warn")
          : note("现在没有会被自动清掉的对话。"),
        h("div", { class: "set-actions" },
          btn("清理已超期的…", () => clearHistory("older"), ex.count > 0 ? "" : "ghost"),
          btn("清除全部历史…", () => clearHistory("all"), "ghost danger-text")));
    }

    /* ---- quitting: the backend stops every engine (and the gateway it started); the window then says so ---- */
    async function quit() {
      const st = ctx.state() || {};
      const running = (st.sessions || []).filter((s) => s.state === "busy" || (s.pending && s.pending.length)).length;
      const ok = await CF.confirm({
        title: "退出 cc-free？",
        text: "会停下所有打开的对话（引擎进程），以及 cc-free 自己启动的本地网关。"
          + (running ? "有 " + running + " 个对话正在进行，会被中断。" : "") + "对话记录都会保留，下次打开可以接着聊。",
        ok: "退出", danger: true,
      });
      if (!ok) return;
      dlg.close(null);
      ctx.quit();
    }

    /* ---- the engine: versions side by side; a new one is installed next to the one in use, checked for free
     * (real engine + fake model) and switched to by itself when the check is clean; anything else waits for you. A version
     * switched to is on trial (two failed starts in a row: back to the previous one by itself). DESIGN 9p, 9r ---- */
    let eg = null, egProblem = "", egLatest = null, egReport = null, egPoll = 0, egBrief = null;
    const EG_STEP = { start: "准备", install: "下载安装（约 400 MB）", baseline: "先检查现在的版本，作为对比基准", check: "检查新版本", switch: "切换" };
    const VERDICT = { pass: ["ok", "通过"], diffs: ["warn", "需要看"], partial: ["warn", "局部没通过"], fail: ["bad", "没通过"] };
    const TRIAL_STARTS = 3;
    async function loadEngine() {
      try { eg = await CF.api.get("/api/engine"); egProblem = ""; }
      catch (e) { egProblem = e.message || "读取失败"; }
      render(true);
      const running = eg && eg.job && !eg.job.finished;
      clearTimeout(egPoll);
      if (running && dlg.el.isConnected) egPoll = setTimeout(loadEngine, 2500);
      if (eg && eg.job && eg.job.finished && egReport && egReport.version === eg.job.version && !egReport.finished) showReport(eg.job.version);
      if (ctx.engineChanged) ctx.engineChanged();
    }
    dlg.done.then(() => clearTimeout(egPoll));
    async function egLatestLoad(b) {
      if (b) b.disabled = true;
      egLatest = { busy: true };
      render(true);
      try { egLatest = await CF.api.get("/api/engine/latest"); }
      catch (e) { egLatest = { error: e.message || "查询失败" }; }
      render(true);
    }
    async function egPost(what, body, okText) {
      try {
        eg = await CF.api.post("/api/engine/" + what, body || {});
        if (okText) CF.toast(okText);
      } catch (e) { CF.toast(e.message || "失败"); }
      loadEngine();
    }
    async function egUpgrade(v) {
      const ok = await CF.confirm({
        title: "升级到 " + v + "？",
        text: "会从 npm 下载 Claude Code " + v + "（约 400 MB），装在 engines\\" + v + "，正在用的 " + (eg.active || "版本") + " 不受影响。"
          + "装好后自动做兼容检查：真的新引擎配假模型，免费、离线，不花 API 费用，大约 15–40 分钟。",
        detail: "检查结论是「通过」就自动切换（之后 3 次启动算试用，连续 2 次启动失败会自动退回 " + (eg.active || "现在的版本") + "）；"
          + "「需要看」「局部没通过」「没通过」都会停下来给你看报告。检查期间电脑可能慢一点，可以随时停止。"
          + (eg.installed.some((i) => i.active && !i.check) ? "现在的版本还没检查过，会先检查它一遍，当作对比基准（时间大约翻倍，只有第一次需要）。" : ""),
        ok: "开始",
      });
      if (ok) egPost("upgrade", { version: v, auto: true }, "开始下载安装 " + v);
    }
    async function egSwitch(i, degrade) {
      const rb = i.previous;
      const c = i.check || {};
      const paused = (c.pauses || []);
      const ok = await CF.confirm({
        title: (rb ? "回到 " : "切换到 ") + i.version + (degrade ? "，并暂停部分功能" : "") + "？",
        text: (rb ? "" : c.summary ? "检查结果：" + c.summary + "。" : "")
          + "切换后，新开的对话用 " + i.version + "；正开着的对话继续用原来的引擎，下次重启引擎时换过去。",
        detail: (degrade ? "这些功能会先藏起来，等 cc-free 适配好、重新检查通过后自动恢复：" + (paused.length ? paused.join("、") : "（没有能单独暂停的，相关功能可能出问题）") + "。" : "")
          + (rb ? "" : "现在的 " + eg.active + " 会留着，随时可以一键回来；前 " + TRIAL_STARTS + " 次启动算试用，连续 2 次启动失败会自动退回。"),
        ok: rb ? "回到这个版本" : "切换",
      });
      if (!ok) return;
      if (rb) egPost("rollback", {}, "已回到 " + i.version);
      else egPost("switch", { version: i.version, degrade: !!degrade }, "已切换到 " + i.version + "，新开的对话会用它");
    }
    async function showReport(v) {
      egReport = { version: v, busy: true };
      egBrief = null;
      render(true);
      try { egReport = Object.assign({ version: v }, await CF.api.get("/api/engine/report?version=" + encodeURIComponent(v))); }
      catch (e) { egReport = { version: v, error: e.message || "读不到报告" }; }
      render(true);
    }
    async function showBrief(v) {
      try { egBrief = await CF.api.get("/api/engine/brief?version=" + encodeURIComponent(v)); }
      catch (e) { egBrief = { error: e.message || "读不到修复说明" }; }
      render(true);
    }
    function startOn(v) {
      if (!ctx.startOn) return;
      dlg.close(null);
      ctx.startOn(v);
      CF.toast("下一个新对话会用引擎 " + v + "，发出第一条消息就开始");
    }
    function diffList(title, rows, open) {
      if (!rows || !rows.length) return null;
      return h("details", open ? { open: "" } : {},
        h("summary", { text: title + "（" + rows.length + " 处）" }),
        h("pre", { class: "eg-pre", text: rows.map((r) => r.file + " · " + r.diff + (r.where && r.where.length ? "\n    用到它的：" + r.where.join("、") : "")).join("\n") }));
    }
    function nextSteps(r) {
      const v = r.version, i = (eg.installed || []).find((x) => x.version === v) || { version: v, check: r };
      const busy = eg.job && !eg.job.finished;
      const items = [];
      const failed = (r.steps || []).filter((s) => s.status === "fail");
      if (failed.length && !busy) items.push(["先排除偶发：只重跑没通过的 " + failed.length + " 项，几分钟就有结果", btn("只重跑没通过的项", () => egPost("recheck", { version: v }, "开始重跑 " + v + " 没通过的项"), "ghost")]);
      if (!i.active && ctx.startOn) items.push(["不切换，先用这个版本开一个对话真用一下（其它对话还用 " + eg.active + "）", btn("用 " + v + " 开一个对话", () => startOn(v), "ghost")]);
      if (r.verdict === "partial" && !i.active && !busy) items.push(["只是局部功能有问题：切换过去，先暂停这些功能", btn("切换，暂停这些功能…", () => egSwitch(i, true), "ghost")]);
      if (r.fix_brief) items.push(["让 cc-free 适配它：把修复说明交给 Claude（开一个新对话，粘贴进去说「按这个修」）", btn("修复说明", () => showBrief(v), "ghost")]);
      const engineFault = failed.some((s) => s.fault === "engine");
      if (r.verdict !== "pass" && !i.active) items.push([(engineFault ? "日志里有引擎自己崩溃的迹象，多半是引擎的毛病，" : "也可以") + "等下一个版本：跳过它，有更新的版本再提示你", btn(i.skipped ? "已跳过" : "跳过这个版本", () => egPost(i.skipped ? "unskip" : "skip", { version: v }, i.skipped ? "已取消跳过" : "以后不再提示 " + v), "ghost")]);
      if (!items.length) return null;
      return h("div", { class: "eg-next" }, h("div", { class: "set-t", text: "接下来可以" }),
        items.map(([t, b], n) => h("div", { class: "eg-next-i" }, h("span", { text: (items.length > 1 ? "①②③④⑤"[n] + " " : "") + t }), b)));
    }
    function briefEl() {
      if (!egBrief) return null;
      if (egBrief.error) return note(egBrief.error, "warn");
      const copy = btn("复制", async () => {
        try { await navigator.clipboard.writeText(egBrief.text); CF.toast("已复制修复说明"); }
        catch (e) { CF.toast("复制不了：" + (e.message || "浏览器不允许")); }
      }, "ghost");
      return h("div", { class: "eg-brief" },
        h("div", { class: "eg-rep-h" }, h("b", { text: "修复说明" }), h("div", { class: "set-inline" }, copy, btn("收起", () => { egBrief = null; render(true); }, "ghost"))),
        h("div", { class: "set-d", text: egBrief.path }),
        h("pre", { class: "eg-pre", text: egBrief.text }));
    }
    function reportEl() {
      const r = egReport;
      if (!r) return null;
      const close = btn("收起", () => { egReport = null; egBrief = null; render(true); }, "ghost");
      if (r.busy) return h("div", { class: "eg-rep" }, note("正在读取报告…"));
      if (r.error) return h("div", { class: "eg-rep" }, note(r.error, "warn"), close);
      const ICON = { ok: "✓", fail: "✗", running: "…", pending: "·", skipped: "–" };
      const vd = VERDICT[r.verdict];
      const k = r.diff_kinds || null;
      const failed = (r.steps || []).filter((s) => s.status === "fail");
      const hurt = [...new Set(failed.map((s) => s.covers).filter(Boolean))];
      return h("div", { class: "eg-rep" },
        h("div", { class: "eg-rep-h" }, h("b", { text: r.version + " 的检查报告" + (r.baseline ? "（对比 " + r.baseline + "）" : "") }), close),
        r.summary ? h("p", { class: "eg-sum " + (vd ? vd[0] : ""), text: (vd ? vd[1] + " · " : "") + r.summary }) : null,
        hurt.length ? note("升级后这些功能会有问题：" + hurt.join("、") + "；其余功能正常。", r.verdict === "fail" ? "bad" : "warn") : null,
        nextSteps(r),
        briefEl(),
        h("ul", { class: "eg-steps" }, (r.steps || []).map((s) => h("li", { class: "eg-" + s.status },
          h("span", { class: "eg-i", text: ICON[s.status] || "·" }),
          h("span", { class: "eg-l", text: s.label }),
          s.level ? h("span", { class: "eg-tag " + s.level, text: s.level === "core" ? "核心" : "局部" }) : null,
          s.flaky ? h("span", { class: "eg-tag flaky", text: "偶发", title: "第一次没过，重跑通过" }) : null,
          s.secs != null ? h("span", { class: "eg-s", text: Math.round(s.secs) + " 秒" }) : null,
          s.status === "fail" && s.covers ? h("div", { class: "eg-d", text: "影响：" + s.covers + (s.fault === "engine" ? "（日志里有引擎崩溃的迹象）" : "") }) : null,
          s.detail ? h("div", { class: "eg-d", text: s.detail }) : null))),
        k ? h("div", { class: "eg-diffs" },
          (k.used.length + k.changed.length + k.unused.length + k.added.length) ? h("div", { class: "set-t", text: "和 " + (r.baseline || "现在的版本") + " 不同的地方" }) : null,
          diffList("需要看：cc-free 用到的东西变了", k.used.concat(k.changed), true),
          diffList("不影响 cc-free：去掉的东西 cc-free 没用到", k.unused, false)) :
          Object.keys(r.diffs || {}).length ? h("div", { class: "eg-diffs" },
            h("div", { class: "set-t", text: "和现在的版本不同的地方" }),
            Object.entries(r.diffs).map(([f, ds]) => h("details", {},
              h("summary", { text: f + "（" + ds.length + " 处）" }),
              h("pre", { class: "eg-pre", text: ds.join("\n") })))) : null,
        (r.brings && r.brings.length) ? h("details", { class: "eg-brings" },
          h("summary", { text: "新版本带来的（" + r.brings.length + " 项，可以接进 cc-free 的新功能线索）" }),
          h("ul", {}, r.brings.map((b) => h("li", {}, h("span", { text: b.what }), b.overlap ? h("span", { class: "eg-tag warn", text: "可能和 cc-free 的" + b.overlap + "重叠" }) : null)))) : null,
        (r.deprecated && r.deprecated.length) ? h("details", {},
          h("summary", { text: "引擎提示“已弃用”的用法（" + r.deprecated.length + " 条）" }),
          h("pre", { class: "eg-pre", text: r.deprecated.join("\n") })) : null,
        note("详细日志在 engines\\checks\\" + r.version + "\\logs。"));
    }
    function jobEl(j) {
      if (!j) return null;
      const p = j.progress || {};
      const steps = p.steps || [];
      const cur = p.current != null && steps[p.current] ? steps[p.current] : null;
      const done = steps.filter((s) => s.status === "ok" || s.status === "fail").length;
      const what = (j.kind === "check" ? "检查 " : j.kind === "recheck" ? "重跑没通过的项 " : "升级到 ") + j.version;
      if (!j.finished) {
        const mins = Math.max(0, Math.round((Date.now() / 1000 - j.started) / 60));
        return h("div", { class: "eg-job" },
          h("div", { class: "eg-job-h" }, h("span", { class: "spin" }), h("b", { text: what }),
            h("span", { class: "set-d", text: "已 " + mins + " 分钟" })),
          h("div", { text: EG_STEP[j.step] || j.step }),
          steps.length && j.step !== "install" ? h("div", { class: "eg-bar" }, h("i", { style: "width:" + Math.round(100 * done / steps.length) + "%" })) : null,
          cur ? h("div", { class: "set-d", text: (p.current + 1) + " / " + steps.length + " · " + cur.label }) : null,
          h("div", { class: "set-actions" }, btn("停止", () => egPost("cancel", {}, "已停止"), "ghost danger-text")));
      }
      if (j.error) return h("div", { class: "eg-job" }, note(what + " 没有完成：" + j.error, "warn"));
      if (j.switched) return h("div", { class: "eg-job" }, note("检查通过，已自动切换到 " + j.version + "。新开的对话用它；前 " + TRIAL_STARTS + " 次启动算试用。", "ok"));
      if (j.kind === "upgrade" && j.verdict && j.verdict !== "pass") return h("div", { class: "eg-job" },
        note(j.version + " 的检查结论是「" + (VERDICT[j.verdict] || [0, j.verdict])[1] + "」，没有自动切换：看看报告里的「接下来可以」。", "warn"),
        h("div", { class: "set-actions" }, btn("看报告", () => showReport(j.version), "primary")));
      return null;
    }
    function verRow(i) {
      const c = i.check;
      const vd = c && VERDICT[c.verdict];
      const tag = i.active ? "正在用" : i.previous ? "上一个" : "";
      const acts = [];
      const busy = eg.job && !eg.job.finished;
      const can = c && (c.verdict === "pass" || c.verdict === "diffs");
      if (!i.active && !busy && (i.previous || can)) acts.push(btn(i.previous ? "回到这个版本…" : "切换到这个版本…", () => egSwitch(i), i.previous ? "ghost" : "primary"));
      if (!i.active && !busy && !i.previous && c && c.verdict === "partial") acts.push(btn("切换，暂停部分功能…", () => egSwitch(i, true), "ghost"));
      if (c) acts.push(btn("报告", () => showReport(i.version), "ghost"));
      if (!busy && !i.legacy) acts.push(btn(c ? "重新检查" : "检查", () => egPost("check", { version: i.version }, "开始检查 " + i.version), "ghost"));
      return h("div", { class: "eg-ver" },
        h("div", { class: "eg-ver-l" },
          h("code", { text: i.version }), tag ? h("span", { class: "state " + (i.active ? "ok" : "off"), text: tag }) : null,
          i.bad ? h("span", { class: "state bad", text: "不建议", title: i.bad }) : null,
          i.skipped ? h("span", { class: "state off", text: "已跳过" }) : null,
          h("span", { class: "set-d", text: c ? (vd ? vd[1] : c.verdict) + (c.finished ? " · " + CF.fullTime(c.finished * 1000) : "") : "还没检查过" })),
        h("div", { class: "set-inline" }, acts));
    }
    function engineSec() {
      if (egProblem) return sec("engine", "引擎（Claude Code）", note("读不到引擎信息：" + egProblem, "warn"), btn("重试", () => { egProblem = ""; loadEngine(); }));
      if (!eg) return sec("engine", "引擎（Claude Code）", note("正在读取…"));
      const busy = eg.job && !eg.job.finished;
      const out = [note("引擎版本是锁定的，不会自己更新。升级时新版本先装在旁边，用假模型免费检查一遍：通过就自动切换，有问题就停下来给你看；上一个版本会留着，随时能回去。")];
      if (eg.legacy && eg.active) out.push(note("现在的引擎还在旧位置 app\\，cc-free 下次启动时会自动搬到 engines\\，搬好之后才能升级。如果重开后还是这样，说明当时有引擎在用它（比如终端里开着 cc-free.bat），关掉再重开 cc-free 就行。", "warn"));
      if (!eg.npm) out.push(note("没找到 npm：要升级的话先安装 Node.js（nodejs.org），再重开 cc-free。", "warn"));
      if (eg.trial) out.push(note("试用中：" + eg.active + " 已正常启动 " + (eg.trial.starts || 0) + " / " + TRIAL_STARTS + " 次。连续 2 次启动失败会自动退回 " + (eg.previous || "上一个版本") + "。", "info"));
      if (eg.paused && eg.paused.length) out.push(note("已暂停（等 cc-free 适配 " + eg.active + "）：" + eg.paused.map((x) => x.label).join("、") + "。切换到检查通过的版本后自动恢复。", "warn"));
      if (ctx.nextEngine && ctx.nextEngine()) out.push(note("下一个新对话会用引擎 " + ctx.nextEngine() + "。", "info"));
      const L = egLatest;
      const chk = btn(L && L.busy ? "正在查…" : "检查更新", () => egLatestLoad(chk), "ghost");
      chk.disabled = !eg.npm || !!(L && L.busy);
      let info = "去 npm 看看有没有新版本（免费，不用 key，只连 npm）";
      if (L && L.error) info = "查不了：" + L.error;
      else if (L && L.latest) info = L.newer && L.newer.length ? "npm 上最新是 " + L.latest + "，比现在的新 " + L.newer.length + " 个版本" : "已经是最新版本（" + L.latest + "）";
      else if (eg.update) info = "有新版本 " + eg.update + "（" + (eg.prefs && eg.prefs.last_check ? CF.fullTime(eg.prefs.last_check * 1000) + " 查到" : "每天自动看一次") + "）";
      const log = h("a", { href: eg.changelog, target: "_blank", rel: "noopener noreferrer", text: "更新日志" });
      out.push(row("现在用的版本", "", h("code", { text: "Claude Code " + (eg.active || "（没有安装）") })));
      out.push(row("检查更新", info, h("div", { class: "set-inline" }, log, chk)));
      out.push(row("每天自动看一次新版本", "只问 npm 有没有新版本，有的话设置按钮上出一个小点；不下载、不连 Anthropic",
        seg([["on", "打开"], ["off", "关闭"]], eg.prefs && eg.prefs.auto_check === false ? "off" : "on", (v) => egPost("prefs", { auto_check: v === "on" }))));
      const target = (L && L.latest && L.newer && L.newer.length) ? L.latest : eg.update;
      if (target && !busy && !(eg.legacy && eg.active) && !eg.installed.some((i) => i.version === target)) {
        const skipped = eg.prefs && (eg.prefs.skip || []).includes(target);
        out.push(h("div", { class: "set-actions" }, btn("升级到 " + target + "…", () => egUpgrade(target), "primary"),
          skipped ? null : btn("跳过这个版本", () => egPost("skip", { version: target }, "以后不再提示 " + target), "ghost")));
      }
      out.push(jobEl(eg.job));
      if (eg.unknown && eg.unknown.length) out.push(note("这次运行中，引擎发来过 cc-free 不认识的：" + eg.unknown.map((u) => u.kind + " " + u.name).join("、") + "（已安全忽略或回绝；可能是新功能的线索）", "info"));
      if (eg.installed.length) {
        out.push(h("div", { class: "set-t rule-h", text: "装在这台电脑上的版本" }));
        eg.installed.forEach((i) => out.push(verRow(i)));
      }
      out.push(reportEl());
      return sec("engine", "引擎（Claude Code）", ...out);
    }

    /* ---- privacy: the engine's internet traffic goes through the gateway's egress guard (DESIGN 9r) ---- */
    let pv = null;
    async function loadPrivacy() {
      try { pv = await CF.api.get("/api/privacy"); } catch (e) { pv = { error: e.message || "读取失败" }; }
      render(true);
    }
    function privacySec() {
      const head = note("引擎的每个外网连接都要经过本地网关里的「出网守门」：连 Anthropic（anthropic.com、claude.ai、claude.com）和引擎自带的遥测、更新下载的一律挡下，其它网站原样放行（不解密、不记内容）。守门没开，引擎就不启动。");
      if (!pv) return sec("privacy", "隐私：不连 Anthropic", head, note("正在读取…"));
      if (pv.error) return sec("privacy", "隐私：不连 Anthropic", head, note("读不到守门状态：" + pv.error, "warn"));
      const g = pv.egress;
      const out = [head];
      if (!g || !g.on) out.push(note("运行中的网关没有出网守门（旧版本）：新对话的引擎不会启动。请在「本地网关」里重启网关。", "bad"));
      else {
        out.push(row("出网守门", "127.0.0.1:" + g.port + " · 挡下的域名 " + (g.domains || []).length + " 个（gateway\\egress.json 可以加）",
          h("span", { class: "state ok", text: "已开启" })));
        out.push(row("已拦截", g.blocked ? "最近：" + (g.recent || []).slice(0, 3).map((r) => r.host + "（" + r.n + " 次，" + CF.when(r.last * 1000) + "）").join("、") : "网关这次启动以来，引擎没有试过连 Anthropic 或遥测",
          h("b", { text: String(g.blocked || 0) + " 次" })));
        if (g.problem) out.push(note(g.problem, "warn"));
      }
      out.push(note("模型请求只发给你自己的服务商；引擎的新版本只从 npm 下载（npm 不属于 Anthropic）。每次升级检查都会实测新版本有没有连外网，连了就不让切换。", "info"));
      return sec("privacy", "隐私：不连 Anthropic", ...out);
    }

    function build() {
      const st = ctx.state() || { profiles: [] };
      const ps = st.profiles || [];
      const gw = st.gateway;
      const df = ctx.defaults();
      const out = [];

      const nperm = typeof Notification === "undefined" ? "none" : Notification.permission;
      out.push(sec("look", "外观",
        row("主题", "", seg([["system", "跟随系统"], ["light", "浅色"], ["dark", "深色"]], ctx.theme(), (v) => ctx.setTheme(v))),
        ctx.notify ? row("系统通知", nperm === "none" ? "这个窗口不支持系统通知"
          : nperm === "denied" ? "通知权限被拒绝了：在窗口右上角 … → 设置 → Cookie 和网站权限 → 通知 里允许 127.0.0.1，再回来打开"
          : "窗口不在前台时，对话完成或在等你确认，会弹一条 Windows 通知，点它就打开那个对话" + (nperm === "default" ? "（第一次会先问你要不要允许）" : ""),
        seg([["on", "打开"], ["off", "关闭"]], ctx.notify(), (v) => { ctx.setNotify(v); render(true); })) : null));

      out.push(sec("defaults", "新对话的默认设置",
        row("模型", "新对话一开始用哪个模型（只记在这个窗口里）",
          select(ps.map((p) => [p.id, p.name + (p.uncensored && !/uncensored/i.test(p.name) ? "（Uncensored）" : "")]), df.profile, ctx.setProfile, "默认模型档案"))));

      out.push(permSec());
      out.push(judgeSec());
      out.push(historySec());

      out.push(...modelSecs());
      out.push(connSec());
      out.push(memSec());
      out.push(expSec());
      out.push(promptSec());
      out.push(libSec());
      out.push(wsSec());

      if (gw) {
        const go = btn("检查 / 启动网关", async () => {
          go.disabled = true;
          CF.toast("正在检查网关…");
          try {
            const r = await ctx.ensureGateway();
            CF.toast(r && r.up ? "网关在运行" : "网关没有起来：" + ((r && r.error) || "未知原因"));
          } catch (e) { CF.toast(e.message || "检查失败"); }
          render(true);
        });
        out.push(sec("gateway", "本地网关",
          row("127.0.0.1:" + gw.port, gw.error || "把引擎的请求转给你的 API 服务商；只监听本机",
            h("div", { class: "set-inline" }, h("span", { class: "state " + (gw.up ? "ok" : "off"), text: gw.up ? "运行中" : "未运行" }), go))));
      } else {
        out.push(sec("gateway", "本地网关", note("没有配置本地网关，引擎直接连接你在启动器里设置的地址。")));
      }

      out.push(engineSec());
      out.push(privacySec());

      const eng = ctx.engine();
      out.push(sec("about", "关于",
        row("界面", "", h("code", { text: "cc-free GUI " + ((data && data.version) || st.version || "?") })),
        row("引擎", "当前对话用的版本" + (eng ? "" : "（开始一个对话后显示）") + "；升级和回退在上面的「引擎」里", h("code", { text: "Claude Code" + (eng ? " " + eng : "") })),
        data ? row("配置目录", "对话记录、引擎设置都在这里", h("code", { class: "wrap", text: data.home })) : null,
        st.work_dir ? row("默认工作目录", "新对话默认在这里工作", h("code", { class: "wrap", text: st.work_dir })) : null,
        st.can_quit && ctx.quit ? row("退出 cc-free", "停下所有对话和 cc-free 自己启动的本地网关，对话记录都会保留。关掉窗口也会这样退出。",
          btn("退出…", quit, "ghost danger-text")) : null));
      return out;
    }

    render(false);
    load();
    loadPerm();
    loadModels();
    loadConn();
    loadMem();
    loadJudge();
    loadExp();
    loadPrompt();
    loadLib();
    loadWs();
    loadEngine();
    loadPrivacy();
    if (focusSection && /^[a-z]+$/.test(focusSection)) {
      focusUntil = Date.now() + 2500;
      const stop = () => { focusUntil = 0; };          // the user scrolls or clicks: leave the position to them
      const el = bodyEl();
      if (el) { el.addEventListener("wheel", stop, { once: true, passive: true }); el.addEventListener("pointerdown", stop, { once: true }); }
      setTimeout(() => { const t = dlg.el.querySelector('[data-sec="' + focusSection + '"]'); if (t) t.scrollIntoView({ block: "start" }); }, 60);
    } else focusSection = null;
    return dlg;
  };
})();
