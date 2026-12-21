import test from "node:test";
import assert from "node:assert/strict";
import { projectLog, downstream } from "../src/features/canvas/episodeLedger.ts";
import { handoffChanges, sameShotInput } from "../src/features/canvas/handoffChanges.ts";

const shots = ["A","B","C"];
const graph = [
  ...shots.map(id => ({from:"board",to:id})),{from:"board",to:"AB"},
  {from:"C",to:"master"},{from:"board",to:"review"},{from:"board",to:"pin"}
];
const bound = ids => ({status:"ready", handoff: { decision:"produced", mode:"execute", inputs:[
  {nodeId:"board", artifact:"shot.list", status:"ready", contentHash:"before", shotHashes:Object.fromEntries(ids.map(k=>[k,k]))}]}});
const original = {status:"ready",type:"shot.list",contentHash:"before",shotHashes:{A:"A",B:"B",C:"C"}};
const saved={board:original,A:bound(["A"]),B:bound(["B"]),C:bound(["C"]),AB:bound(["A","B"]),
  pin:{status:"ready",handoff:{mode:"revision",inputs:[]}}};
test("selective reruns stop at verified per-shot handoffs, include both members of a pair",()=>{
  const edit=shots=>({status:"ready",contentHash:"updated",shotHashes:shots});
  const affected=hashes=>[...handoffChanges(graph,saved,{board:edit(hashes)})].sort();
  assert.deepEqual(affected({A:"A",B:"B",C:"new"}),["C","master","review"]);
  assert.deepEqual(affected({A:"A",B:"new",C:"C"}),["AB","B","review"]);
  assert.deepEqual(affected({A:"A",C:"C"}),["AB","B","review"]);
  assert.equal(sameShotInput(saved.A.handoff.inputs[0],{...original,needsUpdate:true}),false);
  assert.equal(sameShotInput(saved.A.handoff.inputs[0],{...original,status:"failed"}),false);
  assert.equal(sameShotInput({contentHash:"earlier"},original),false);
  assert.deepEqual([...downstream(new Set(graph),["C"])],["master"]);
});

function fixture() {
  const nodes=shots.map((id,i)=>({id,artifact:"shot.video",params:{shotNumber:i+1},shotIdentity:{id}}));
  const actor="林";
  const report={hashes:{...original.shotHashes},rows:shots.map((id,i)=>({
    id,number:i+1,continuous:i>0,cast:[actor],issues:[],props:{bag:"包"},
    facts:[{field:"holder",start:"林 · 右手",subject:"bag"}]
  }))};
  const results=structuredClone(saved);
  results.A.value={shotId:"A",visualReview:{model:"审片",verdict:"pass"}};
  results.A.handoff.motion={observedEnd:{林:{hand:"left",support:"seat",side:"right",expression:"smile"}}};
  const read=(busy=[])=>projectLog(report,nodes,results,new Set(graph),new Set(busy),"board");
  return {nodes,report,results,read};
}

test("one attributed end observation can flag the next opening without rewriting the board",()=>{
  const {read,report,results}=fixture();
  const before=structuredClone(report);
  const [a,b,c]=read();
  assert.equal(a.observations[0].text,"画右 · 左手 · 座面承重 · 微笑");
  assert.equal(b.issues[0].previous,1);
  assert.equal(b.issues[0].level,"check");
  assert.equal(c.issues.length,0);
  assert.deepEqual(report,before);
  assert.equal(read(["A"])[1].issues.length,0);
  report.rows[1].change="交接动作";
  assert.equal(read()[1].issues.length,0);
  report.rows[1].change=undefined;
  results.A.needsUpdate=true;
  assert.equal(read()[0].observations.length,0);
  results.A.needsUpdate=false;
  report.hashes.A="new";
  assert.equal(read()[1].issues.length,0);
});

test("a paired clip only supplies its last shot; clear visible facts only",()=>{
  const {nodes,results,read}=fixture();
  nodes[0].pairedShot={id:"B"};
  results.A.value.shotIds=["A","B"];
  results.A.handoff.inputs[0].shotHashes.B="B";
  assert.deepEqual(read().map(r=>r.observations.length),[0,1,0]);
  assert.equal(read()[2].issues[0].previous,2);
  results.A.value.visualReview.samplingIssues=["missing"];
  assert.equal(read()[2].issues.length,0);
});

test("image observations require a known actor and visible evidence; camera rejection is scoped",()=>{
  const {nodes,results,read}=fixture();
  nodes[0].artifact="shot.image";
  const obs={character:"林",propId:"bag",hand:"left",visibility:"visible"};
  results.A.value.visualReview.observedState=[obs,{...obs,visibility:"partial"},{...obs,character:"他人"}];
  assert.equal(read()[0].observations.length,1);
  assert.equal(read()[0].issues[0].level,"check");
  nodes[0].artifact="shot.video";
  results.A.value.visualReview={verdict:"reject",motionPolicy:"motion-audit/v2",
    findings:[{severity:"major",problem:"穿模"}]};
  assert.equal(read()[0].issues[0].level,"block");
  assert.equal(read()[1].issues.length,0);
});

test("independent continuity reports stay bound to the reviewed media and storyboard",()=>{
  const {nodes,results,read}=fixture();
  nodes.push({id:"review",artifact:"continuity.report"});
  results.B.contentHash="clip";
  results.B.value={video:"current.mp4"};
  results.review={status:"ready",handoff:{inputs:[
    {nodeId:"board",contentHash:"before"},{nodeId:"B",contentHash:"clip"}
  ]},value:{pairs:[{shotIds:["A","B"],shotNumbers:[1,2],visual:{mode:"clips",status:"revise",
    checks:[{shotNumber:2,subject:"林",observed:"衣服已湿",verdict:"mismatch"}],
    findings:[{shotId:"B",targetNodeId:"B",sourceMedia:"current.mp4",severity:"major",problem:"服饰不一致"}]}}]}};
  assert.equal(read()[1].observations[0].label,"场记核验");
  assert.ok(read()[1].issues.some(i => i.node==="B"));
  results.B.contentHash="other";
  assert.equal(read()[1].observations.length,0);
  assert.ok(!read()[1].issues.some(i => i.node==="B"));
});
