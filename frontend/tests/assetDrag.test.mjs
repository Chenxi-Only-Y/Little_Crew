import test from "node:test";
import assert from "node:assert/strict";
import { consumeAsset, dropMedia, finishAssetDrag, isAssetDrag, startAssetDrag } from "../src/features/canvas/assetDrag.ts";

const picture = {series:"demo", title:"车站", kind:"image",type:"scene.image",url:"/v1/workflow-media/" + "a".repeat(32) + ".png"};

test("只接受当前应用拖出的本系列媒体，结束后旧拖放不可重放", () => {
  const data = new Map();
  const transfer = {clearData:()=>data.clear(),setData:(k,v)=>data.set(k,v),getData:k=>data.get(k),get types(){return [...data.keys()]}};
  startAssetDrag(transfer, picture);
  assert.ok(isAssetDrag(transfer));
  assert.equal(consumeAsset({getData:()=>"untrusted"}),undefined);
  assert.deepEqual(consumeAsset(transfer),picture);
  assert.equal(consumeAsset(transfer),undefined);
  startAssetDrag(transfer, picture);
  finishAssetDrag();
  assert.ok(!isAssetDrag(transfer));
  assert.equal(dropMedia(picture,"other"),undefined);
  assert.equal(dropMedia({...picture,url:"https://example.org/a.png"},"demo"),undefined);
});

test("空白画布保留原类型，通用图片转首帧，音视频不自动派发", () => {
  const asset = row => dropMedia({...picture,...row},"demo");
  assert.equal(asset({}).artifact,"scene.image");
  assert.equal(asset({type:"canvas.image"}).artifact,"shot.image");
  assert.equal(asset({type:"character.anchor_set",characterId:"actor"}).edit.seriesAssetId,"actor");
  assert.equal(asset({kind:"video",type:"canvas.video"}),undefined);
  const video = asset({type:"canvas.video", kind:"video",url:picture.url.replace("png","mp4")});
  assert.equal(video.artifact,"shot.video");
  assert.equal(video.edit.adoptReference,true);
  assert.equal(video.edit.videoModel,undefined);
  assert.equal(asset({kind:"audio",type:"canvas.audio",url:picture.url.replace("png","wav")}).artifact,"shot.music");
});
