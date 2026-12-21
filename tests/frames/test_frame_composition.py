"""Check independent composition cues without downloading any detector."""
from types import SimpleNamespace

import pytest

from little_crew.runtime import frame_acceptance as fa, frame_composition as comp
from little_crew.runtime import frame_landmarks as lm, frame_layout, frame_pose


def pair(**changes):
    joints = dict(nose=[150,280,850], leftShoulder=[100,400,700], rightShoulder=[190,420,650],
                  leftHip=[110,610,700], rightHip=[180,615,690],
                  leftKnee=[107,895,810], rightKnee=[185,905,820])
    return dict(box=[1,150,340,999], count=1, models={
        "rtmpose":dict(joints=joints), "dwpose":dict(joints={**joints, **changes})})


def test_cropped_shoulder_side_and_mismatches():
    cues=comp.describe(pair(), "shoulder", None)
    assert cues["shoulder"]=="left" and cues["centerX"]==145
    assert comp.compare(dict(composition=cues), {"shoulder":"right"})
    assert not comp.compare(dict(composition=cues), {"shoulder":"left"})
    assert "shoulder" not in comp.describe(pair(leftShoulder=[104,421,250]),"shoulder",None)
    assert "points" not in comp.describe(dict(count=2),"gate",None)


@pytest.mark.parametrize("point", [[-5,900,900], [120,950,950], [107,895,200]])
def test_disagreement_cannot_authorize_pose_repair(monkeypatch,point):
    monkeypatch.setattr(comp, "crossing", lambda *a: [])
    cues=comp.describe(pair(leftKnee=point),"gate",None)
    assert "kneeEstimate" not in cues
    assert not comp.compare({"composition":cues},{"lowestVisible":"thigh"})


def test_pose_conflict_blocks_waiver_and_repair(monkeypatch):
    monkeypatch.setattr(comp, "crossing", lambda *a: [])
    cues=comp.describe(pair(),"gate",None)
    assert cues["kneeEstimate"]==905
    layout=dict(kind="gate",mode="guide",foreground=True,subject="晴",version="layout/v1")
    contract=fa.contract(dict(characters=["晴"], shotSize="medium_full"),dict(layout=layout))
    finding=dict(visibility="visible",sample="待审镜头首帧",checkId="camera",subject="晴",
                 severity="major",impact="S1",fault="too_tight",problem="景别偏紧")
    local=dict(version=lm.VERSION,kind="gate",state="partial",composition=cues)
    review=dict(contract=contract,verdict="revise",findings=[finding],localGeometry=local,
                geometry=dict(front="gate",knees="unknown",lowestVisible="thigh"))
    check=fa.assess(review,contract)
    assert check["action"]=="inspect" and not check["usable"] and not check["needsSecond"]
    assert check["rating"]["score"] is None
    assert frame_layout.adjustment(review,[finding]) is None


def test_chin_check_independent_of_shoulders():
    cues=comp.describe(pair(leftShoulder=[90,420,1],chin=[420,710,880]),"close",None)
    assert cues["chinEstimate"]==710
    assert comp.compare(dict(composition=cues,chin=605),{})
    assert not comp.compare(dict(composition=cues,chin=700),{})


def test_gaze_requires_agreement():
    def pt(x):
        return SimpleNamespace(x=x,y=.4)
    points={33:pt(.3),133:pt(.4),468:pt(.37),362:pt(.6),263:pt(.7),473:pt(.67)}
    assert comp.eyes(points)["gazeHint"]=="right"
    points[468]=pt(.33)
    assert comp.eyes(points)["gazeHint"] is None
    points[473]=pt(.64)
    assert comp.eyes(points)["gazeHint"]=="left"
    points[33]=pt(.4)
    assert comp.eyes(points)=={}


def test_crossings_require_continuous_edges():
    np=pytest.importorskip("numpy")
    pytest.importorskip("cv2")
    data=np.zeros((512,768,3),dtype=np.uint8)
    data[300:310,:]=255
    def check():
        return comp.crossing(data,[200,100,480,990],350,280,880)
    assert check()
    data[:,210:330]=0
    assert not check()


def test_no_implicit_download_or_multiple_actor_guess(tmp_path,monkeypatch):
    np=pytest.importorskip("numpy")
    monkeypatch.setattr(frame_pose,"_boxes",lambda *a: [(np.array([5,5,80,85]),.9)]*2)
    assert frame_pose.infer(tmp_path,np.zeros((120,120,3)))=={"count":2,"models":{}}


def test_bad_weights_rejected_before_inference(tmp_path):
    pytest.importorskip("onnxruntime")
    path=tmp_path/"detector.onnx"
    path.write_bytes(b"not a model")
    with pytest.raises(ValueError,match="unexpected model"):
        frame_pose._session(path,"detector",(11,0))
