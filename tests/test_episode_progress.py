"""No external model calls. Verify actual job recovery, dependency and cost projections."""
from copy import deepcopy
from threading import Barrier
from types import SimpleNamespace

import pytest

from little_crew.agent.llm import collect_episode_usage, collect_node_usage, note_usage, usage_totals
from little_crew.api.server import ApiServer
from little_crew.runtime import canvas_scheduler, engine_canvas, engine_node_cache, episode_progress, workflow_recovery
from little_crew.runtime.process_runner import ProcessCancelled
from little_crew.runtime.run_registry import Run, RunRegistry, RunState
from little_crew.runtime.task_center import _summary


@pytest.mark.parametrize("resume", [False, True])
def test_episode_does_not_probe_unrelated_cloud_model(tmp_path, monkeypatch, resume):
    from little_crew.agent import llm
    from little_crew.runtime.episode import EpisodeRunner

    def unexpected_client(*args, **kwargs):
        pytest.fail("Episode startup must not construct a separate cloud client")

    class ReachedStage(Exception):
        pass

    def write_script(inputs):
        assert not resume
        raise ReachedStage("writer")

    def direct(draft):
        assert draft.title == "已保存的剧本"
        raise ReachedStage("director")

    monkeypatch.setattr(llm, "LlmClient", unexpected_client)
    runner = EpisodeRunner(SimpleNamespace(run_script_cycle=write_script), None)
    runner.workdir = tmp_path
    monkeypatch.setattr(runner, "_run_director", direct)
    if resume:
        runner.resume_data = {"draft": {"title": "已保存的剧本", "scenes": [{"id": "S01"}]}}
    with pytest.raises(ReachedStage, match="director" if resume else "writer"):
        runner.run("离线剧本")


def test_priority_and_drain_after_cancel():
    dependencies = {"short":[], "long":[], "middle":["long"], "last":["middle"]}
    assert canvas_scheduler.priority(list(dependencies), dependencies) == ["long","middle","short","last"]
    started = []
    barrier = Barrier(2)
    def worker(key):
        started.append(key)
        barrier.wait(timeout=3)
        if key == "long":
            raise ProcessCancelled("stop")
        return {"status":"ready"}
    outputs = {}
    assert not canvas_scheduler.execute(list(dependencies),{k:{"in":v} for k,v in dependencies.items()},
        dict.fromkeys(dependencies,()), 2, worker, outputs.__setitem__, lambda:True, None)
    assert sorted(started) == ["long","short"]
    assert outputs == {"short":{"status":"ready"}}


def test_drain_does_not_over_dispatch_after_stop():
    pending = ["a", "b", "c"]
    out = {}
    assert not canvas_scheduler.execute(pending,dict.fromkeys(pending,{}),dict.fromkeys(pending,()),
        3,lambda k:k,out.__setitem__,lambda:True,lambda:False)
    assert out == {"a":"a"}


def test_parallel_token_scope_keeps_unknown_currency_separate():
    keys = ["paid","unpriced","partial"]
    results = {}
    barrier = Barrier(3)
    def work(key):
        result = {"status":"ready"}
        with collect_node_usage() as usage:
            note_usage("offline", {"input_tokens":keys.index(key)+5,"output_tokens":4,
                **({"currency":"USD","cost":42} if key=="unpriced" else {"cost_cny":.1})})
            barrier.wait(timeout=3)
        node = dict(params={"videoModel":"registry-video:fixture"} if key=="partial" else {"model":"offline"})
        episode_progress.account(node,result,usage,.1)
        return result
    with collect_episode_usage():
        assert canvas_scheduler.execute(keys,dict.fromkeys(keys,{}),dict.fromkeys(keys,()),3,work,
            results.__setitem__,None,None)
        assert usage_totals()["totalCalls"]==3
    assert [results[k]["usage"]["input"] for k in keys] == [5,6,7]
    assert [results[k]["costCny"] for k in keys] == [.1,None,None]
    run = Run("1","engine-workflow",result={"nodes":results})
    totals = episode_progress.totals(run)
    assert totals["confirmedCny"]==pytest.approx(.2) and totals["unknown"]==2


def _run():
    order = ["board","clip","still","master"]
    nodes = dict(board=dict(output="shot.list"),clip=dict(output="shot.video",params={"shotNumber":1},
        pairedShot={"id":"other"}), still=dict(output="shot.image", params=dict(shotNumber=3)),
        master=dict(output="episode.master"))
    incoming = {"board":{},"clip":{"in":["board"]},"still":{"in":["board"]},"master":{"in":["clip"]}}
    schedule=episode_progress.manifest(order,nodes,incoming,2)
    return Run("root","engine-workflow",workflow_board="ep", state=RunState.FAILED,
        context={"schedule":schedule,"titles":dict(zip(order,order)),"total":4,"planHash":"test"},
        recovery={"scope":{}},result={"nodes":{"board":dict(status="ready",costCny=.14),
        "clip":dict(status="failed",error="failure",costCny=None),
        "still":dict(status="ready",costCny=0),"master":dict(status="blocked",error="missing")}})


def test_dual_shot_and_costs_in_a_resumed_chain():
    run = _run()
    row=_summary(run,SimpleNamespace(controls={}),{},set(),{"root":run})
    summary=row["production"]
    assert summary["roots"]==["clip"]
    assert summary["coverage"][-1] == dict(artifact="shot.video",total=2,ready=0,missing=[1,2])
    assert summary["nodes"][-1]["causes"]==["clip"]
    assert summary["costs"]["unknown"]==1 and "costCny" not in row
    retry=deepcopy(run.result)
    retry["nodes"]["board"].update(costCny=0,cacheHit=True)
    retry["nodes"]["clip"].update(status="ready",costCny=.5)
    retry["nodes"]["master"].update(status="ready",costCny=0)
    later=Run("next","engine-workflow",state=RunState.SUCCEEDED,context=run.context,result=retry,
              workflow_board="ep",recovery={"fromRunId":"root","scope":{}})
    summary=episode_progress.describe(later,{"root":run},set())
    assert summary["coverage"][-1]["ready"]==2 and summary["reused"]==1
    assert summary["costs"]["attempts"]==2 and summary["costs"]["confirmedCny"]==.64
    independent=Run("other","engine-workflow",workflow_board="another",result=run.result,context=run.context)
    separate=Run("third","engine-workflow",workflow_board="ep",result=run.result,context=run.context)
    ledger=episode_progress.board_costs([run,later,independent,separate],[later])
    assert list(ledger)==["ep"] and ledger["ep"]["runs"]==3
    assert ledger["ep"]["confirmedCny"]==.78 and ledger["ep"]["unknown"]==2
    assert not episode_progress.history_costs(later,{})["complete"]
    run.workflow_board="other"
    assert episode_progress.history_costs(later,{"root":run})["confirmedCny"]==.5


def test_retrieval_is_not_a_second_provider_call():
    run=_run()
    run.receipts["clip"]={"phase":"downloading","taskId":"demo"}
    pending=episode_progress.describe(run,{},set())
    assert pending["counts"]["reconcile"]==1 and pending["roots"]==["clip"]
    result=episode_progress.describe(run,{},{"clip"})
    assert result["counts"]["recovered"]==1 and result["coverage"][-1]["ready"]==2
    assert result["roots"] == [] and result["counts"]["pending"] == 1


def test_restart_preserves_dispatch_scope_in_flight_and_never_makes_work_ready(tmp_path):
    registry = RunRegistry(tmp_path)
    model = _run()
    model.context["schedule"]["entries"]["clip"]["metered"] = True
    run = registry.create("engine-workflow", workflow_board="cut-1",
                          context=model.context, recovery=dict(scope={"parallelism":2}, signature="internal"))
    run.state = RunState.RUNNING
    run.result = {"nodes":{"board":model.result["nodes"]["board"]}}
    run.active_node_ids = ("clip",)
    registry.touch(run)
    restored = RunRegistry(tmp_path).get(run.run_id)
    assert restored.state == RunState.INTERRUPTED
    state = _summary(restored, SimpleNamespace(controls={}), {}, set())
    assert state["recovery"]["inFlight"] == ["clip"] and "signature" not in state["recovery"]
    assert state["production"]["counts"] == {"ready":1, "pending":3}
    assert state["production"]["costs"]["unknown"] == 1
    assert state["production"]["coverage"][-1]["ready"] == 0
    restored.receipts["clip"]={"phase":"unverified"}
    state = _summary(restored, SimpleNamespace(controls={}), {}, set())
    assert "recovery" not in state and state["production"]["counts"]["reconcile"] == 1


def test_node_scope_and_parallelism_survive_recovery(tmp_path,monkeypatch):
    from test_task_center import settle, start

    monkeypatch.setenv("LITTLE_CREW_OUT_ROOT",str(tmp_path/"out"))
    monkeypatch.setenv("LITTLE_CREW_RUNS_DIR",str(tmp_path/"runs"))
    api=ApiServer()
    request=dict(script="[场1] 公园。",products=["script.final"])
    body=dict(plan=request, confirmedHash=engine_canvas.build_engine_plan(request)["hash"],
              boardId="fixture",parallelism=1,skipEditing=True)
    run=settle(api,start(api,body))
    assert run.state == RunState.SUCCEEDED
    run.state=RunState.FAILED
    api.runs.touch(run)
    resume=dict(body,recoverFrom=run.run_id)
    for change in (dict(parallelism=2),dict(skipEditing=False)):
        assert api.route("POST","/v1/engine-workflow",{**resume,**change})[0]==400
    run.context["schedule"]["entries"]["removed"]={}
    assert api.route("POST","/v1/engine-workflow", resume)[0]==400
    del run.context["schedule"]["entries"]["removed"]
    second=settle(api,start(api,resume))
    assert second.state == RunState.SUCCEEDED
    page=api.route("GET","/v1/tasks/"+second.run_id,{})[1]
    details=page["tasks"][0]["production"]
    assert details["episodeCosts"]["runs"] == details["costs"]["attempts"] == 2
    assert details["reused"] == 1 and details["parallelism"] == 1


def test_text_snapshot_tamper_and_different_version_are_refused(tmp_path):
    run=_run()
    board=run.result["nodes"]["board"]
    value={"episodeId":"E01","scenes":[{"text":"等车"}]}
    board.update(value=value,type="script.final",inputVersion="v",contentHash=engine_node_cache.fingerprint(value,tmp_path))
    registry=SimpleNamespace(get=lambda key:run)
    def restore(stamp):
        return workflow_recovery.text_outputs(registry,"root",dict(board={"engine":"text","output":"script.final"}),
                                              {"board":stamp},tmp_path)
    assert restore("v")["board"]["restored"].scenes[0]["text"]=="等车"
    with pytest.raises(ValueError,match="已变化"):
        restore("different")
    board["value"]["scenes"][0]["text"]="changed"
    with pytest.raises(ValueError,match="已变化"):
        restore("v")


@pytest.mark.parametrize("limit",[True,0,4,"3",1.5])
def test_bad_parallelism_rejected_before_dispatch(tmp_path,monkeypatch,limit):
    monkeypatch.setenv("LITTLE_CREW_OUT_ROOT",str(tmp_path/"out"))
    monkeypatch.setenv("LITTLE_CREW_RUNS_DIR",str(tmp_path/"runs"))
    api=ApiServer()
    request={"script":"[场1] 站台。","products":["script.final"]}
    code,row=api.route("POST","/v1/engine-workflow",dict(plan=request,
             confirmedHash=engine_canvas.build_engine_plan(request)["hash"],parallelism=limit))
    assert code==400 and "并发" in row["error"] and not api.runs.all()
