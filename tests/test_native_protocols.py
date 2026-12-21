"""Offline contract checks. The fixtures never address a real account."""
import base64
from io import BytesIO
import json
import shutil

import pytest
from PIL import Image

from little_crew.agent import native_text as chat
from little_crew.agent.llm import LlmClient
from little_crew.api import provider_settings as settings
from little_crew.models.custom_providers import _model_spec, _provider_base
from little_crew.models.native_protocols import FAMILIES, T, I, V, IM, SPEECH
from little_crew.runtime import canvas_models, model_gateway, native_http as net, native_media
from little_crew.runtime.director_dialogue import _stream
from little_crew.runtime.engine_canvas import build_engine_plan, engine_workflow
from little_crew.runtime.native_video import Video

BASE = "https://ws-test.cn-beijing.maas.aliyuncs.com/api/v1"


def provider(wire, models, pid="studio"):
    return settings._normalize(dict(id=pid, protocol=wire, apiKeyEnv="PROJECT_TEST_API_KEY",
        baseUrl=BASE if wire.startswith("bailian") else FAMILIES[wire].base or "https://test.invalid/openai/v1",
        models=models), providers=[])


@pytest.fixture
def configured(tmp_path, monkeypatch):
    monkeypatch.setenv("PROJECT_TEST_API_KEY", "test-placeholder")
    monkeypatch.setenv("LITTLE_CREW_PROVIDERS_FILE", str(tmp_path / "providers.json"))
    def configure(p):
        (tmp_path / "providers.json").write_text(json.dumps({"providers": [p]}), "utf8")
    configure(provider("bailian.native", [
        dict(id="writer", task="text.complete", capability={"supports_reference_image": True}),
        dict(id="picture", task=IM), dict(id="clip", task=T, capability={"video_modes": [T,I,V]}),
        dict(id="narrate", task=SPEECH)]))
    return configure


@pytest.mark.parametrize("wire", FAMILIES)
def test_declared_tasks_load(wire):
    data = _provider_base(provider(wire, [dict(id=f"model-{i}", task=task)
                                          for i,task in enumerate(FAMILIES[wire].tasks)]))
    for row in data["models"]:
        model = _model_spec(data, row)
        backend = model.backends[0]
        assert backend.wire_protocol == wire and backend.request_model == row["id"]
        assert model.model_id == "studio:" + row["id"]
        if row["task"].startswith("video"):
            assert row["task"] in model_gateway.video_adapter(model, backend).modes


def test_directory_and_region(monkeypatch):
    calls = []
    def fetch(url, headers):
        calls.append(url)
        assert headers["Authorization"] == "Bearer offline"
        if len(calls)==1:
            return {"output": {"total": 2, "models": [{"model":"script","capabilities":["TG","VU"]}]}}
        return {"output":{"total":2, "models":[{"model":"new-video","name":"Display","capabilities":["VG"],
            "inference_metadata":{"request_modality":["Text","Video","Image"],"response_modality":["Video"]}}]}}
    monkeypatch.setattr(settings, "_fetch", fetch)
    args = dict(baseUrl=BASE, protocol="bailian.native", apiKey="offline")
    result = settings.probe_models(args)
    assert result["models"] == ["script", "new-video"]
    assert result["details"]["new-video"]["videoModes"] == [T, I, V]
    assert result["details"]["script"]["supportsVision"]
    assert len(calls) == 2 and calls[1].startswith(BASE+"/models?page_no=2")
    assert settings.probe_models(dict(args, baseUrl=BASE.replace("aliyuncs.com","example.org")))["ok"] is False
    assert len(calls) == 2


def test_directory_does_not_loop(monkeypatch):
    monkeypatch.setattr(settings, "_fetch", lambda *_: {"output":{"models":[{"model":"duplicate"}], "total":2}})
    assert not settings.probe_models(dict(baseUrl=BASE,protocol="bailian.native"))["ok"]


@pytest.mark.parametrize("wire", chat.STRUCTURED)
def test_tool_exchange_and_vision(wire):
    body = {"messages":[{"role":"system", "content":"instructions"},
        {"role":"user","content":[dict(type="image_url",image_url={"url":"data:image/png;base64,YQ=="})]},
        {"role":"assistant","tool_calls":[dict(id="tool_a",function=dict(name="read",arguments="{}"))]},
        {"role":"tool","tool_call_id":"tool_a","content":"safe state"}],
        "tools":[dict(type="function", function=dict(name="read",parameters={"type":"object"}))]}
    encoded = chat.encode(wire,body,"fixture")
    text = json.dumps(encoded)
    assert all(x in text for x in ("instructions","safe state","read","YQ=="))
    if wire in chat.GOOGLE:
        raw={"candidates":[{"content":{"parts":[{"thought":True,"text":"hidden"},
             {"functionCall":{"name":"read","args":{}},"thoughtSignature":"opaque"}]}}]}
    elif wire == chat.ANTHROPIC:
        raw={"content":[dict(type="tool_use",name="read",id="id",input={})]}
    elif wire == chat.BEDROCK:
        raw={"output":{"message":{"content":[dict(toolUse=dict(toolUseId="id",name="read",input={}))]}}}
    else:
        raw={"output":[dict(type="function_call",name="read",call_id="id",arguments="{}")]}
    reply=chat.decode(wire,raw)["choices"][0]["message"]
    assert not reply["content"] and reply["tool_calls"][0]["function"]["name"]=="read"


@pytest.mark.parametrize("wire", ["openai.responses","google.native","bedrock.native","anthropic.messages"])
def test_llm_and_director_round(configured, wire, monkeypatch):
    if wire=="anthropic.messages":
        configured(dict(id="studio",protocol=wire,baseUrl="https://test.invalid",apiKeyEnv="PROJECT_TEST_API_KEY",
                        models=[dict(id="writer",task="text.complete")]))
        client=LlmClient("writer",max_retries=0)
        obj={"content":[dict(type="text",text="OK")]}
    else:
        configured(provider(wire,[dict(id="writer",task="text.complete")]))
        client=LlmClient("studio:writer",max_retries=0)
        obj=({"output":[dict(type="message",content=[dict(type="output_text",text="OK")])]} if wire=="openai.responses"
             else {"candidates":[{"content":{"parts":[{"text":"OK"}]}}]} if wire=="google.native"
             else {"output":{"message":{"content":[{"text":"OK"}]}}})
    def response(request, **options):
        assert "test-placeholder" not in request.full_url
        assert "test-placeholder" not in request.data.decode()
        assert "test-placeholder" in str(request.header_items())
        return BytesIO(json.dumps(obj).encode())
    monkeypatch.setattr("little_crew.net.urlopen",response)
    assert client.chat("hello").text=="OK"
    assert list(_stream(client,[{"role":"user","content":"hello"}]))[-1]["content"]=="OK"


@pytest.mark.parametrize("artifact,field,value",[
    ("shot.video","videoModel","registry-video:studio:clip"),
    ("shot.voice","voiceModel","registry-audio:studio:narrate"),
    ("shot.image","imageService","registry-image:studio:picture"),
])
def test_native_workflow_requires_confirmation(configured,artifact,field,value):
    node=dict(id="probe",artifact=artifact,position={"x":1,"y":1})
    if artifact!="shot.voice":
        node["shotNumber"]=1
    req={"manual":True,"additions":[node]}
    plan=build_engine_plan(req)
    target=plan["nodes"][-1]["id"]
    payload=dict(plan=req,confirmedHash=plan["hash"],target=target,
                 edits={target:{field:value,"inputMode":"manual","sourceText":"夜间站台"}})
    with pytest.raises(ValueError,match="先确认"):
        engine_workflow(payload)
    _, graph=engine_workflow(dict(payload,confirmModelUse=True))
    assert graph["nodes"][-1]["params"][field]==value


def test_bailian_multimodal_and_oss(configured,monkeypatch,tmp_path):
    backend=canvas_models.registered_image_backend("registry-image:studio:picture","render",1)
    photo=tmp_path/"source.png"
    Image.new("RGB",(320,320)).save(photo)
    source=base64.b64encode(photo.read_bytes()).decode()
    def respond(url,headers,body=None):
        if "/uploads?" in url:
            return {"data":dict(upload_dir="user",upload_host="https://bucket.oss-cn-beijing.aliyuncs.com",
                oss_access_key_id="temporary",signature="signature",policy="temporary",
                x_oss_object_acl="private",x_oss_forbid_overwrite="true")}
        assert url.startswith(BASE)
        if "multimodal-generation" in url:
            if body["model"]=="narrate":
                return {"output":{"audio":{"url":"https://media.invalid/example"}}}
            assert body["input"]["messages"][0]["content"][0]["image"].startswith("data:image/")
            return {"output":{"choices":[{"message":{"content":[{"image":source}]}}]}}
        assert body["model"]=="clip" and body["parameters"]["reference_task_type"]=="reference"
        assert body["input"]["media"][1]["url"].startswith("oss://user/")
        assert headers["X-DashScope-OssResourceResolve"]=="enable"
        return {"output":{"task_id":"job"}}
    monkeypatch.setattr(net,"call",respond)
    def transfer(url,headers=None,*args,**kw):
        assert not headers or "Authorization" not in headers
        return b"audio"
    monkeypatch.setattr(net,"transfer",transfer)
    with Image.open(native_media.image(backend,"rain","512x512",[photo],tmp_path/"out.png")) as out:
        assert out.size==(320,320)
    voice=canvas_models.audio_backend("registry-audio:studio:narrate")
    assert native_media.audio_bytes(voice,"hello","voice")==b"audio"
    video=Video("bailian.native","clip")
    opts=video.request_body("clip","",5,(1280,720),image_count=1)
    (tmp_path/"source.mp4").write_bytes(b"media")
    assert video.submit(BASE,"offline","rain",opts,[photo],tmp_path/"source.mp4",False)=="job"


@pytest.mark.parametrize("wire,receipt,result", [
    ("bailian.native",{"output":{"task_id":"job"}},{"output":{"task_status":"SUCCEEDED","video_url":"url"}}),
    ("ark.native",{"id":"job"},{"status":"succeeded","content":{"video_url":"url"}}),
    ("runway.native",{"id":"job"},{"status":"SUCCEEDED","output":["url"]}),
    ("vidu.native",{"task_id":"job"},{"state":"success","creations":[{"url":"url"}]}),
    ("kling.native",{"data":{"task_id":"job"}},{"data":{"task_status":"succeed","task_result":{"videos":[{"url":"url"}]}}}),
    ("zhipu.native",{"id":"job"},{"task_status":"SUCCESS","video_result":[{"url":"url"}]}),
    ("xai.native",{"request_id":"job"},{"status":"done","video":{"url":"url"}}),
    ("luma.native",{"id":"job"},{"state":"completed","assets":{"video":"url"}}),
    ("siliconflow.native",{"requestId":"job"},{"status":"Succeed","results":{"videos":[{"url":"url"}]}}),
    ("openai.native",{"id":"job"},{"status":"completed"}),
    ("minimax.native",{"task_id":"job"},{"status":"Success","file_id":"file"}),
    ("google.native",{"name":"models/fixture/operations/job"},{"done":True,
        "response":{"generateVideoResponse":{"generatedSamples":[{"video":{"uri":"url"}}]}}}),
    ("replicate.native",{"id":"job"},{"status":"succeeded","output":"url"}),
    ("fal.native",{"request_id":"job"},{"status":"COMPLETED","video":{"url":"url"}})
])
def test_async_protocols(wire, receipt, result, monkeypatch):
    adapter=Video(wire,"fixture")
    queue=[receipt,result]
    if wire=="minimax.native":
        queue.append({"file":{"download_url":"url"}})
    if wire=="fal.native":
        queue.append(result)
    def call(url, headers, body=None):
        assert url.startswith("https://test.invalid/") and "fake-secret" not in url
        return queue.pop(0)
    monkeypatch.setattr(net,"call",call)
    opts=adapter.request_body("fixture","",4,(1280,720),image_count=0)
    base="https://test.invalid"
    task=adapter.submit(base,"fake-secret","sample",opts,[],None,False)
    assert task=="job"
    url=adapter.poll(base,"fake-secret",task,False)
    assert url==("https://test.invalid/videos/job/content" if wire=="openai.native" else "url") and not queue


@pytest.mark.requires_ffmpeg
def test_download_failure_retrieves_without_new_submit(configured,monkeypatch,tmp_path):
    from little_crew.runtime.node_workflow_media import ffmpeg_run
    if not (ffmpeg:=shutil.which("ffmpeg")):
        pytest.skip("FFmpeg needed")
    selection="registry-video:studio:clip"
    model, backend, _=canvas_models.registered_video_backend(selection)
    receipts=[]
    posts=[]
    def call(url,headers,body=None):
        if body:
            posts.append(body)
            return {"output":{"task_id":"original"}}
        assert url.endswith("/tasks/original")
        return {"output":{"task_status":"SUCCEEDED","video_url":"https://cdn.invalid/media"}}
    monkeypatch.setattr(net,"call",call)
    def broken(*args, **kwargs):
        raise ValueError("connection interrupted")
    monkeypatch.setattr(net,"transfer",broken)
    with model_gateway.job_scope("node",lambda _,data:receipts.append(data)):
        with pytest.raises(ValueError,match="connection interrupted"):
            model_gateway.render_video(model,backend,selection=selection,identity={},root=tmp_path,ffmpeg=ffmpeg,
                node_id="node",prompt="rain",seconds=2,size=(320,180),fps=24,images=(),video=None,
                reference_images=False,silent=True)
    receipt=receipts[-1]
    assert model_gateway.can_retrieve(receipt) and receipt["taskId"]=="original"
    assert "test-placeholder" not in json.dumps(receipts)
    def download(url, headers, *, destination, **_):
        assert not headers
        ffmpeg_run(ffmpeg, ["-f","lavfi","-i","color=c=blue:s=320x180:r=24:d=2","-c:v","libx264",str(destination)])
    monkeypatch.setattr(net,"transfer",download)
    url=model_gateway.retrieve(receipt,tmp_path,ffmpeg)
    assert len(posts)==1 and (tmp_path/url.split("/")[-1]).stat().st_size>100
    monkeypatch.setenv("PROJECT_TEST_API_KEY","different")
    with pytest.raises(ValueError,match="账号已变更"):
        model_gateway.retrieve(receipt,tmp_path,ffmpeg)


def test_uncertain_submission_is_never_repeated(monkeypatch,tmp_path):
    calls=[]
    def disconnected(*args):
        calls.append(1)
        raise ValueError("unknown")
    monkeypatch.setattr(net,"call",disconnected)
    adapter=Video("bailian.native","fixture")
    for message in ("unknown","不会重复提交"):
        with pytest.raises(ValueError,match=message):
            adapter.render_video(tmp_path,None,origin=BASE,key="dummy",prompt="rain",seconds=3,size=(1280,720),
                fps=24,images=[],video=None,silent=True,node_id="node",native_audio=False,reference_images=False,board="board")
    assert len(calls)==1


@pytest.mark.requires_ffmpeg
@pytest.mark.parametrize("kind,field,model", [
    ("shot.image","imageService","registry-image:studio:picture"),
    ("shot.video","videoModel","registry-video:studio:clip"),
    ("shot.voice","voiceModel","registry-audio:studio:narrate")])
def test_canvas_native_request_to_artifact(kind, field, model, configured, tmp_path, monkeypatch):
    from time import monotonic, sleep
    from little_crew.api.server import ApiServer
    from little_crew.runtime.node_workflow_media import ffmpeg_run
    if not (ffmpeg:=shutil.which("ffmpeg")):
        pytest.skip("FFmpeg needed")
    monkeypatch.setenv("LITTLE_CREW_OUT_ROOT", str(tmp_path/"out"))
    monkeypatch.setenv("LITTLE_CREW_RUNS_DIR", str(tmp_path/"runs"))
    calls=[]
    def call(url,headers,body=None):
        assert url.startswith(BASE+"/")
        if not body:
            return {"output":{"task_status":"SUCCEEDED","video_url":"https://media.invalid/video"}}
        calls.append(body)
        if kind=="shot.video":
            return {"output":{"task_id":"sample_job"}}
        if kind=="shot.voice":
            return {"output":{"audio":{"url":"https://media.invalid/audio"}}}
        buf=BytesIO()
        Image.new("RGB",(640,360)).save(buf,format="PNG")
        return {"output":{"choices":[{"message":{"content":[{"image":base64.b64encode(buf.getvalue()).decode()}]}}]}}
    def transfer(url,headers=None,*,destination=None,**kw):
        assert not headers
        if url.endswith("audio"):
            import wave
            buf=BytesIO()
            with wave.open(buf, "wb") as w:
                w.setparams((1,2,24000,0,"NONE","none"))
                w.writeframes(bytes(48000))
            return buf.getvalue()
        ffmpeg_run(ffmpeg, ["-f","lavfi","-i","color=c=green:s=320x180:r=24:d=5","-c:v","libx264",str(destination)])
    monkeypatch.setattr(net,"call",call)
    monkeypatch.setattr(net,"transfer",transfer)
    api=ApiServer()
    node=dict(id="fixture",artifact=kind,position=dict(x=0,y=0))
    if kind!="shot.voice":
        node["freeCreation"]=True
    req=dict(manual=True,additions=[node])
    plan=build_engine_plan(req)
    target=plan["nodes"][0]["id"]
    edit={field:model,"sourceText":"林：列车到了。","inputMode":"manual"}
    if kind=="shot.voice":
        edit["voice"]="demo-voice"
    payload=dict(plan=req,confirmedHash=plan["hash"],target=target,edits={target:edit},confirmModelUse=True)
    code, reply=api.route("POST","/v1/engine-workflow",payload)
    assert code==202,reply
    job=api.runs.get(reply["runId"])
    end=monotonic()+20
    while job.state in ("running","pending"):
        assert monotonic()<end
        sleep(.05)
    assert job.result,job.error
    row=job.result["nodes"][target]
    assert row["status"]=="ready",row
    assert len(calls)==1 and calls[0]["model"]==model.split(":")[-1]


@pytest.mark.parametrize("wire", [w for w,f in FAMILIES.items() if IM in f.tasks])
def test_image_protocol_result_decoding(wire, configured, tmp_path, monkeypatch):
    configured(provider(wire,[dict(id="fixture",task=IM)]))
    backend=canvas_models.registered_image_backend("registry-image:studio:fixture","render")
    buf=BytesIO()
    Image.new("RGB",(360,240)).save(buf, format="PNG")
    raw=buf.getvalue()
    image=base64.b64encode(raw).decode()
    monkeypatch.setattr(net,"wait",lambda *a:None)
    monkeypatch.setattr(net,"transfer",lambda *a,**kw:raw)
    def fake(url,headers,body=None):
        if wire == "google.native":
            return {"candidates":[{"content":{"parts":[{"inlineData":{"data":image}}]}}]}
        if wire == "imagen.native":
            return {"predictions":[{"bytesBase64Encoded":image}]}
        if wire == "bailian.native":
            return {"output":{"choices":[{"message":{"content":[{"image":image}]}}]}}
        if wire == "bailian-image.native":
            return {"output":{"task_id":"t","task_status":"SUCCEEDED","results":[{"url":image}]}}
        if wire == "minimax.native":
            return {"data":{"image_urls":[image]}}
        if wire == "kling.native":
            return {"data":{"task_id":"t","task_status":"succeed","task_result":{"images":[{"url":image}]}}}
        if wire == "bfl.native":
            return {"id":"t","status":"Ready","result":{"sample":image}}
        if wire == "replicate.native":
            return {"id":"t","status":"succeeded","output":[image]}
        if wire in ("fal.native","siliconflow.native"):
            return {"request_id":"t","status":"COMPLETED","images":[{"url":image}]}
        return {"data":[{"b64_json":image}]}
    monkeypatch.setattr(net,"call",fake)
    with Image.open(native_media.image(backend,"test","1536x1024",[],tmp_path/"saved.png")) as out:
        assert out.size==(360,240)


@pytest.mark.parametrize("wire", [w for w,f in FAMILIES.items() if SPEECH in f.tasks])
def test_speech_protocol_audio_decode(wire, configured, monkeypatch):
    configured(provider(wire,[dict(id="fixture",task=SPEECH)]))
    backend=canvas_models.audio_backend("registry-audio:studio:fixture")
    def call(*args,**kw):
        if wire=="minimax.native":
            return {"data":{"audio":b"voice".hex()}}
        return {"output":{"audio":{"url":"https://audio.invalid/wav"}}}
    def transfer(*args,**kw):
        if wire=="volc-tts.native":
            return b'{"code":0,"data":"dm9pY2U="}\n{"code":20000000}'
        return b"voice"
    monkeypatch.setattr(net,"call",call)
    monkeypatch.setattr(net,"transfer",transfer)
    assert native_media.audio_bytes(backend,"text","zh-CN-Voice") == b"voice"


def test_old_connections_and_native_same_name_do_not_collide(configured):
    from little_crew.models.custom_providers import load_custom_providers
    from little_crew.models.registry import build_default_registry
    configured(provider("ark.native",[dict(id="z-image-turbo",task=IM)]))
    registry=build_default_registry()
    assert registry.get("z-image-turbo").model_id=="z-image-turbo"
    spec=registry.get("studio:z-image-turbo")
    assert spec.backends[0].request_model=="z-image-turbo"
    assert len(load_custom_providers()[0])==1


def test_workspace_and_credential_are_not_interchangeable(configured,monkeypatch):
    calls=[]
    monkeypatch.setattr(settings,"_fetch",lambda *args: calls.append(args))
    result=settings.probe_models(dict(baseUrl=BASE.replace("ws-test","ws-other"),protocol="bailian.native",
                                      apiKeyEnv="PROJECT_TEST_API_KEY"))
    assert not result["ok"] and not calls and "test-placeholder" not in json.dumps(settings.read_providers())
    with pytest.raises(ValueError):
        provider("bailian.native",[dict(id="v",task=T,capability={"max_duration_s": 1000})])
    with pytest.raises(ValueError):
        provider("bailian.native",[dict(id="v",task=T,capability={"video_modes":123})])
