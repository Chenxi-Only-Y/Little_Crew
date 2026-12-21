"""MCP stdio adapter for the local desktop's paired director API."""

from __future__ import annotations

import json
import os
import sys
from http.client import HTTPConnection, HTTPException

from little_crew.agent.workbench_director import DIRECTOR_PLAYBOOK
from little_crew.runtime.director_external import TOOLS
from little_crew.runtime.director_plugins import CLIENTS, credentials
from little_crew.version import VERSION


_PROTOCOLS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
_MAX_FRAME = 128 * 1024
_MAX_RESPONSE = 2 * 1024 * 1024
_PROMPTS = {
    "director_handoff": ("接手本集", "只读。先读当前画布和待确认项，再核对运行记录。按已核验、进行中、待决定、下一步汇报，注明具体节点和证据。"),
    "director_diagnose": ("诊断本集卡点", "只读。用 read_canvas 查失败和未完成节点，按 focus 追踪有效输入，再查 read_artifact 和 read_events。区分旧版产物、输入缺失、模型报错和审片退回，说明最小返工范围。"),
    "director_plan": ("编排本集", "根据目标读取画布和产物目录，保留现有成果，列出可并行制作的节点、依赖和费用风险。目标明确时仅提交一次 edit_canvas 提案，交给用户确认。没有明确制作目标时先询问。"),
}


class RpcError(ValueError):
    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code


class PluginConnection:
    """A long-lived client must observe a new grant before reusing any old requests."""

    def __init__(self, client: str) -> None:
        self.client = client
        self.observed = None


def _call(target: int | PluginConnection, name: str, arguments: dict) -> dict:
    if isinstance(target, PluginConnection):
        port, token = credentials(target.client)
        if target.observed != token and name != "read_canvas":
            raise ValueError("画布授权已变化，请先用 read_canvas 核对项目和分集，再决定下一步。")
    else:
        port, token = target, os.environ.get("LITTLE_CREW_DIRECTOR_LINK", "").strip()
    if not token:
        raise ValueError("请先在小导配对并设置 LITTLE_CREW_DIRECTOR_LINK。")
    headers = {"Content-Type": "application/json", "X-Little-Crew-Director": "1"}
    if api_token := os.environ.get("LITTLE_CREW_API_TOKEN", "").strip():
        headers["Authorization"] = "Bearer " + api_token
    body = json.dumps({"tool": name, "arguments": arguments, "token": token}, ensure_ascii=False).encode()
    connection = HTTPConnection("127.0.0.1", port, timeout=25)
    try:
        connection.request("POST", "/v1/director/bridge", body, headers=headers)
        response = connection.getresponse()
        raw = response.read(_MAX_RESPONSE + 1)
    except (OSError, HTTPException) as exc:
        raise ValueError("无法连接小剧组，请检查本机工作台和端口。") from exc
    finally:
        connection.close()
    if len(raw) > _MAX_RESPONSE:
        raise ValueError("工作台响应过大，请缩小读取范围。")
    try:
        value = json.loads(raw)
    except (UnicodeError, ValueError) as exc:
        raise ValueError("工作台没有返回有效的 JSON。") from exc
    if not isinstance(value, dict):
        raise ValueError("工作台返回格式不受支持。")
    if response.status != 200:
        error = value.get("error")
        raise ValueError(error if isinstance(error, str) else f"工作台返回 HTTP {response.status}。")
    if isinstance(target, PluginConnection) and name == "read_canvas":
        target.observed = token
    return value


def _dispatch(port: int | PluginConnection, method: str, params: dict, protocol: str | None) -> tuple[dict, str | None]:
    if method == "initialize":
        if protocol is not None or not isinstance(params.get("protocolVersion"), str):
            raise RpcError(-32602, "Invalid initialization")
        requested = params["protocolVersion"]
        protocol = requested if requested in _PROTOCOLS else _PROTOCOLS[0]
        return {"protocolVersion": protocol, "capabilities": {"tools": {}, "prompts": {"listChanged": False}},
                "serverInfo": {"name": "little-crew-director", "version": VERSION},
                "instructions": DIRECTOR_PLAYBOOK + """
用 read_crew 查看职业讨论。可用 crew_comment 向已有讨论补充意见，传 threadId、revision、expectedPlanVersion、idempotencyKey、message。发言只作参考，不能代签或发起付费讨论。
先读 read_canvas 取得 planVersion。修改、运行和控制仅生成确认卡，必须由用户回到小导批准。
写入要带 expectedPlanVersion 和唯一 idempotencyKey；网络重试复用原键，版本过期重新读取。
有待确认项先检查 read_events(actionId)，不要反复提交或持续轮询。画布修改等 applied 后重读；
运行看 taskState、verifiedNodes 和 diagnosis，不把 submitted 当成完成。"""}, protocol
    if method == "ping":
        return {}, protocol
    if protocol is None:
        raise RpcError(-32002, "Server not initialized")
    if method == "prompts/list":
        return {"prompts": [{"name": name, "description": label,
                             "arguments": [{"name": "goal", "description": "本次目标或关注的节点", "required": False}]}
                            for name, (label, _) in _PROMPTS.items()]}, protocol
    if method == "prompts/get":
        name, arguments = params.get("name"), params.get("arguments", {})
        if not isinstance(name, str) or name not in _PROMPTS or not isinstance(arguments, dict) or set(arguments) - {"goal"}:
            raise RpcError(-32602, "Unknown prompt or invalid arguments")
        goal = arguments.get("goal", "")
        if not isinstance(goal, str) or len(goal) > 1200:
            raise RpcError(-32602, "Invalid goal")
        label, text = _PROMPTS[name]
        if goal.strip():
            text += "\n关注范围：" + goal.strip()
        return {"description": label, "messages": [{"role": "user", "content": {"type": "text", "text": text}}]}, protocol
    if method == "tools/list":
        return {"tools": list(TOOLS.values())}, protocol
    if method == "tools/call":
        name, arguments = params.get("name"), params.get("arguments", {})
        if not isinstance(name, str) or name not in TOOLS or not isinstance(arguments, dict):
            raise RpcError(-32602, "Unknown tool or invalid arguments")
        try:
            value = _call(port, name, arguments)
        except ValueError as exc:
            return {"content": [{"type": "text", "text": str(exc)}], "isError": True}, protocol
        result = {"content": [{"type": "text", "text": json.dumps(value, ensure_ascii=False)}]}
        if protocol != "2024-11-05" and protocol != "2025-03-26":
            result["structuredContent"] = value
        return result, protocol
    raise RpcError(-32601, "Method not found")


def serve_stdio(port: int | PluginConnection) -> int:
    protocol = None
    while frame := sys.stdin.buffer.readline(_MAX_FRAME + 1):
        if len(frame) > _MAX_FRAME:
            while not frame.endswith(b"\n") and (frame := sys.stdin.buffer.readline(_MAX_FRAME + 1)):
                pass
            reply = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Message too large"}}
        else:
            request_id = None
            try:
                try:
                    request = json.loads(frame)
                except (UnicodeError, ValueError) as exc:
                    raise RpcError(-32700, "Parse error") from exc
                if not isinstance(request, dict) or request.get("jsonrpc") != "2.0" or not isinstance(request.get("method"), str):
                    raise RpcError(-32600, "Invalid request")
                if "id" not in request:
                    continue
                request_id = request["id"]
                if type(request_id) not in (int, str):
                    request_id = None
                    raise RpcError(-32600, "Invalid request ID")
                params = request.get("params", {})
                if not isinstance(params, dict):
                    raise RpcError(-32602, "Invalid params")
                result, protocol = _dispatch(port, request["method"], params, protocol)
                reply = {"jsonrpc": "2.0", "id": request_id, "result": result}
            except RpcError as exc:
                reply = {"jsonrpc": "2.0", "id": request_id, "error": {"code": exc.code, "message": str(exc)}}
        try:
            sys.stdout.buffer.write(json.dumps(reply, ensure_ascii=False).encode("utf-8") + b"\n")
            sys.stdout.buffer.flush()
        except BrokenPipeError:
            return 0
    return 0


def install(argv: list[str]) -> int:
    """Explicit command-line operation only. Never reachable via MCP or HTTP."""
    import argparse
    import shutil
    import subprocess
    from little_crew.runtime import director_plugins

    parser = argparse.ArgumentParser(prog="LittleCrewMCP install")
    parser.add_argument("client", choices=["codex", "deepseek", "antigravity"])
    parser.add_argument("--profile", default="web")
    args = parser.parse_args(argv)
    try:
        director_plugins.prepare(args.client, args.profile)
        package = director_plugins._root() / "packages" / args.client
        for step in director_plugins.install_steps(args.client, args.profile, package):
            executable = shutil.which(step[0])
            if not executable:
                raise ValueError(f"找不到 {step[0]}，请先安装对应客户端 CLI。")
            result = subprocess.run([executable, *step[1:]], check=False)
            if result.returncode:
                return result.returncode
    except (ValueError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print("插件安装命令已执行。请在小导插头菜单选择该客户端并授权当前画布。")
    return 0


if __name__ == "__main__":
    if sys.argv[1:2] == ["install"]:
        raise SystemExit(install(sys.argv[2:]))
    if len(sys.argv) != 2 or sys.argv[1] not in CLIENTS:
        raise SystemExit("请选择 codex、deepseek、antigravity 或 mcp。")
    raise SystemExit(serve_stdio(PluginConnection(sys.argv[1])))
