// Injected only in the disposable, offline WebView2 smoke-test application.
const project = "53ab651d-6dec-47e2-8a0b-aa03dff85e17";
const board = "test-episode";
const workspace = "?project=" + project + "&episode=" + board;
localStorage.setItem("lc-workspace-projects:2", JSON.stringify([{
  id: project, title: "前端验收", episodes: [{ id: board, code: "E01", title: "测试画布", template: "engine" }]
}]));
localStorage.setItem("lc-active-episode", workspace.slice(1));
localStorage.setItem("lc-editor-blender", "internal");
localStorage.setItem("lc-editor-openfilm", "internal");
localStorage.setItem("lc:project-editor:" + project, "openfilm");
const result = { checks: [], errors: [], width: innerWidth, height: innerHeight };
const find = selector => document.querySelector(selector);
const all = selector => [...document.querySelectorAll(selector)];
const tick = ms => new Promise(resolve => setTimeout(resolve, ms));
const assert = (condition, label) => { if (!condition) throw Error(label); };
const btn = label => all("button").find(el => el.textContent.trim() === label || el.ariaLabel === label);
const click = label => {
  const button = btn(label);
  assert(button && !button.disabled, label + "不可用");
  button.click();
};
async function waitFor(test, label) {
  const deadline = performance.now() + 4500;
  while (performance.now() < deadline) {
    if (test()) return;
    await new Promise(resolve => {
      const observer = new MutationObserver(done);
      const timer = setTimeout(done, 80);
      function done() { observer.disconnect(); clearTimeout(timer); resolve(); }
      observer.observe(document.body, { attributes: true, childList: true, subtree: true });
    });
  }
  throw Error(label + "超时");
}
async function check(name, action) {
  await window.pywebview.api.progress(JSON.stringify({ ...result, current: name }));
  try {
    await action();
    result.checks.push(name);
  } catch (error) { result.errors.push([name, String(error), location.pathname]); }
}
function route(target) {
  history.pushState({}, "", target);
  window.dispatchEvent(new PopStateEvent("popstate"));
}
function checkNav() {
  const buttons = all(".app-nav .app-nav-link, .app-nav .app-nav-primary").filter(b => b.offsetWidth);
  assert(buttons.length === 7, "导航数量 " + buttons.length);
  const rects = buttons.map(button => button.getBoundingClientRect());
  const middle = rects[3];
  assert(Math.abs(middle.x + middle.width / 2 - innerWidth / 2) < 0.6, "主操作未居中");
  assert(rects.every((r, i) => !i || r.left >= rects[i - 1].right), "导航重叠");
  assert(rects.at(-1).right < find(".tc-trigger").getBoundingClientRect().left, "任务中心重叠");
}
window.addEventListener("error", e => { if (e.message) result.errors.push(["error", e.message]); });
window.addEventListener("unhandledrejection", e => result.errors.push(["promise", String(e.reason)]));
window.addEventListener("pywebviewready", async () => {
  await check("插件与导航", async () => {
    await waitFor(() => find("#plugin-blender")?.textContent.includes("插件已启用"), "插件");
    assert(all(".extension-grid article").length === 4, "插件数量");
    checkNav();
  });
  await check("模型与备份页签", async () => {
    click("模型 API");
    await waitFor(() => btn("自定义模型 API"), "模型 API");
    await waitFor(() => find('option[value="bailian-native"]'), "百炼原生目录");
    const vendorSelect = find('option[value="bailian-native"]').parentElement;
    vendorSelect.value = "bailian-native";
    vendorSelect.dispatchEvent(new Event("change", { bubbles: true }));
    await waitFor(() => find('input[placeholder*="Workspace ID"]'), "业务空间");
    const workspaceInput = find('input[placeholder*="Workspace ID"]');
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set.call(workspaceInput, "ws-test");
    workspaceInput.dispatchEvent(new Event("input", { bubbles: true }));
    await waitFor(() => btn("获取可用模型")?.disabled === false, "获取模型入口");
    click("获取可用模型");
    await waitFor(() => all(".native-choice").length === 2, "模拟百炼目录");
    const searchInput = find('.native-search input');
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set.call(searchInput, "cinema");
    searchInput.dispatchEvent(new Event("input", { bubbles: true }));
    await waitFor(() => all(".native-choice").length === 1, "搜索模型");
    find(".native-choice button").click();
    await waitFor(() => all(".settings-video-capabilities input:checked").length === 3, "视频能力");
    result.nativeCatalog = true;
    click("自定义模型 API");
    await waitFor(() => find(".settings-provider-card"), "供应商");
    click("工作台备份");
    await waitFor(() => find('[data-settings-tab="workspace"]'), "工作台备份");
    click("外置服务");
  });
  await check("任务中心", async () => {
    click("任务中心");
    await waitFor(() => find(".tc-empty"), "任务空列表");
    click("关闭任务中心");
    await waitFor(() => !find(".tc-drawer"), "任务中心关闭");
  });
  await check("项目资产库", async () => {
    click("资产库");
    await waitFor(() => find(".series-library-body"), "资产库打开");
    assert(all(".series-library-types button").length >= 3, "资产分类");
    for (const label of ["本集", "本季", "全作品"]) {
      const option = all(".series-library-categories button").find(item => item.textContent === label);
      assert(option, label);
      option.click();
      await waitFor(() => option.ariaPressed === "true", label);
    }
    const close = find('.series-library-body')?.closest('[role=dialog]')?.querySelector('[aria-label="关闭"]');
    assert(close, "关闭资产库");
    close.click();
    await waitFor(() => !find(".series-library-body"), "资产库关闭");
  });
  await check("首页", async () => {
    route("/");
    await waitFor(() => find("#home-top"), "首页");
    assert(all("[data-home-screen]").length > 0, "首页分页");
    await waitFor(() => all(".home-pagination a").length === 1 + all("[data-home-screen]").length, "分页数量");
    checkNav();
  });
  await check("工作台与画布", async () => {
    route("/workspace" + workspace);
    await waitFor(() => find(".react-flow"), "画布");
    checkNav();
    const map = btn("小地图");
    const before = map.ariaPressed;
    click("小地图");
    await waitFor(() => map.ariaPressed !== before, "小地图切换");
    click("小地图");
    click("放大");
    click("适应全部");
    click("隐藏连线");
    await waitFor(() => btn("隐藏连线").ariaPressed === "true", "隐藏连线");
    click("隐藏连线");
    await waitFor(() => btn("隐藏连线").ariaPressed === "false", "恢复连线");
  });
  await check("自由文本节点与撤销重做", async () => {
    const canvas = find('[aria-label^="工作画布"]');
    canvas.focus();
    canvas.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true, cancelable: true }));
    await waitFor(() => find('[data-product="free.text"]'), "新建文字");
    find('[data-product="free.text"]').click();
    await waitFor(() => find(".graph-card--engine"), "节点创建");
    await waitFor(() => btn("撤销") && !btn("撤销").disabled, "允许撤销");
    click("撤销");
    await waitFor(() => !find(".graph-card--engine"), "节点撤销");
    click("重做");
    await waitFor(() => all(".graph-card--engine").length === 1, "节点重做");
  });
  await check("接线新建图片节点", async () => {
    const output = find('[aria-label^="连接下游"]');
    assert(output, "文字节点输出端口");
    output.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true, cancelable: true }));
    await waitFor(() => find('[data-product="free.image"]'), "下游用途选择");
    find('[data-product="free.image"]').click();
    await waitFor(() => all(".graph-card--engine").length === 2, "图片节点创建");
    const saved = JSON.parse(localStorage.getItem("lc-engine-plan:" + board) || "{}");
    result.link = { requested: saved.request?.links?.length, compiled: saved.plan?.edges?.length };
    assert(result.link.requested === 1 && result.link.compiled === 1, "连接信息未保存");
    click("适应全部");
    try { await waitFor(() => find(".react-flow__edge"), "自动接线"); }
    finally {
      result.link.visibility = document.visibilityState;
      result.link.rectangles = all(".react-flow__node").map(n => {
        const r = n.getBoundingClientRect();
        return [r.x, r.y, r.width, r.height, getComputedStyle(n).visibility];
      });
      result.link.count = all(".react-flow__edge").length;
    }
  });
  await check("双击连线取消删除", async () => {
    const edge = find(".react-flow__edge");
    assert(edge, "原连线");
    edge.dispatchEvent(new MouseEvent("dblclick", { button: 0, bubbles: true, cancelable: true }));
    await waitFor(() => btn("删除连线") && btn("取消"), "删除连线确认");
    click("取消");
    await waitFor(() => !btn("删除连线"), "取消删除连线");
    assert(all(".react-flow__edge").length === 1, "取消后保留原连线");
  });
  await check("删除节点需二次确认", async () => {
    click("删除节点");
    await waitFor(() => find('[role="dialog"]') && btn("取消"), "删除节点确认");
    click("取消");
    await waitFor(() => all(".graph-card--engine").length === 2 && !btn("取消"), "保留节点");
  });
  /* CANVAS_CHECKS */
  await check("角色设计技能与白底四视图", async () => {
    const canvas = find('[aria-label^="工作画布"]');
    canvas.focus();
    canvas.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true, cancelable: true }));
    await waitFor(() => btn("更多用途"), "更多用途");
    click("更多用途");
    await waitFor(() => find('[data-product="character.sheet"]'), "角色设定入口");
    find('[data-product="character.sheet"]').click();
    await waitFor(() => btn("差异化设定"), "角色设计技能");
    for (const choice of ["差异化设定", "四视图 · 清透", "四视图 · 梦幻", "常规"]) {
      click(choice);
      await waitFor(() => btn(choice)?.ariaPressed === "true", choice);
    }
    click("收起节点设置");
  });
  await check("小导展开与收起", async () => {
    click("唤醒小导");
    await waitFor(() => btn("展开到右侧"), "小导底栏");
    click("展开到右侧");
    await waitFor(() => btn("关闭小导"), "小导侧栏");
    assert(find(".director-input") && find(".react-flow"), "小导与画布应并存");
    assert(find(".graph-card--engine"), "引用需要画布节点");
    {
      const composer = find(".director-input");
      composer.focus();
      composer.textContent = "@";
      const selection = window.getSelection();
      selection.collapse(composer.firstChild, 1);
      composer.dispatchEvent(new InputEvent("input", { bubbles: true, data: "@" }));
      await waitFor(() => all(".director-mention-list [role=option]").length > 1, "引用节点");
      all(".director-mention-list [role=option]")[1].click();
      await waitFor(() => find(".director-inline-reference"), "引用标签");
      find(".director-reference-remove").click();
      await waitFor(() => !find(".director-inline-reference"), "删除引用");
      assert(!composer.textContent.includes("@"), "输入框残留@");
    }
    click("关闭小导");
    await waitFor(() => !find(".director-drawer"), "关闭小导");
  });
  await check("小导分工、会话纠正与撤回",async()=>{
    click("唤醒小导");
    await waitFor(()=>btn("展开到右侧"),"唤醒小导");
    click("展开到右侧");
    await waitFor(()=>btn("任务与反馈") && !btn("任务与反馈").disabled,"任务历史");
    click("任务与反馈");
    await waitFor(()=>find(".mission-history .mission-plan summary"),"分工列表");
    find(".mission-history .mission-plan summary").click();
    assert(find(".mission-plan").textContent.includes("站台剧本"),"未显示交付对象");
    click("纠正理解");
    await waitFor(()=>find(".mission-history textarea"),"纠正输入");
    const input=find(".mission-history textarea");
    Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype,"value").set.call(input,"保留对白");
    input.dispatchEvent(new Event("input",{bubbles:true}));
    await waitFor(()=>!btn("保存纠正")?.disabled,"保存纠正");
    click("保存纠正");
    await waitFor(()=>find(".mission-history").textContent.includes("本会话 · 保留对白"),"当前会话的纠正");
    click("撤回反馈");
    await waitFor(()=>find(".mission-history").textContent.includes("已撤回"),"撤回反馈");
    find(".mission-history").closest('[role="dialog"]').querySelector('[aria-label="关闭"]').click();
    await waitFor(()=>!find(".mission-history"),"关闭记录");
    click("关闭小导");
    await waitFor(()=>!find(".director-drawer"),"关闭小导");
  });
  await check("作品圣经保存并重开，预览不触发制作", async () => {
    click("唤醒小导");
    await waitFor(() => btn("展开到右侧"), "打开小导");
    click("展开到右侧");
    async function openBook() {
      await waitFor(() => btn("更多操作"), "小导更多");
      click("更多操作");
      await waitFor(() => btn("作品圣经"), "作品圣经入口");
      click("作品圣经");
      await waitFor(() => find(".story-panel textarea") && !btn("保存交接")?.disabled, "读取作品资料");
    }
    async function closeBook() {
      find('.story-modal [aria-label="关闭"]').click();
      await waitFor(() => !find(".story-panel"), "关闭圣经");
    }
    await openBook();
    const field = find(".story-panel textarea");
    Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value").set.call(field, "寻找失踪的邮差");
    field.dispatchEvent(new Event("input", { bubbles:true }));
    click("图谱");
    await waitFor(()=>btn("添加关系"),"图谱入口");
    click("添加关系");
    await waitFor(()=>find(".story-edge-edit textarea"),"图谱编辑");
    const subject=find(".story-edge-edit input"), object=find(".story-edge-edit textarea");
    for(const [input,text] of [[subject,"白塔"],[object,"邮差失踪"]]){
      Object.getOwnPropertyDescriptor(Object.getPrototypeOf(input),"value").set.call(input,text);
      input.dispatchEvent(new Event("input",{bubbles:true}));
    }
    click("预览影响");
    await waitFor(() => find(".story-panel footer")?.textContent.includes("预计影响"), "影响预览");
    click("保存交接");
    await waitFor(() => find(".story-panel footer")?.textContent.includes("已保存"), "保存交接");
    await closeBook();
    await openBook();
    assert(find(".story-panel textarea").value === "寻找失踪的邮差", "主线未持久化");
    click("图谱");
    await waitFor(()=>find(".story-link")?.textContent.includes("邮差失踪"),"关系未持久化");
    click("资料");
    await waitFor(()=>find(".story-semantic summary"),"检索入口");
    find(".story-semantic summary").click();
    await waitFor(()=>find(".story-semantic select")?.value==="off","默认未关闭外部检索");
    await closeBook();
    click("关闭小导");
    await waitFor(() => !find(".director-drawer"), "关闭小导");
  });
  await check("小导资料预览、确认和带出处检索", async () => {
    click("唤醒小导");
    await waitFor(() => btn("展开到右侧"), "打开资料对话");
    click("展开到右侧");
    try {
      await waitFor(() => btn("添加素材")?.disabled===false, "资料附件入口");
      const prior = all(".graph-card--engine").length;
      const input = find('input[type=file][accept*=".txt"][accept*="image/"]');
      const files = new DataTransfer();
      for (const name of ["作品总纲.md","角色设定.md"])
        files.items.add(new File(["## 01 约定\n白塔上的邮差保留了蓝色船票。\n## 小岚\n发色："+(name.includes("角色")?"黑色":"银色")], name, {type:"text/markdown"}));
      input.files=files.files;
      input.dispatchEvent(new Event("change",{bubbles:true}));
      await waitFor(()=>all(".director-attachment").length===2,"文档就绪");
      async function sendText(message) {
        const composer=find(".director-input");
        composer.focus();
        composer.textContent=message;
        composer.dispatchEvent(new InputEvent("input",{bubbles:true,data:message}));
        await waitFor(()=>btn("发送消息")?.disabled===false,"允许发送");
        await tick(100);
        click("发送消息");
      }
      await sendText("吸收");
      await waitFor(()=>btn("确认吸收")?.disabled===false,"确认吸收");
      click("确认吸收");
      await waitFor(()=>find(".director-drawer").textContent.includes("已保存并核对 2 份资料"),"回读资料");
      await sendText("/检索 船票");
      await waitFor(()=>find(".director-sources")?.textContent.includes("船票"),"检索命中");
      assert(all(".graph-card--engine").length===prior,"资料不应改动画布");
    } finally {
      if (btn("关闭小导")) click("关闭小导");
      await waitFor(()=>!find(".director-drawer"),"收起");
    }
  });
  await check("资料差异、采用设定和原文回查",async()=>{
    click("唤醒小导");
    await waitFor(()=>btn("展开到右侧"),"打开侧栏");
    click("展开到右侧");
    try {
      await waitFor(()=>btn("更多操作"),"打开资料");
      click("更多操作");
      await waitFor(()=>btn("作品圣经"),"圣经入口");
      click("作品圣经");
      await waitFor(()=>find(".story-panel textarea") && !btn("保存交接")?.disabled,"当前画布");
      click("资料");
      await waitFor(()=>btn("采用此项") && find(".document-study")?.textContent.includes("发色"),"待核对发色");
      click("采用此项");
      await waitFor(()=>btn("撤回采用"),"确认发色");
      const role=all(".document-study summary").find(s=>s.textContent.includes("岗位交接预览"));
      assert(role,"缺少岗位交接入口");
      role.click();
      await waitFor(()=>find('[aria-label="查看岗位资料"]'),"岗位交接");
      const source=find(".document-study article .study-source");
      source.click();
      await waitFor(()=>find(".study-lines [data-active=true]")?.textContent.includes("发色"),"原文定位");
      find(".study-reading").closest('[role="dialog"]').querySelector('[aria-label="关闭"]').click();
      await waitFor(()=>!find(".study-reading"),"关闭原文");
      click("撤回采用");
      await waitFor(()=>btn("采用此项") && !btn("撤回采用"),"撤回选择");
    } finally {
      if (find('.story-modal [aria-label="关闭"]')) find('.story-modal [aria-label="关闭"]').click();
      await waitFor(()=>!find(".story-panel"),"关闭资料");
      if(btn("关闭小导")) click("关闭小导");
      await waitFor(()=>!find(".director-drawer"),"关闭对话");
    }
  });
  await check("小导识别 Word 正文并导入分场剧本到已有终稿",async()=>{
    const canvas=find('[aria-label^="工作画布"]');
    const savedBoard=()=>JSON.parse(localStorage.getItem("lc-engine-plan:"+board)||"{}");
    const before=savedBoard().plan.nodes.length;
    canvas.focus();
    canvas.dispatchEvent(new KeyboardEvent("keydown",{key:"Enter",bubbles:true,cancelable:true}));
    await waitFor(()=>btn("更多用途") || find('[data-product="script.final"]'),"更多用途");
    if (!find('[data-product="script.final"]')) click("更多用途");
    await waitFor(()=>find('[data-product="script.final"]'),"添加终稿");
    find('[data-product="script.final"]').click();
    await waitFor(()=>savedBoard().plan.nodes.length===before+1,"终稿已建");
    const initial=savedBoard().plan;
    const finalId=initial.nodes.find(n=>n.artifact==="script.final").id;
    if (btn("收起节点设置")) click("收起节点设置");
    click("唤醒小导");
    await waitFor(()=>btn("展开到右侧"),"打开对话");
    click("展开到右侧");
    try {
      await waitFor(()=>btn("添加素材")?.disabled===false,"上传入口");
      const input=find('input[type=file][accept*=".txt"][accept*="image/"]');
      const files=new DataTransfer();
      assert([".doc",".docx",".pdf",".txt",".md",".xlsx",".pptx"].every(ext=>input.accept.split(",").includes(ext)),"文档类型缺失");
      const bytes=Uint8Array.from(atob("__LOCAL_WORD_SAMPLE__"),c=>c.charCodeAt(0));
      const library="__IMPORT_SOURCE__"==="library";
      const fileName=library?"第一季_第001集_本集剧本.docx":"本集剧本.docx";
      files.items.add(new File([bytes],fileName,{type:"application/vnd.openxmlformats-officedocument.wordprocessingml.document"}));
      input.files=files.files;
      input.dispatchEvent(new Event("change",{bubbles:true}));
      await waitFor(()=>btn("查看正文 "+fileName)?.disabled===false,"剧本附件可核对");
      click("查看正文 "+fileName);
      await waitFor(()=>find('[aria-label="识别正文"]')?.value.includes("白塔"),"Word 正文读取");
      click("保留正文");
      await waitFor(()=>!find('[aria-label="识别正文"]'),"关闭文档");
      async function sendScript(message) {
        const inputText=find(".director-input");
        inputText.focus();
        inputText.textContent=message;
        inputText.dispatchEvent(new InputEvent("input",{bubbles:true,data:message}));
        await waitFor(()=>btn("发送消息")?.disabled===false,"可发送剧本");
        await tick(120);
        click("发送消息");
      }
      if (library) {
        await sendScript("吸收");
        await waitFor(()=>btn("确认吸收")?.disabled===false,"待入库");
        click("确认吸收");
        await waitFor(()=>find(".director-drawer").textContent.includes("已保存并核对 1 份资料"),"剧本入库");
        assert(!all(".director-attachment").length,"剧本附件应已清空");
      }
      await sendScript(library?"从资料库采用本集剧本":"本集剧本");
      await waitFor(()=>btn("采用为终稿")?.disabled===false,"显示原文确认卡");
      assert(find(".director-drawer").textContent.includes("2 场 · 2 句对白"),"分场或对白不匹配");
      if (library) {
        await sendScript("取消这张待确认卡");
        await waitFor(()=>!btn("采用为终稿") && find(".director-drawer").textContent.includes("已撤回"),"旧卡已撤回");
        assert(!savedBoard().edits?.[finalId]?.textRevision,"撤回不应写入终稿");
        await sendScript("从资料库采用本集剧本");
        await waitFor(()=>btn("采用为终稿")?.disabled===false,"重新选择原稿");
        await sendScript("从资料库采用本集剧本");
        await waitFor(()=>find(".director-drawer").textContent.includes("旧卡已失效"),"替换旧卡");
        assert(all(".director-proposal button").filter(b=>b.textContent.trim()==="采用为终稿").length===1,"仅最新卡片可以确认");
        result.scriptWithdrawal=true;
      }
      click("采用为终稿");
      await waitFor(()=>all(".director-proposal").some(n=>n.textContent.includes("已应用")),"收到剧本回执");
      const saved=savedBoard();
      result.scriptImport={library,before:initial.nodes.length,after:saved.plan.nodes.length,
        visible:all(".graph-card--engine").length,unchanged:JSON.stringify(initial)===JSON.stringify(saved.plan),
        scenes:saved.results?.[finalId]?.value?.scenes?.length};
      assert(result.scriptImport.unchanged,"导入不应重建节点或改变接线");
      assert(result.scriptImport.scenes===2 && saved.results[finalId].textRevision===saved.edits[finalId].textRevision,
        "原画布未保存终稿和对应版本");
      click("适应全部");
      await waitFor(()=>all(".graph-card--engine").some(node=>node.textContent.includes("白塔")),"已有终稿节点显示原文");
    } finally {
      if(btn("关闭小导")) click("关闭小导");
      await waitFor(()=>!find(".director-drawer"),"关闭导入");
    }
  });
  await check("小导上传 4K 透明图片并保留分辨率", async () => {
    click("唤醒小导");
    try {
      const selector = 'input[type=file][accept*=".txt"][accept*="image/"]';
      await waitFor(() => find(selector), "小导附件入口");
      const canvas = document.createElement("canvas");
      canvas.width = 3840;
      canvas.height = 2160;
      const ctx = canvas.getContext("2d");
      const patch = ctx.createImageData(3840, 900);
      for (let i = 0; i < patch.data.length; i += 65536)
        crypto.getRandomValues(patch.data.subarray(i, i + 65536));
      ctx.putImageData(patch, 0, 0);
      const png = await new Promise(resolve => canvas.toBlob(resolve, "image/png"));
      result.uploadBytes = png.size;
      assert(png.size > 9 * 1024 ** 2 && png.size <= 32 * 1024 ** 2, "测试图片大小不符合要求");
      const transfer = new DataTransfer();
      transfer.items.add(new File([png], "验收4K.png", { type: "image/png" }));
      const input = find(selector);
      input.files = transfer.files;
      input.dispatchEvent(new Event("change", { bubbles: true }));
      await waitFor(() => btn("移除 验收4K.png"), "4K 附件");
      click("移除 验收4K.png");
    } finally {
      if (btn("收起小导")) click("收起小导");
      await waitFor(() => !find(".director-drawer"), "收起小导");
    }
  });
  await check("小导添加 32 份附件和长篇单集剧本", async () => {
    click("唤醒小导");
    try {
      const selector = 'input[type=file][accept*=".txt"][accept*="image/"]';
      await waitFor(() => find(selector) && btn("添加素材")?.disabled === false, "附件入口就绪");
      const transfer = new DataTransfer();
      for (let i = 0; i < 32; i++) {
        const body = i === 0 ? "[场1] 车站\n" + "车站的灯。".repeat(4000) : "段落" + i;
        transfer.items.add(new File([body], "附件" + i + ".txt", { type: "text/plain" }));
      }
      const input = find(selector);
      input.files = transfer.files;
      input.dispatchEvent(new Event("change", { bubbles: true }));
      await waitFor(() => all(".director-attachment").length === 32 && btn("移除 附件31.txt")?.disabled === false, "完整附件列表");
      assert(btn("移除 附件0.txt") && btn("移除 附件31.txt"), "首尾附件缺失");
      for (let i = 31; i >= 0; i--) click("移除 附件" + i + ".txt");
      await waitFor(() => !find(".director-attachment"), "清理临时附件");
    } finally {
      if (btn("收起小导")) click("收起小导");
      await waitFor(() => !find(".director-drawer"), "收起小导");
    }
  });
  await check("小导草稿切换视图保留", async () => {
    click("唤醒小导");
    await waitFor(() => find(".director-input"), "小导输入");
    const composer = find(".director-input");
    composer.focus();
    composer.textContent = "仅测试草稿，不发送";
    composer.dispatchEvent(new InputEvent("input", { bubbles: true, data: composer.textContent }));
    click("展开到右侧");
    await waitFor(() => btn("切换到底部对话"), "侧栏");
    assert(find(".director-input").textContent.includes("仅测试草稿"), "侧栏草稿丢失");
    click("切换到底部对话");
    await waitFor(() => btn("收起小导"), "底栏");
    assert(find(".director-input").textContent.includes("仅测试草稿"), "底栏草稿丢失");
    click("收起小导");
    await waitFor(() => !find(".director-drawer"), "收起");
  });
  await check("空白预演台", async () => {
    route("/workspace/previs" + workspace);
    await waitFor(() => find(".previs-page"), "预演台");
    checkNav();
  });
  await check("空时间线禁止导出", async () => {
    route("/workspace/editing" + workspace);
    await waitFor(() => find(".timeline-workspace"), "剪辑台");
    await tick(150);
    checkNav();
    assert(find(".app-nav-action .app-nav-primary")?.disabled, "空白时间线导出可用");
  });
  await check("剪辑台选择 4K 60 fps", async () => {
    const controls = () => all(".timeline-output select");
    assert(controls()[0]?.value === "1080p" && controls()[1]?.value === "24", "默认导出规格错误");
    for (const [index, value] of [[0, "2160p"], [1, "60"]]) {
      controls()[index].value = value;
      controls()[index].dispatchEvent(new Event("change", { bubbles: true }));
      await tick(90);
    }
    assert(controls()[0].value === "2160p" && controls()[1].value === "60", "导出设置丢失");
    assert(find(".app-nav-action .app-nav-primary")?.disabled, "空时间线导出门禁被绕过");
  });
  await check("失效项目不跨项目", async () => {
    route("/workspace?project=deleted&episode=deleted");
    await waitFor(() => btn("资产库")?.disabled, "资产库保护");
    assert(!find(".timeline-workspace"), "残留旧时间线");
  });
  const works = () => JSON.parse(localStorage.getItem("lc-workspace-projects:2"));
  const field = (label, value) => {
    const control = all('[role="dialog"] label').find(x => x.textContent.startsWith(label))?.querySelector("textarea,input");
    assert(control, "缺少表单字段 " + label);
    Object.getOwnPropertyDescriptor(Object.getPrototypeOf(control), "value").set.call(control, value);
    control.dispatchEvent(new Event("input", { bubbles: true }));
  };
  const menu = async () => {
    const toggle = find(".workspace-project-toggle");
    assert(toggle, "项目入口");
    if (!find("#workspace-projects:popover-open")) toggle.click();
    await waitFor(() => find("#workspace-projects:popover-open"), "作品列表");
  };
  await check("创建作品与首集", async () => {
    find(".workspace-empty-canvas button").click();
    await waitFor(() => btn("创建"), "新建作品");
    field("作品名称", "验收作品");
    field("作品根目录", "test-work-root");
    field("季名称", "启航");
    field("首集名称", "渡口");
    await tick(80);
    click("创建");
    await waitFor(() => works().length === 2 && find(".react-flow"), "创建作品");
    const work = works()[1];
    assert(work.title === "验收作品" && work.seasons[0].title === "启航", "作品或季名");
    assert(work.workspaceRoot === "test-work-root" && work.workspaceLayout === "work", "绑定作品根目录");
    assert(work.episodes[0].code === "E01" && work.episodes[0].title === "渡口", "首集");
  });
  await check("同季新增与跨季重号", async () => {
    await menu();
    click("在启航新建单集");
    await waitFor(() => btn("创建"), "新集");
    assert(!find(".workspace-folder-input"), "新集沿用作品根目录");
    field("单集名称", "海面");
    await tick(80);
    click("创建");
    await waitFor(() => works()[1].episodes.length === 2, "添加第二集");
    await menu();
    click("在验收作品新建季");
    await waitFor(() => btn("创建"), "新季");
    assert(!find(".workspace-folder-input"), "新季沿用作品根目录");
    field("季名称", "归航");
    field("首集名称", "灯塔");
    await tick(80);
    click("创建");
    await waitFor(() => works()[1].episodes.length === 3, "创建第二季");
    const work = works()[1];
    assert(work.episodes.map(x => x.code).join() === "E01,E02,S02-E01" && work.seasons[1].title === "归航", "本季编号");
    assert(works()[0].episodes[0].id === board, "旧作品画布");
  });
  await check("季改名保留画布", async () => {
    const before = works()[1];
    await menu();
    click("重命名启航");
    await waitFor(() => find('[role="dialog"] textarea'), "重命名");
    field("季名称", "起航");
    await tick(60);
    find('[role="dialog"] form').requestSubmit();
    await waitFor(() => works()[1].seasons[0].title === "起航", "保存季名");
    assert(JSON.stringify(works()[1].episodes) === JSON.stringify(before.episodes), "改名不改ID");
    if (find("#workspace-projects:popover-open")) find("#workspace-projects").hidePopover();
  });
  await check("小导操作范围与本季边界", async () => {
    click("唤醒小导");
    await waitFor(() => btn("展开到右侧"), "小导底栏");
    click("展开到右侧");
    await waitFor(() => btn("操作范围") && !btn("操作范围").disabled, "范围菜单");
    assert(find(".director-project").textContent.includes("归航"), "小导显示本季");
    click("操作范围");
    const options = all('.director-composer-menu:popover-open .director-menu-option');
    assert(options.length === 5, "五种范围");
    options[2].click();
    await waitFor(() => btn("操作范围").textContent.includes("本季"), "选定本季");
    await waitFor(() => btn("整季统筹") && !btn("整季统筹").disabled, "整季统筹");
    click("整季统筹");
    await waitFor(() => find(".season-row"), "统筹列表");
    assert(all(".season-row").length === 1 && find(".season-row").textContent.includes("灯塔"), "不混入第一季");
    click("返回对话");
  });
  await check("小导跨季切换不移动工作台", async () => {
    await waitFor(() => find("#director-canvas-selector"), "画布选择器");
    find("#director-canvas-selector").click();
    const rows = all('.director-canvas-popover:popover-open button');
    const other = rows.find(b => b.textContent.includes("海面"));
    assert(other, "第一季第二集");
    other.click();
    await waitFor(() => find(".director-project")?.textContent.includes("起航") && btn("整季统筹") && !btn("整季统筹").disabled, "切换对话");
    assert(find(".workspace-current-episode").textContent.includes("灯塔"), "原画布保留");
    click("整季统筹");
    await waitFor(() => all(".season-row").length === 2, "第一季两集");
    assert(!find(".director-season").textContent.includes("灯塔"), "第一季不含第二季");
    click("返回对话");
    await tick(180);
  });
  await window.pywebview.api.finish(JSON.stringify({ ...result, current: null }));
});
