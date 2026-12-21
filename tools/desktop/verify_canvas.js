  // Installed only in the private, disposable test WebView.
  const inspectPage=()=>({buttons:all("button").filter(b=>b.offsetWidth).map(b=>b.ariaLabel||b.textContent.trim()).slice(-34),
    nodes:savedPlan()?.nodes.map(n=>[n.title,n.artifact,n.freeCreation]),files:all('input[type=file]').map(i=>[i.accept,i.disabled]),alerts:all('[role=alert]').map(n=>n.textContent)});
  const snapshot=()=>JSON.parse(localStorage.getItem("lc-engine-plan:"+board)||"{}");
  const savedPlan=()=>snapshot().plan;
  const selectCard=async title=>{
    const card=()=>btn("重命名产物："+title)?.closest(".react-flow__node");
    await waitFor(card,"找到节点 "+title);
    card().querySelector(".graph-card--engine").click();
    await tick(250);
    if (btn("输入")) {click("输入");await tick(100);}
  };
  const inject=(input,file)=>{
    assert(input && !input.disabled,"选择文件入口不可用");
    const files=new DataTransfer();
    files.items.add(file);
    input.files=files.files;
    input.dispatchEvent(new Event("change",{bubbles:true}));
  };
  const newProduct=async kind=>{
    const canvas=find('[aria-label^="工作画布"]');
    canvas.focus();
    canvas.dispatchEvent(new KeyboardEvent("keydown",{key:"Enter",bubbles:true,cancelable:true}));
    const product=()=>find('[data-product="'+kind+'"]');
    await waitFor(()=>btn("更多用途")||product(),"新建菜单");
    if(!product()) click("更多用途");
    await waitFor(product,kind);
    product().click();
  };
  const countEdges=n=>savedPlan()?.edges?.length===n && all(".react-flow__edge").length===n;
  await check("误传伪 PNG 不改变已有节点和接线",async()=>{
    const before=snapshot();
    await selectCard("图片");
    result.imageStep=inspectPage();
    const input=find('input[type=file][accept*="png"]');
    inject(input,new File(["这是一份文稿"],"原图.png",{type:"image/png"}));
    await waitFor(()=>find(".form-error[role=alert]"),"图片错误提醒");
    result.invalidImage=find(".form-error[role=alert]").textContent;
    assert(JSON.stringify(snapshot().edits)===JSON.stringify(before.edits) && countEdges(1),"伪图片污染画布");
  });
  const fill=(input,value)=>{
    assert(input && !input.disabled,"输入框不可编辑");
    const prototype=input instanceof HTMLInputElement?HTMLInputElement.prototype:HTMLTextAreaElement.prototype;
    Object.getOwnPropertyDescriptor(prototype,"value").set.call(input,value);
    input.dispatchEvent(new Event("input",{bubbles:true}));
  };
  await check("仅用当前节点再恢复连线取材",async()=>{
    const image=savedPlan().nodes.find(n=>n.artifact==="shot.image").id;
    click("仅用本节点");
    await waitFor(()=>snapshot().edits[image]?.inputMode==="manual","手动输入");
    assert(countEdges(1),"切换取材不能删除已有连线");
    click("沿连线取材");
    await waitFor(()=>snapshot().edits[image]?.inputMode!=="manual","恢复取材");
    assert(countEdges(1),"恢复取材后连线缺失");
  });
  await check("输入中文并切换参数面板，退格不删除节点",async()=>{
    const image=savedPlan().nodes.find(n=>n.artifact==="shot.image").id;
    const input=find(".engine-inline-prompt");
    fill(input,"傍晚的小站，蓝色风衣。");
    input.dispatchEvent(new KeyboardEvent("keydown",{key:"Backspace",bubbles:true,cancelable:true}));
    await waitFor(()=>snapshot().edits[image]?.sourceText==="傍晚的小站，蓝色风衣。","输入保存");
    click("模型参数");
    await tick(100);
    click("输入");
    await waitFor(()=>find(".engine-inline-prompt")?.value==="傍晚的小站，蓝色风衣。","面板回显");
    assert(savedPlan().nodes.length===2 && !btn("确认删除"),"误删节点");
  });
  await check("重命名空值禁止保存，修改前后不改变接线",async()=>{
    const rename=async (before,after)=>{
      click("重命名产物："+before);
      await waitFor(()=>find(".graph-rename-dialog input"),"重命名弹窗");
      const submit=()=>find('.graph-rename-dialog button[type=submit]');
      fill(find(".graph-rename-dialog input"),"  ");
      await tick(90);
      assert(submit()?.disabled,"空名称仍可提交");
      fill(find(".graph-rename-dialog input"),after);
      await waitFor(()=>submit() && !submit().disabled,"允许修改");
      submit().click();
      await waitFor(()=>btn("重命名产物："+after),"修改名称");
    };
    await rename("图片","渡口构图");
    await rename("渡口构图","图片");
    assert(countEdges(1),"改名不应删除连线");
  });
  await check("确认删除节点、关联线清除、撤销恢复",async()=>{
    const initial=savedPlan();
    click("删除节点");
    await waitFor(()=>btn("确认删除"),"确认删除");
    click("确认删除");
    await waitFor(()=>savedPlan().nodes.length===1 && countEdges(0),"移除节点和线");
    click("撤销");
    await waitFor(()=>savedPlan().hash===initial.hash && countEdges(1),"恢复节点和线");
  });
  await check("确认断线、撤销、重做、再恢复",async()=>{
    const initial=savedPlan();
    find(".react-flow__edge").dispatchEvent(new MouseEvent("dblclick",{button:0,bubbles:true,cancelable:true}));
    await waitFor(()=>find('[role="dialog"]') && btn("取消"),"断线对话框");
    const remove=all('[role="dialog"] button').find(b=>b.textContent.trim()==="删除连线");
    assert(remove,"确认断线按钮");
    remove.click();
    await waitFor(()=>countEdges(0),"断线");
    assert(savedPlan().nodes.length===2,"断线不能删除节点");
    click("撤销");
    await waitFor(()=>countEdges(1),"还原连线");
    click("重做");
    await waitFor(()=>countEdges(0),"重做断线");
    click("撤销");
    await waitFor(()=>countEdges(1) && savedPlan().hash===initial.hash,"恢复原图");
  });
  let final;
  const scriptInput=()=>btn("直接上传剧本产物")?.nextElementSibling;
  const manuscript="第一集 渡口\n### 01 外景 渡口 夜\n阿青：第一集的事情你还记得吗？\n### 02 内景 车厢 夜\n阿照：记得。";
  await check("直接上传两场无时间码原稿",async()=>{
    await newProduct("script.final");
    await tick(320);
    await selectCard("终稿剧本");
    result.scriptStep=inspectPage();
    await waitFor(()=>scriptInput() && savedPlan().nodes.length===3,"上传剧本按钮");
    final=savedPlan().nodes.find(n=>n.artifact==="script.final").id;
    inject(scriptInput(),new File([manuscript],"第一集.txt",{type:"text/plain"}));
    await waitFor(()=>snapshot().edits?.[final]?.textRevision,"剧本保存");
    assert(snapshot().results[final].value.scenes.length===2,"分场数量不匹配");
  });
  for (const [name,content,expected] of [
    ["第二集.txt",manuscript,"不一致"],
    ["附件.md","第二集 开场\n[场1] 灯塔\n小雨。","不一致"],
    ["混稿.txt",manuscript+"\n第三集 海边\n[场3] 小雨","不一致"],
    ["伪造.docx","这不是 Word 文件",""],
    ["空.txt","","非空"]
  ]) {
    await check("错误后保留原稿 · "+name,async()=>{
      const before=snapshot();
      assert(before.edits?.[final]?.textRevision,"应有原版本");
      const input=scriptInput();
      const prior=find(".form-error[role=alert]");
      const gone=prior?new Promise(resolve=>{
        const observer=new MutationObserver(()=>{if(!prior.isConnected){observer.disconnect();resolve();}});
        observer.observe(document.body,{childList:true,subtree:true});
        setTimeout(()=>{observer.disconnect();resolve();},500);
      }):Promise.resolve();
      inject(input,new File([content],name));
      await gone;
      await waitFor(()=>find(".form-error[role=alert]")?.textContent.includes(expected),"错误提示 "+name);
      const now=snapshot();
      assert(now.edits[final].textRevision===before.edits[final].textRevision &&
        JSON.stringify(now.results[final])===JSON.stringify(before.results[final]) &&
        now.plan.hash===before.plan.hash && !input.value,"错误后版本变化或文件选择未清空");
      (result.invalidFiles??={})[name]=find(".form-error[role=alert]").textContent;
    });
  }
  await check("同名文件纠错重传、切换页面再回来",async()=>{
    const old=snapshot().edits[final].textRevision;
    inject(scriptInput(),new File([manuscript.replace("渡口","白桥")],"附件.md"));
    await waitFor(()=>snapshot().edits[final].textRevision!==old && !find(".form-error[role=alert]"),"新版本");
    const before=snapshot();
    route("/settings");
    await waitFor(()=>find("#plugin-blender"),"离开画布");
    route("/workspace"+workspace);
    await waitFor(()=>find(".react-flow"),"重开画布");
    click("适应全部");
    await waitFor(()=>countEdges(1) && all(".graph-card--engine").length===3,"加载节点与连线");
    assert(snapshot().plan.hash===before.plan.hash && snapshot().edits[final].textRevision===before.edits[final].textRevision &&
      JSON.stringify(snapshot().results[final]).includes("白桥"),"重新打开未保留修正版");
  });
  await window.pywebview.api.finish(JSON.stringify({...result,current:null}));
  return;
