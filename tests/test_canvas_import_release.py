"""Manual canvas import acceptance, including wrong media, episode boundaries and draft preservation."""
import io
import wave
from uuid import uuid4

import pytest
from PIL import Image

from little_crew.api.server import ApiServer
from little_crew.runtime.engine_canvas import build_engine_plan
from little_crew.runtime.video import find_ffmpeg

SCRIPT="""# 第 2 集 渡口
### 01 外景·渡口 夜
阿青：第一集的时候，你来过吗？
### 02 内景·船舱 夜
阿照：我没来过。"""


@pytest.fixture
def canvas(tmp_path,monkeypatch):
    monkeypatch.setenv("LITTLE_CREW_OUT_ROOT",str(tmp_path/"out"))
    monkeypatch.setenv("LITTLE_CREW_RUNS_DIR",str(tmp_path/"runs"))
    monkeypatch.setenv("LITTLE_CREW_SERIES_ROOT",str(tmp_path/"series"))
    api=ApiServer()
    def unexpected(*a,**k):
        pytest.fail("Unexpected production task")
    monkeypatch.setattr(api.runs,"create",unexpected)
    return api


def doc(canvas,text=SCRIPT,*,episode="E02",product="script.final",**overrides):
    plan=dict(episodeId=episode,manual=True,additions=[dict(artifact=product,id="a",position=dict(x=0,y=0))])
    args=dict(plan=plan,nodeId=product+":manual-a",seriesKey=str(uuid4()),boardId="test",
              confirmedHash=build_engine_plan(plan)["hash"],directText=text)
    return canvas.route("POST","/v1/engine-text-artifact",args|overrides)


@pytest.mark.parametrize("product",["script.final","script.draft"])
@pytest.mark.parametrize("patch",[
    {"fileName":"第一季第001集.docx"},{"fileName":"S02_E02.md"},{"fileName":"S01-E03.txt"},
    {"fileName":"E1.pdf"},{"directText":"第三集 独白\n[场1] 小雨。"},
    {"directText":SCRIPT+"\n"*30+"第一集 开场\n[场3] 黎明"},
    {"directText":SCRIPT+"\n第二季\n[场3] 黄昏"},{"directText":"   "},{"directText":None},
    {"directText":"甲"*60001},{"directText":"[场1] 风\n甲：走。\n[场1] 雨\n乙：不走。"},
    {"seasonId":None},{"seasonId":"X21"},{"fileName":123},{"fileName":"a"*256},
    {"nodeId":"script.draft:manual-other"},{"confirmedHash":"old"},{"boardId":"?"},
])
def test_failed_import_leaves_revision_alone(canvas,tmp_path,product,patch):
    status,good=doc(canvas,product=product,fileName="S01E02.txt")
    assert status==200 and good["revisionId"]
    previous={f:f.read_bytes() for f in tmp_path.rglob("text_revisions/*.json")}
    assert previous
    code,error=doc(canvas,product=product,**patch)
    assert code==400 and error.get("error") and "revisionId" not in error
    assert previous=={f:f.read_bytes() for f in tmp_path.rglob("text_revisions/*.json")}


@pytest.mark.parametrize("ep,season",[("2","S01"),("E02","S01"),("S02-E02","S02"),("S02_E02","S02"),("S02E02","S02")])
@pytest.mark.parametrize("prefix",["","### "])
def test_untimed_scene_handoff(canvas,ep,season,prefix):
    status,r=doc(canvas,SCRIPT.replace("### ",prefix),episode=ep,seasonId=season,fileName=season+"E02.md")
    assert status==200,r
    first,second=r["value"]["scenes"]
    assert first["heading"]=="外景·渡口 夜" and second["heading"]=="内景·船舱 夜"
    assert "第 2 集 渡口" in first["text"] and "第一集" in first["text"]
    assert "我没来过" in second["text"]


def test_non_script_node(canvas):
    code,r=doc(canvas,product="character.sheet")
    assert code==400 and "revisionId" not in r


def test_episode_conflict_in_plan_and_context(canvas):
    assert doc(canvas,episode="S02-E02",seasonId="S01")[0]==400


def test_numbered_notes_stay_together(canvas):
    status,r=doc(canvas,"### 01 城市地图\n清晨。\n### 02 人物小传\n阿青。")
    assert status==200 and len(r["value"]["scenes"])==1


def media(kind):
    data=io.BytesIO()
    if kind=="wav":
        with wave.open(data,"wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(16000)
            w.writeframes(b"\0"*32000)
        return data.getvalue()
    if kind=="png":
        Image.new("RGB",(64,64),(13,27,41)).save(data,"PNG")
        return data.getvalue()
    return {"empty":b"","text":"一行剧本".encode(),"broken":b"\x89PNG\r\n\x1a\ninvalid",
            "bad64":"this is not base64!"}[kind]


@pytest.mark.parametrize("endpoint,field",[
    ("frames","image"),("audio","audio"),("videos","video")])
@pytest.mark.parametrize("kind",["empty","text","broken","bad64","wav","png"])
def test_misplaced_media_never_publish(canvas,tmp_path,endpoint,field,kind):
    if field=="video" and not find_ffmpeg():
        pytest.skip("FFmpeg required")
    status,r=canvas.route("POST","/v1/workflow-"+endpoint,{field:media(kind)})
    valid=(kind,field) in {("wav","audio"),("png","image")}
    assert status==(201 if valid else 400),r
    published=[p for p in (tmp_path/"out"/"_workflow_media").glob("*") if p.is_file()]
    assert len(published)==int(valid)
