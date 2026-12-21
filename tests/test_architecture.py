"""架构依赖守卫。

**这个文件的作用不是测试功能，而是测试架构本身。**

背景：`little_crew` 采用分层包结构，层间依赖有严格方向（见 ARCHITECTURE.md）。
一旦某次"顺手 import"违反了方向，架构会缓慢退化成泥球，而功能测试
**不会报错** —— 因为违反依赖方向通常不影响功能。因此需要独立的守卫。

依赖铁律
--------
    cli/api  ->  runtime  ->  agent  ->  ir
                      \\->  compiler ->  capability  ->  ir
                      \\->  governance -> ir
                                 ^
                            （ir 不得 import 任何兄弟包）

三条规则
--------
  R1  下层不得 import 上层（反向依赖禁止）
  R2  `ir` 不得 import 任何兄弟包（零依赖基石）
  R3  不得使用 `sys.path` 操控（禁止隐式路径依赖）
"""

from __future__ import annotations

import ast
import os
import fnmatch
import re
import sys
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src" / "little_crew"

#: 分层序号（下标越小越底层）。依赖只允许"序号大 -> 序号小"。
#:
#: 编号依据是**真实依赖深度**，不是概念上的重要性：
#:   [0] 叶子层 —— 零内部依赖，可独立测试、可独立发布
#:   [1] 依赖叶子层
#:   [2] 依赖 capability 层
#:   [3]+ 上层
LAYER_ORDER: list[str] = [
    "version",      # 0 版本与标识的单一来源。零内部依赖
    "config",       # 0 运行期配置读取（`config/.env`）。零内部依赖
                    #   为什么是**层**而不是豁免：任何层都需要知道
                    #   "ComfyUI 端点在哪"，所以它必须能被任何层依赖 ——
                    #   这正是"层 0 叶子"的定义。
                    #   登记为层（而非进 ROOT_LEVEL_EXEMPT）的价值：
                    #   它的**零内部依赖**这一性质会被守卫持续检查，
                    #   而豁免只声明"别管它"。
    "ir",           # 0 基石：IR 规范、规范化、哈希。零内部依赖
    "governance",   # 1 模型授权门禁。只依赖 ir（复用其规范序列化）
    "models",       # 2 模型规格与通道声明 —— **双通道抽象的落点**
    "capability",   # 2 环境能力矩阵（唯一含 ComfyUI 节点知识的地方）
    "compiler",     # 3 IR -> 执行图/请求（依赖 capability + models + governance + ir）
    "agent",        # 3 三层调用协议（依赖 ir）
    "review",       # 4 验收层：断言算子、门禁、返工闭环
                    #   ⚠️ **必须排在 `runtime` 之前（下标更小 = 更下层）。**
                    #
                    #   `LAYER_ORDER` 的语义是**下标越大越上层**，
                    #   "依赖只允许序号大 -> 序号小"。
                    #   而 `runtime` 要**调用**门禁（把产物递过去），
                    #   所以是 runtime(下标大) -> review(下标小)，合法。
                    #
                    #   写成 review 在后（更上层）是**反的** —— 那会让
                    #   `runtime -> review` 变成"低层依赖高层"，实测被守卫拦下。
                    #
                    #   为什么方向必须是 runtime 调用 review（而不是反过来）：
                    #   **审核方不该有取产物的能力** —— 那意味着它能自己去跑生成，
                    #   而"生成方与审核方隔离"是 C3 的前提。
                    #   所以产物是**被递过来的**，不是 review 去拿的。
    "runtime",      # 4 执行层：通道实现、队列、缓存、检查点、GPU 调度
    "api",          # 5 对外接口
    "cli",          # 5 命令行
    "desktop",      # 6 Windows 桌面宿主
]

#: 未分层的顶层文件（包根的直接成员）。它们不属于任何"层"，
#: 只做聚合导出，因此豁免层序检查 —— 但豁免必须**显式列出**，
#: 避免新增文件因放在包根而静默绕过守卫。
ROOT_LEVEL_EXEMPT: frozenset[str] = frozenset({
    "__init__.py",
    # `net.py`：**跨层共用的 HTTP/TLS 策略**（agent / compiler / runtime / cli 都要发请求）。
    # 不登记为层，因为它没有"层"的语义，只是标准库 syslib 的一层薄封装；
    # 放进 config 会误导后人以为它是配置。豁免只是为了满足"必须在子目录里"的形式要求。
    "net.py",
    # 插件机制（2026-11-17）：插件不是"层"——只依赖核心公开模块，
    # 核心反向禁止 import 插件（依赖段守卫检查）。放包根是为了导入路径稳定。
    "plugin",
    "plugins",
})

#: 允许的跨层依赖白名单：(源层, 目标层)
#: 未列出的组合一律视为违规，除非源层下标 > 目标层下标（即"高层依赖低层"）
ALLOWED_SAME_LEVEL: set[tuple[str, str]] = {
    ("compiler", "capability"),
    ("compiler", "models"),
    ("models", "capability"),   # 预留：模型声明若需引用环境事实
}

#: 明确禁止的内部包（防止有人把"临时依赖"写进基石）。
#: 注意：``version`` **不在禁止之列** —— 它是零依赖的标识模块，
#: 任何层（含 ir）引用它都是合法的。
FORBIDDEN_IN_IR: set[str] = set(LAYER_ORDER) - {"ir", "version"}


def layer_of(path: Path) -> str | None:
    """从文件路径推断所属层。

    - 位于子目录中的文件 -> 该子目录名（即层名）
    - 位于包根的直接成员 -> 若对应层名在 ``LAYER_ORDER``（如 ``version.py`` / ``config.py``）
      则返回该层名使其接受层序守卫；若在 ``ROOT_LEVEL_EXEMPT`` 中则返回 ``None``（豁免）；
      否则返回一个**不存在的层名**，使上层逻辑报出违规而非静默跳过。
    """
    rel = path.relative_to(SRC)
    if len(rel.parts) == 1:
        if rel.suffix == ".py" and rel.stem in LAYER_ORDER:
            return rel.stem
        # 包根文件：豁免者返回 None，未豁免者返回其文件名（必然不在 LAYER_ORDER 中，
        # 从而在 main() 里被识别为"未声明归属的文件"并报出）
        if rel.parts[0] in ROOT_LEVEL_EXEMPT:
            return None
        return f"<root:{rel.parts[0]}>"
    if rel.parts[0] in ROOT_LEVEL_EXEMPT:
        # 子目录豁免（插件包：不是流水线的层；核心反向 import 由专门检查守）
        return None
    return rel.parts[0]


def _walk_without_version_lazy(tree: ast.AST, path: Path) -> list[ast.AST]:
    """Traverse AST nodes, skipping lazy protocol-version lookup inside version.protocol_versions()."""
    if path.relative_to(SRC) != Path("version.py"):
        return list(ast.walk(tree))
    nodes: list[ast.AST] = []
    stack: list[ast.AST] = [tree]
    while stack:
        cur = stack.pop()
        if isinstance(cur, ast.FunctionDef) and cur.name == "protocol_versions":
            continue
        nodes.append(cur)
        stack.extend(ast.iter_child_nodes(cur))
    return nodes


def parse_imports(path: Path) -> tuple[list[str], bool]:
    """返回 (little_crew 内部导入的目标层列表, 是否使用了 sys.path 操控)。"""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    targets: list[str] = []
    uses_syspath = False

    def record(parts: list[str]) -> None:
        if len(parts) >= 2 and parts[0] == "little_crew" and parts[1] in LAYER_ORDER:
            targets.append(parts[1])

    package = ["little_crew", *path.relative_to(SRC).parts[:-1]] if path.is_relative_to(SRC) else []
    for node in _walk_without_version_lazy(tree, path):
        if isinstance(node, ast.Import):
            for alias in node.names:
                record(alias.name.split("."))
        elif isinstance(node, ast.ImportFrom):
            parts = node.module.split(".") if node.module else []
            if node.level:
                if node.level > len(package):
                    continue
                parts = package[:len(package) - node.level + 1] + parts
            if parts == ["little_crew"]:
                for alias in node.names:
                    record(parts + alias.name.split("."))
            else:
                record(parts)
        elif isinstance(node, ast.Call):
            func = node.func
            # 检测 sys.path.insert / sys.path.append
            if (isinstance(func, ast.Attribute)
                    and func.attr in ("insert", "append", "extend")
                    and isinstance(func.value, ast.Attribute)
                    and func.value.attr == "path"):
                uses_syspath = True

    return targets, uses_syspath


def _check_config_precedence() -> list[str]:
    """钉住配置取值的三条规则（改动会让它们变红）。

    ⚠️ 这三条都**看着像细节、错了却极难排查**，所以必须有测试：

    ① **非空才遮蔽**：空值不参与。否则把 `.env.example` 拷成 `.env`
       后满屏的 `KEY=` 会挡住项目外秘密文件里的真值 ——
       表现是"明明配了却读不到"。
    ② **`config/.env` 优先于秘密文件**：本机配置要能覆盖共享凭据。
    ③ **秘密文件必须能缺失**：缺它应当走默认值，
       **不能让所有命令（含 `--help`）都失败**。
    """
    import tempfile
    from pathlib import Path as _P

    sys.path.insert(0, str(ROOT / "src"))
    from little_crew import config as C

    bad: list[str] = []
    with tempfile.TemporaryDirectory() as td:
        tmp = _P(td)
        (tmp / "config").mkdir()
        (tmp / "pyproject.toml").write_text("", encoding="utf-8")
        secrets = tmp / "secrets.env"
        secrets.write_text("K=realsecret\nONLY=sec\n", encoding="utf-8")

        saved = os.environ.pop("K", None), os.environ.pop("ONLY", None)
        os.environ["LC_SECRETS_FILE"] = str(secrets)
        try:
            # ① 空值不遮蔽
            (tmp / "config" / ".env").write_text("K=\n", encoding="utf-8")
            got = C.env_value("K", "dflt", root=tmp)
            if got != "realsecret":
                bad.append(
                    f"空值遮蔽了秘密文件：K 取到 {got!r}，应为 'realsecret'。"
                    f"`config/.env` 里的 `K=` 是**空串**，不该赢过秘密文件的真值"
                    f"（否则 .env.example 拷成 .env 就会让配置失效）")

            # ② .env 的非空值优先
            (tmp / "config" / ".env").write_text("K=fromdotenv\n",
                                                 encoding="utf-8")
            got = C.env_value("K", "dflt", root=tmp)
            if got != "fromdotenv":
                bad.append(
                    f"`config/.env` 没有优先于秘密文件：K 取到 {got!r}，"
                    f"应为 'fromdotenv'（本机配置要能覆盖共享凭据）")

            # ③ 秘密文件缺失不抛异常
            os.environ["LC_SECRETS_FILE"] = str(tmp / "nope.env")
            try:
                got = C.env_value("ONLY", "dflt", root=tmp)
            except Exception as e:                              # noqa: BLE001
                bad.append(f"秘密文件缺失时抛了异常：{type(e).__name__}: {e}"
                           f"（应当安静地走默认值）")
            else:
                if got != "dflt":
                    bad.append(f"秘密文件缺失时应取默认值，实取 {got!r}")
        finally:
            os.environ.pop("LC_SECRETS_FILE", None)
            for k, v in zip(("K", "ONLY"), saved):
                if v is not None:
                    os.environ[k] = v
    return bad


# ---------------------------------------------------------------------------
# 存储守卫 ⑥：`.gitignore` 不得误伤源码包
# ---------------------------------------------------------------------------
#
# ## 这条守卫是怎么来的
#
# 2026-10-17 真实事故：`.gitignore` 里写了裸的 `models/`，
# 而 gitignore 的**裸名字会匹配任意深度** —— 于是
# `src/little_crew/models/` 被整体忽略，**4 个源文件从未入库**。
# 任何人 clone 下来 `import little_crew.models` 直接失败。
#
# 更糟的是它**不会报错**：`git status` 干净、本机测试全过、
# `git ls-files | grep models` 空空如也却被误判成"空目录"。
# 是 `git archive` 干净快照验证才抓到的。
#
# ## 为什么必须机器守
#
# 因为这类错误的**表现形式是"什么都没发生"** ——
# 只有把"规则会不会匹配到源码包"这件事跑一遍，才能看见它。
# 靠人读 .gitignore 是看不出来的（`models/` 看起来完全合理）。
#
# ## 判据
#
# `.gitignore` 里**未锚定**（不以 `/` 开头）的目录规则，
# 不允许匹配到 `src/little_crew/` 下的任何包目录名。

def _check_gitignore_shadows_src() -> list[str]:
    """`.gitignore` 里未锚定的规则不得匹配到源码包目录。**返回违规说明列表。**

    沿用本文件既有约定：返回 list[str]，空列表 = 通过。
    """
    gi = ROOT / ".gitignore"
    if not gi.is_file():
        return [".gitignore 不存在，无法校验"]

    src = ROOT / "src" / "little_crew"
    if not src.is_dir():
        return [f"找不到源码包目录 {src}"]
    pkgs = sorted(p.name for p in src.iterdir()
                  if p.is_dir() and p.name != "__pycache__")
    if not pkgs:
        return ["源码包目录为空，无法校验"]

    patterns = [ln.strip() for ln in gi.read_text(encoding="utf-8").splitlines()
                if ln.strip() and not ln.strip().startswith(("#", "!"))]

    problems: list[str] = []
    for pat in patterns:
        if pat.startswith("/"):
            continue                     # 已锚到根 -> 不会命中 src/ 下面
        base = pat.rstrip("/")
        if not base or "/" in base:
            continue                     # 带子路径的不会命中包目录
        for pkg in pkgs:
            if pkg == base or fnmatch.fnmatchcase(pkg, base):
                problems.append(
                    f".gitignore 规则 `{pat}` 会误伤 src/little_crew/{pkg}/"
                    f"（未锚定 -> 匹配任意深度）"
                    f"；应改成 `/{pkg}/` 只忽略根目录的同名目录")
    return problems


# ---------------------------------------------------------------------------
# 存储守卫 ⑦：`.gitignore` 裸规则的**作用范围**（不止 src）
# ---------------------------------------------------------------------------
#
# ⑥ 只查了 `src/little_crew/` 的包名。2026-11-23 发现同一类错误的另一个受害者：
# `.gitignore` 的 `comfyui*/` 本意是"根目录下有人把 ComfyUI 解压进来了"，
# 而裸名字匹配**任意深度** —— 于是 `research/comfyui-internals/`
# （ComfyUI 源码快照；docs/01 与 capability/comfy_interfaces.py 都引它当行号依据）
# 被整目录吞掉：`git status` 干净、clone 下来却"引用在、证据不在"。
#
# 判据：**裸名字规则只允许命中构建产物名**；有意图的忽略必须写成带路径形式
# （`research/**/cache/`、`/outputs/`、`research/comfyui-internals/*.py`）。
# 这样"误伤"与"有意"在盘上可区分，而不是靠谁记得。

_PROTECTED_SCOPE_ROOTS: tuple[str, ...] = (
    "src/little_crew", "frontend/src", "tests", "docs", "research", "assets",
)

#: **允许**到处生效的构件名 —— 它们是工具自动生成的，任何深度都该被忽略
#: （`__pycache__` 出现在哪一层都不是"证据"）。这张表是"裸名字"的准入名单：
#: 不在表里的裸名字就是可疑的（`comfyui*` 就是被这条抓到的）。
_ARTIFACT_NAMES: frozenset[str] = frozenset({
    "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache",
    ".idea", ".vscode", ".venv", "venv", "build", "dist", "node_modules",
    "htmlcov", ".tox", ".nox", ".eggs", "pip-wheel-metadata",
})


def _check_gitignore_scope() -> list[str]:
    """裸规则不得命中受保护根下的任何目录。**返回违规说明列表。**"""
    gi = ROOT / ".gitignore"
    if not gi.is_file():
        return [".gitignore 不存在，无法校验"]

    patterns = [ln.strip() for ln in gi.read_text(encoding="utf-8").splitlines()
                if ln.strip() and not ln.strip().startswith(("#", "!"))]

    problems: list[str] = []
    for pat in patterns:
        if pat.startswith("/"):
            continue                     # 已锚到根：作用范围是明确的
        base = pat.rstrip("/")
        if not base or "/" in base:
            continue                     # 带路径的规则 -> 意图明确
        if base in _ARTIFACT_NAMES:
            continue                     # 工具自动生成物：到处忽略是合理的
        for rel in _PROTECTED_SCOPE_ROOTS:
            d = ROOT / rel
            if not d.is_dir():
                continue
            for child in sorted(d.iterdir()):
                if not child.is_dir() or child.name in _ARTIFACT_NAMES:
                    continue
                if fnmatch.fnmatchcase(child.name, base):
                    problems.append(
                        f".gitignore 裸规则 `{pat}` 命中了 {rel}/{child.name}/"
                        f"（裸名字匹配任意深度）。若是有意忽略，请写成带路径的"
                        f"形式（如 `{rel}/{child.name}/`）；若是兜底规则，请锚到根"
                        f"（`/{base}/`）")
    return problems


# ---------------------------------------------------------------------------
# 存储守卫 ⑧：前后端边界
# ---------------------------------------------------------------------------
#
# 一条目录规则写"前端在 frontend/、后端在 src/little_crew/"，不等于分离。
# 真正要断的是**互相伸手**：
#   ① 后端读前端目录（0.9.0 之前的 `runtime/node_workflow_media.py` 读
#      `frontend/public/demo/*.jpg` 当演示帧）；
#   ② 前端 import 后端包内文件（0.9.0 之前的 `workflowContracts.ts` 用
#      `../../../../src/little_crew/runtime/workflow_contracts.json`）；
#   ③ 两端各自留一份"契约副本"然后慢慢漂移。
#
# 所以规则只有一条：**两端只允许在 `contracts/` 交汇，且只有那一份文件。**
# 注释与 docstring 不算违规 —— 它们本来就要提到对方（否则解释不清边界）。

_CONTRACT_FILE = "contracts/workflow_contracts.json"


def _docstring_constant_ids(tree: ast.AST) -> set[int]:
    """收集 docstring 对应的 `ast.Constant` 的 id（这些不计入"引用"）。"""
    ids: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef,
                             ast.AsyncFunctionDef)):
            body = getattr(node, "body", []) or []
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value,
                                                                     ast.Constant):
                ids.add(id(body[0].value))
    return ids


def _check_frontend_backend_boundary() -> list[str]:
    """前后端只能通过 `contracts/` 交汇。**返回违规说明列表。**"""
    problems: list[str] = []
    pkg = ROOT / "src" / "little_crew"
    front = ROOT / "frontend"
    if not pkg.is_dir():
        return [f"找不到后端包目录 {pkg}"]
    if not front.is_dir():
        return [f"找不到前端目录 {front}"]

    # ① 后端不得引用前端目录（只看字符串常量，注释/docstring 豁免）
    for p in sorted(pkg.rglob("*.py")):
        try:
            tree = ast.parse(p.read_text(encoding="utf-8", errors="replace"))
        except SyntaxError:
            continue
        doc_ids = _docstring_constant_ids(tree)
        for node in ast.walk(tree):
            if not isinstance(node, ast.Constant) or not isinstance(node.value, str):
                continue
            if id(node) in doc_ids:
                continue
            if re.search(r"(^|[/\\])frontend([/\\]|$)", node.value):
                problems.append(
                    f"后端引用了前端目录：{p.relative_to(ROOT)}:{node.lineno} "
                    f"{node.value[:60]!r} —— 后端不得读 frontend/（演示素材归 assets/）")

    # ② 前端 import 只允许落在 frontend/ 与 contracts/
    for p in sorted((front / "src").rglob("*.ts")) + sorted(
            (front / "src").rglob("*.tsx")):
        for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
            stripped = line.strip()
            if stripped.startswith(("//", "*", "/*")):
                continue
            for spec in re.findall(r"""from\s+["']([^"']+)["']""", line):
                if not spec.startswith("."):
                    continue
                target = (p.parent / spec).resolve()
                try:
                    rel = target.relative_to(ROOT)
                except ValueError:
                    problems.append(
                        f"前端 import 解析到仓库外：{p.relative_to(ROOT)} -> {spec}")
                    continue
                if rel.parts[0] not in ("frontend", "contracts"):
                    problems.append(
                        f"前端 import 越界：{p.relative_to(ROOT)} -> {spec}"
                        f"（落到 {rel}；只允许 frontend/ 与 contracts/）")

    # ②b 两种语言的源文件不得混进对方目录
    for p in sorted(front.rglob("*.py")):
        if "node_modules" in p.parts or "dist" in p.parts:
            continue
        problems.append(f"前端目录里出现 Python 源文件：{p.relative_to(ROOT)}")
    for pat in ("*.ts", "*.tsx", "*.css"):
        for p in sorted(pkg.rglob(pat)):
            problems.append(f"后端包目录里出现前端源文件：{p.relative_to(ROOT)}")

    # ③ 共享契约必须存在，且两端各读**同一份**
    contract = ROOT / _CONTRACT_FILE
    if not contract.is_file():
        problems.append(f"{_CONTRACT_FILE} 缺失 —— 前后端唯一共享面必须存在")
    else:
        backend = pkg / "runtime" / "node_workflow.py"
        frontend = front / "src" / "features" / "canvas" / "workflowContracts.ts"
        if not backend.is_file() or "contracts" not in backend.read_text(
                encoding="utf-8", errors="replace"):
            problems.append(
                f"{backend.relative_to(ROOT)} 没有从 contracts/ 读契约 —— "
                f"后端不得自带副本（两份契约必然漂移）")
        if not frontend.is_file() or _CONTRACT_FILE not in frontend.read_text(
                encoding="utf-8", errors="replace"):
            problems.append(
                f"{frontend.relative_to(ROOT)} 没有 import {_CONTRACT_FILE} —— "
                f"前端不得自带副本（两份契约必然漂移）")
    return problems


def _check_role_engine_contracts() -> list[str]:
    """三契约交叉守卫：DEFAULT_ROSTER / workflow_contracts / engines / role_params 必须对齐。"""
    import json

    problems: list[str] = []
    src_path = str(ROOT / "src")
    if src_path not in sys.path:
        sys.path.insert(0, src_path)

    from little_crew.agent.roster import DEFAULT_ROSTER
    from little_crew.runtime import director_harness, node_workflow

    engines_path = ROOT / "contracts" / "engines.json"
    wf_path = ROOT / "contracts" / "workflow_contracts.json"
    rp_path = ROOT / "contracts" / "role_params.json"
    for p in (engines_path, wf_path, rp_path):
        if not p.is_file():
            problems.append(f"契约文件缺失：{p.relative_to(ROOT)}")
    if problems:
        return problems

    engines_data = json.loads(engines_path.read_text(encoding="utf-8"))
    wf_contracts = json.loads(wf_path.read_text(encoding="utf-8"))
    role_params = json.loads(rp_path.read_text(encoding="utf-8"))

    roster_by_id = {str(s.agent_id): s for s in DEFAULT_ROSTER}
    wf_ids = set(wf_contracts)
    rp_ids = set(role_params.get("roles") or {})
    if set(roster_by_id) != wf_ids:
        problems.append(
            f"默认名册与 workflow_contracts 职位集合不一致："
            f"名册多={sorted(set(roster_by_id) - wf_ids)}，"
            f"契约多={sorted(wf_ids - set(roster_by_id))}"
        )
    if set(roster_by_id) != rp_ids:
        problems.append(
            f"默认名册与 role_params.roles 职位集合不一致："
            f"名册多={sorted(set(roster_by_id) - rp_ids)}，"
            f"参数表多={sorted(rp_ids - set(roster_by_id))}"
        )

    all_outputs: set[str] = set()
    for spec in DEFAULT_ROSTER:
        all_outputs.update(str(x) for x in (spec.produces or ()))
    for entry in wf_contracts.values():
        all_outputs.update(str(x) for x in (entry.get("outputs") or ()))

    all_products: dict[str, tuple[str, dict]] = {}
    for engine_name, engine_entry in (engines_data.get("engines") or {}).items():
        for artifact, product in (engine_entry.get("products") or {}).items():
            all_products[artifact] = (engine_name, product)
            provider = str(product.get("provider") or "")
            if provider not in roster_by_id:
                problems.append(f"engines.json 产物 {artifact!r} 的 provider={provider!r} 不在默认名册")
                continue
            wf_outs = set((wf_contracts.get(provider) or {}).get("outputs") or ())
            if artifact not in wf_outs:
                problems.append(f"workflow_contracts[{provider!r}].outputs 缺少引擎产物 {artifact!r}")
            spec_outs = {str(x) for x in (roster_by_id[provider].produces or ())}
            if artifact not in spec_outs:
                problems.append(f"{provider}.SPEC.produces 缺少引擎产物 {artifact!r}")

    allowed_external = {"source.novel", "episode.master", "delivery.evidence"}
    def _check_inputs(role_id: str, scope_name: str, spec_dict: dict) -> None:
        for port_key in ("required", "optional", "many", "any"):
            for art in spec_dict.get(port_key) or ():
                if art not in all_outputs and art not in allowed_external:
                    problems.append(
                        f"workflow_contracts[{role_id!r}].{scope_name}.{port_key} 引用了无人产出的产物 {art!r}"
                    )

    for role_id, entry in wf_contracts.items():
        _check_inputs(role_id, "role", entry)
        for variant_name, variant_spec in (entry.get("variants") or {}).items():
            if isinstance(variant_spec, dict):
                _check_inputs(role_id, f"variants[{variant_name!r}]", variant_spec)

    num_controls = engines_data.get("numericControls") or {}
    img_fields = (((role_params.get("groups") or {}).get("image") or {}).get("fields") or {})
    for key, spec in num_controls.items():
        expected_bounds = (spec["min"], spec["max"])
        actual_bounds = node_workflow.PARAM_NUMBERS.get(key)
        if actual_bounds != expected_bounds:
            problems.append(
                f"node_workflow.PARAM_NUMBERS[{key!r}]={actual_bounds} 与 engines.json {expected_bounds} 不一致"
            )
        if key in ("width", "height", "steps", "seed") and key in img_fields:
            rp_bounds = (img_fields[key].get("min"), img_fields[key].get("max"))
            if rp_bounds != expected_bounds:
                problems.append(
                    f"role_params.json image.{key} 范围 {rp_bounds} 与 engines.json {expected_bounds} 不一致"
                )

    default_prods = set(engines_data.get("defaultProducts") or ())
    extra_prods = set(engines_data.get("storyboardDefaultExtras") or ())
    if not (default_prods <= set(all_products)):
        problems.append(f"engines.json defaultProducts 含未注册产物：{sorted(default_prods - set(all_products))}")
    if not (extra_prods <= set(all_products)):
        problems.append(f"engines.json storyboardDefaultExtras 含未注册产物：{sorted(extra_prods - set(all_products))}")

    gates = set(engines_data.get("gateArtifacts") or ())
    review_products = set(((engines_data.get("engines") or {}).get("review") or {}).get("products") or {})
    if not (gates <= review_products):
        problems.append(f"engines.json gateArtifacts 必须都在 review 引擎下：{sorted(gates - review_products)}")
    if gates != set(director_harness._GATES):
        problems.append(f"director_harness._GATES={sorted(director_harness._GATES)} 与 engines.json gateArtifacts={sorted(gates)} 不一致")

    return problems


# ---------------------------------------------------------------------------
# 存储守卫 ⑨：`*_check.py` 的命名契约
# ---------------------------------------------------------------------------
#
# 项目里 `*_check.py` 是一个**有含义的后缀**：可独立运行的套件
# （有 `main()`、打印「结果：n/m 通过」、登记在 `tests/run_all.py`）。
# 2026-11-23 发现 `review/voice_check.py` 其实是库模块（被两个模块 import），
# 只因名字带了 `_check` 就被当成"漏登记的套件"——已改名 `voice_metrics.py`。
# 这条守卫让下次同类混用直接变红，而不是靠人肉扫。

def _check_check_module_contract() -> list[str]:
    """`*_check.py` 必须是可独立运行的注册套件。**返回违规说明列表。**"""
    run_all = ROOT / "tests" / "run_all.py"
    if not run_all.is_file():
        return ["tests/run_all.py 不存在，无法校验自检登记"]
    registry = run_all.read_text(encoding="utf-8", errors="replace")

    problems: list[str] = []
    src = ROOT / "src"
    for p in sorted((src / "little_crew").rglob("*_check.py")):
        if "__pycache__" in p.parts:
            continue
        mod = ".".join(p.relative_to(src).with_suffix("").parts)
        body = p.read_text(encoding="utf-8", errors="replace")
        if "def main(" not in body:
            problems.append(
                f"{mod} 名字是自检脚本但没有 main() —— 库模块请改名"
                f"（例如 `voice_check.py` -> `voice_metrics.py`）")
        if "结果：" not in body:
            problems.append(
                f"{mod} 不打印「结果：n/m 通过」—— run_all 只能靠退出码判定，"
                f"条数会丢失（也就发现不了「用例被误删」）")
        if mod not in registry:
            problems.append(
                f"{mod} 未登记在 tests/run_all.py —— 全量套件不会跑它，"
                f"它的存在等于没有")
    return problems


# ---------------------------------------------------------------------------
# 存储守卫 ⑩：文档编号
# ---------------------------------------------------------------------------
#
# 2026-11-23 的实际情况：`docs/` 里 04–11、13–19 是删文档留下的空洞，附录 A
# 被删后只剩 B/C（字母也不连续），新文档只能"接着往上加"。于是编号失去意义 ——
# 看编号既猜不出分组，也判断不出新旧。
#
# 规则（与 docs/README.md 的「编号规则」同源）：
#   · `NN-标题.md`      —— 编号分 0x/1x/2x… 组，**组内从 N0 连续、不留空号**
#   · `附录X-标题.md`   —— 字母从 A 连续
#   · 每份文档都要出现在 `docs/README.md` 的索引里（否则等于没人找得到）
#   · 文件名不带年份（日期属于内容）
# 删文档时"把后面编号前移 + 改引用"是硬要求，不是风格问题。
_DOC_NUMBERED = re.compile(r"^(?P<num>\d{2})-(?P<title>[^-].*)\.md$")
_DOC_APPENDIX = re.compile(r"^附录(?P<letter>[A-Z])-(?P<title>.+)\.md$")
_DOC_YEAR = re.compile(r"(?:19|20)\d{2}")


def _check_docs_numbering() -> list[str]:
    """docs/ 的编号必须成组连续、且全部进索引。**返回违规说明列表。**"""
    docs = ROOT / "docs"
    if not docs.is_dir():
        return ["docs/ 目录不存在"]
    readme = docs / "README.md"
    if not readme.is_file():
        return ["docs/README.md 不存在 —— 文档索引是编号规则的单一来源"]
    index = readme.read_text(encoding="utf-8", errors="replace")

    problems: list[str] = []
    groups: dict[int, list[int]] = {}
    letters: list[str] = []

    for script in docs.rglob("*.py"):
        problems.append(f"可执行脚本应移至 tools/experiments，发现 {script.relative_to(ROOT)}")

    for p in sorted(docs.glob("*.md")):
        if p.name == "README.md":
            continue
        numbered = _DOC_NUMBERED.match(p.name)
        appendix = _DOC_APPENDIX.match(p.name)
        if numbered:
            num = int(numbered.group("num"))
            groups.setdefault(num // 10, []).append(num)
        elif appendix:
            letters.append(appendix.group("letter"))
        else:
            problems.append(
                f"docs/{p.name} 不符合编号规则：应为 `NN-标题.md`（00–99）"
                f"或 `附录X-标题.md`")
            continue
        if p.name not in index:
            problems.append(
                f"docs/{p.name} 没有出现在 docs/README.md 的索引里 —— "
                f"没进索引的文档等于没人找得到")
        if _DOC_YEAR.search(p.name):
            problems.append(
                f"docs/{p.name} 文件名里带年份 —— 日期属于内容，不属于编号")

    for tens, nums in sorted(groups.items()):
        want = list(range(tens * 10, tens * 10 + len(nums)))
        if sorted(nums) != want:
            problems.append(
                f"docs/ 的 {tens}x 组编号有空洞或重复：{sorted(nums)}"
                f"（组内必须从 {tens}0 起连续；删文档后要把后面编号前移并改引用）")

    if letters:
        want_letters = [chr(ord("A") + i) for i in range(len(letters))]
        if sorted(letters) != want_letters:
            problems.append(
                f"docs/ 的附录编号必须从 A 起连续：{sorted(letters)}")
    return problems


# ---------------------------------------------------------------------------
# 存储守卫 ⑪：`research/` 的索引
# ---------------------------------------------------------------------------
#
# 2026-11-23 的数：32 个一级目录里 21 个没有 README —— 证据在，但"这是什么、
# 什么条件跑出来的、怎么复现"只能靠猜。补 21 份小 README 会立刻腐烂，
# 所以改成**一份索引**（`research/README.md`）+ 一条守卫：每个一级目录都要在
# 索引里有一行。加目录的人顺手加一行，成本最低、也不容易忘。
def _check_research_index() -> list[str]:
    """`research/` 的每个一级目录都必须在 `research/README.md` 里登记。**返回违规说明列表。**"""
    res = ROOT / "research"
    if not res.is_dir():
        return ["research/ 目录不存在"]
    index = res / "README.md"
    if not index.is_file():
        return ["research/README.md 不存在 —— 证据目录需要一个索引说明它是什么"]
    text = index.read_text(encoding="utf-8", errors="replace")
    problems: list[str] = []
    for d in sorted(p for p in res.iterdir() if p.is_dir()):
        if d.name in ("__pycache__",):
            continue
        if f"`{d.name}`" not in text:
            problems.append(
                f"research/{d.name}/ 没有在 research/README.md 的索引里登记 —— "
                f"补一行（内容 + 样本条件 + 有无独立 README）")
    return problems


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001
        pass

    if not SRC.exists():
        print(f"错误：源码目录不存在 {SRC}")
        return 2

    violations: list[str] = []
    checked = 0
    edges: set[tuple[str, str]] = set()
    layers_present: dict[str, list[str]] = {}

    for path in sorted(SRC.rglob("*.py")):
        src_layer = layer_of(path)
        rel = path.relative_to(SRC)

        # 包根的直接成员：豁免者（__init__.py 等）跳过；未豁免者报违规，
        # 避免新增文件因放在包根而静默绕过整个守卫。
        if src_layer is None:
            continue
        if src_layer not in LAYER_ORDER:
            violations.append(
                f"未声明归属：{rel} 位于包根但不在 ROOT_LEVEL_EXEMPT 中。"
                f"请把它移入某个层，或显式加入豁免清单并说明理由"
            )
            continue

        checked += 1
        layers_present.setdefault(src_layer, []).append(path.name)

        targets, uses_syspath = parse_imports(path)

        # R3：禁止 sys.path 操控
        if uses_syspath:
            violations.append(f"R3 违反（sys.path 操控）: {rel}")

        for dst_layer in targets:
            if dst_layer == src_layer:
                continue
            edges.add((src_layer, dst_layer))

            # R2：ir 不得依赖任何兄弟包
            if src_layer == "ir" and dst_layer in FORBIDDEN_IN_IR:
                violations.append(f"R2 违反（ir 依赖了 {dst_layer}）: {rel}")
                continue

            src_i = LAYER_ORDER.index(src_layer)
            dst_i = LAYER_ORDER.index(dst_layer)

            # 高层 -> 低层：合法
            if src_i > dst_i:
                continue
            # 同层：仅白名单
            if src_i == dst_i and (src_layer, dst_layer) in ALLOWED_SAME_LEVEL:
                continue
            # 低层 -> 高层：违规
            violations.append(
                f"R1 违反（反向依赖 {src_layer} -> {dst_layer}）: {rel}"
            )

    # ---------- 输出 ----------
    print("=" * 74)
    print("架构依赖守卫")
    print("=" * 74)
    print(f"扫描源文件: {checked}")
    print()
    print("已存在的层:")
    for layer in LAYER_ORDER:
        if layer in layers_present:
            files = ", ".join(sorted(layers_present[layer]))
            print(f"  [{LAYER_ORDER.index(layer)}] {layer:12} {files}")
        else:
            print(f"  [{LAYER_ORDER.index(layer)}] {layer:12} (未实现)")
    print()
    print("层间依赖边（应全部为 高层 -> 低层）:")
    if not edges:
        print("  （无）")
    for src_layer, dst_layer in sorted(edges):
        src_i, dst_i = LAYER_ORDER.index(src_layer), LAYER_ORDER.index(dst_layer)
        ok = src_i > dst_i or (src_layer, dst_layer) in ALLOWED_SAME_LEVEL
        print(f"  {'OK ' if ok else 'BAD'} {src_layer:12} -> {dst_layer}")
    print()

    if violations:
        print(f"发现 {len(violations)} 处架构违规：")
        for v in violations:
            print(f"  X {v}")
        print("=" * 74)
        print("结果：FAIL")
        return 1

    print("结果：PASS（依赖方向全部合规）")
    print("=" * 74)
    return 0


# ==========================================================================
# 存储规范守卫
# ==========================================================================

ROOT = Path(__file__).resolve().parents[1]

#: 项目根**只允许**出现的条目。依据 `STRUCTURE.md` §1 目录职责表。
#:
#: ⚠️ **为什么这条检查必须存在**：`STRUCTURE.md` 早就写清了目录职责，
#: 但它只是文档 —— 2026-10-12 那轮 P3 验证里，我仍然在项目根堆了
#: 10 个一次性探针脚本（`_probe*.py` / `_chk*.py`）、自创了一个
#: `outputs/previs_explain/`（结构表里根本没这个位置）、
#: 并把实验中间产物留在了 `outputs/` 下。
#:
#: **规范没有机器检查，就等于没有规范。** 这条守卫把它变成会失败的测试。
ALLOWED_ROOT_ENTRIES: frozenset[str] = frozenset({
    # 目录（§1 目录职责表逐条对应）
    "src", "frontend", "tests", "config", "docs", "research", "outputs", "logs",
    # 独立校验脚本（2026-11-04）：`tools/verify_evidence.py`
    #
    # 独立的意义：只用标准库、不 import little_crew，
    # 这样它能核验「证据链说的和盘上的一致」，而不依赖被核验方。
    # 放进 src/ 会变成「被测系统自己给自己出证明」。
    "tools",
    # 资产库（2026-11-05）：跨集复用的角色定妆图 ——
    # `assets/characters/<名字>/anchor.png`。
    # 它**不属于任何一集**，所以不能放 outputs/（那里会定期清理）；
    # `runtime/anchors.discover()` 会先找工作目录、再退到这里。
    "assets",
    # 前代实现（v0.3.0，LangGraph 版）。
    #
    # ⚠️ 它**不是本项目的一部分**，是**同仓库的历史归档**。
    # 2026-10-12 把 v0.4.0 提为仓库主体时，v0.3.0 整体移到这里。
    # 它有自己的 src/tests/docs（在 legacy/ 内部），但**不参与本项目的
    # 层序检查与测试** —— 守卫只认本项目自己的 src/ 与 tests/。
    #
    # ⚠️ **本机真源（ds.8）里没有这个目录**，它只存在于仓库副本（ds.6）。
    # 白名单必须包含它，否则**同一份文件在仓库里会挂、在真源里却过** ——
    # 而那正是踩过的坑（同步文件时把这条冲掉了，仓库副本立刻 FAIL）。
    # 白名单多列一个不存在的目录是**无害**的：检查是"根里的条目 ∈ 白名单"，
    # 不是"白名单 ⊆ 根里的条目"。
    "legacy",
    # 前后端共享契约（2026-11-23）：**唯一**允许两端同时读的目录。
    #
    # 为什么必须单独一层而不是塞进某一侧：`workflow_contracts.json`
    # 同时被后端（`runtime/node_workflow.py`，运行期）与前端
    # （`frontend/src/features/canvas/workflowContracts.ts`，构建期）读取。
    # 放在任一侧，另一侧就只能用 `../../` 伸手进对方内部 —— 那正是
    # "前后端分离"没断开的那一条。移到根 `contracts/` 后，边界是结构性的，
    # 并由 `_check_frontend_backend_boundary()` 持续检查。
    "contracts",
    # 入库的顶层文件
    "README.md", "STRUCTURE.md", "ARCHITECTURE.md", "CHANGELOG.md",
    # HANDOFF.md（2026-11-18）：**上下文到上限时的续跑入口**。
    # 它必须是顶层文件——放在 docs/ 里会在"先读哪份"的问题上再多一层路径，
    # 而且它只写"当前状态 + 待做队列 + 纪律"，不属于设计/调研文档，故不入 docs/。
    # 同批补进 STRUCTURE.md §1 目录职责表（规范与守卫必须同源）。
    "HANDOFF.md",
    "pyproject.toml", ".gitignore",
    #: 换行符策略（2026-10-17）。仓库 blob 存 LF、工作区可能 CRLF，
    #: 没有它 `git status` 会被纯换行符差异刷满（实测 41 个假改动），
    #: 真改动淹没在噪声里 —— 那会让"看 git status"这件事失去意义。
    ".gitattributes",
    # 许可：`README.md` 与 `pyproject.toml` 都声明 Apache-2.0，
    # 而**没有 LICENSE 文件的公开仓库在法理上等于未授予任何许可** ——
    # 三者必须一致，所以它必须在白名单里（2026-10-12 补）
    "LICENSE",
    # 允许存在但不入库的本地状态
    #
    # ⚠️ 三个 `*_cache` **必须在这里**：它们由工具**自动创建在项目根**，
    # 不是人手放的。不进白名单的话，开发机上跑一次 pytest 就会让守卫失败 ——
    # 而那是**假警报**，假警报会训练人忽略守卫，比没有守卫更糟。
    ".venv", ".idea", ".vscode", ".git",
    ".pytest_cache", ".ruff_cache", ".mypy_cache",
    # 打包与任务入口（2026-11-12）：
    # `Dockerfile` 只装平台本体（ComfyUI/TTS/权重在外部，用环境变量指过去）；
    # `Makefile` / `make.ps1` 是同一组任务的两种写法（Windows 上用后者）。
    # `.dockerignore` 必须跟 Dockerfile 同源 —— 否则会把 outputs/research 打进镜像。
    "Dockerfile", ".dockerignore", "Makefile", "make.ps1",
})

#: 一次性脚本的命名特征 —— 出现在项目里即为违规。
#:
#: 这些前缀是**我实际用过的**：临时验证脚本一律以 `_` 开头，
#: 用完即删。写进守卫是为了让"忘了删"变成测试失败而不是靠记性。
TEMP_FILE_PREFIXES: tuple[str, ...] = ("_", "tmp_", "scratch_")


def _check_storage() -> list[str]:
    """检查项目根与 outputs/ 是否符合存储规范。"""
    bad: list[str] = []

    # ---- ① 项目根只能有白名单里的条目 ----
    for entry in sorted(ROOT.iterdir()):
        name = entry.name
        if name in ALLOWED_ROOT_ENTRIES:
            continue
        # 秘密目录有**专门**的提示：说"一次性脚本"会把人引到错的方向
        # （他该做的是把凭据挪出项目，不是"用完即删"）。
        if "secret" in name.lower() or name in (".env", ".env.local"):
            bad.append(
                f"项目根出现疑似秘密文件 {name!r} —— 秘密凭据必须放"
                f"项目**外**（如 D:\\AI\\_secrets），见 STRUCTURE.md §2")
        elif name.startswith(TEMP_FILE_PREFIXES):
            bad.append(
                f"项目根有一次性脚本 {name!r} —— 验证脚本不入库，"
                f"应放项目外（如 D:\\AI\\_dsh_tmp）或用完即删")
        elif name.endswith(".py"):
            bad.append(
                f"项目根有 Python 文件 {name!r} —— §1：业务代码进 "
                f"src/little_crew/，测试进 tests/，两者都不该在根目录")
        else:
            bad.append(
                f"项目根有未登记的条目 {name!r} —— §1 目录职责表里没有它。"
                f"若是新增的顶层文件，请先更新 STRUCTURE.md §1 与白名单")

    # ---- ② outputs/ 下不得出现"实验中间物" ----
    #
    # `outputs/` 本身是合法的（协议规定的产物目录），但**一次验证的中间产物
    # 不该长期留在项目里** —— 它们既不入库，又会让 `outputs/` 无限膨胀，
    # 且下次跑同一实验时会与旧结果混淆。
    out = ROOT / "outputs"
    if out.is_dir():
        for entry in sorted(out.iterdir()):
            if entry.name == ".gitkeep" or not entry.name.endswith("_nowm"):
                continue
            bad.append(
                f"outputs/{entry.name} 是对照实验的中间产物 —— "
                f"证据图应归档到 research/，中间产物应清理")

    # ---- ②b outputs/ 顶层只应有子目录与 .gitkeep ----
    #
    # 报告类文件（*.json / *.md）**属于证据，归 research/**。
    # 留在 outputs/ 的后果：它不入库，于是被引用的数字**随 outputs/ 清理而消失**。
    # 这条是实际犯过的错：m5_gate_report.json 同时存在两处，
    # 而 outputs/ 那份随时可能被清掉。
    if out.is_dir():
        for entry in sorted(out.iterdir()):
            if entry.is_dir() or entry.name == ".gitkeep":
                continue
            bad.append(
                f"outputs/{entry.name} 是文件 —— outputs/ 只放一次跑的产物。"
                f"若它是被文档引用的证据，请归 research/")

    # ---- ③ research/ 里不得有自己的 Python 包 ----
    #
    # §1：research/ 是**只读归档**，"任何被代码 import 的东西"禁止放这里。
    #
    # ⚠️ **必须排除第三方源码快照**（`src-*/`）：那些目录按 §1 与 `.gitignore`
    # 是**明确授权保留**的证据（可重新下载、属他人版权），里面有 `__init__.py`
    # 完全正常 —— 本项目的包结构禁令管的是**我们自己的**代码。
    res = ROOT / "research"
    if res.is_dir():
        for p in res.rglob("*.py"):
            parts = p.relative_to(res).parts
            if any(seg.startswith("src-") for seg in parts):
                continue                      # 第三方快照，跳过
            if p.name == "__init__.py":
                bad.append(
                    f"research/ 里有包结构文件 {p.relative_to(ROOT)} —— "
                    f"research 不是 Python 包（第三方快照 src-*/ 已豁免）")

    # ---- ④ 秘密凭据必须住在项目**外** ----
    #
    # `config/.env` 虽然在项目内且被 `.gitignore` 排除，但它位置在项目里 ——
    # 而项目迟早会被打包、压缩、复制、分享，**凭据的安全性就只依赖
    # "`.gitignore` 恰好写对了"**。一次 `git add -f`，或一次"拷走整个目录"
    # 就漏了。项目外那份**从位置上就不可能进版本库**。
    #
    # 所以这条守卫检查的不是"值有没有泄露"，而是**位置对不对** ——
    # 位置对了，泄露在结构上就不可能发生。
    secrets = ROOT / "_secrets"
    if secrets.exists():
        bad.append(
            "项目根出现 _secrets/ —— 秘密凭据必须放项目**外**"
            "（如 D:\\AI\\_secrets）。放在项目里，不进版本库就只靠 "
            ".gitignore 记得写对，而项目迟早会被整体拷走/打包")

    # 默认秘密文件的位置也必须是项目外的绝对路径
    try:
        sys.path.insert(0, str(ROOT / "src"))
        from little_crew.config import secrets_path
        sp = secrets_path()
        if sp.is_relative_to(ROOT):
            bad.append(
                f"config.secrets_path() 指向项目内（{sp}）—— "
                f"默认值应是项目外的绝对路径（见 config.py 的 "
                f"_DEFAULT_SECRETS）")
    except Exception:                                          # noqa: BLE001
        # 取不到不算违规：`config` 的导入失败由别的套件负责报。
        # 守卫只报**它自己**能证明的问题，不制造假警报。
        pass

    # ---- ⑤ `.env` 必须在 .gitignore 里 ----
    #
    # 这条看似多余（写了不就行了），但它防的是**有人改 .gitignore 时
    # 顺手删掉**。而删掉的后果不会立刻显形 —— 要等到某次 `git add -A`
    # 之后，凭据已经在历史里了。
    gi = ROOT / ".gitignore"
    if gi.is_file() and (ROOT / "config" / ".env").is_file():
        text = gi.read_text(encoding="utf-8", errors="replace")
        if ".env" not in text:
            bad.append(
                "`.gitignore` 里没有 `.env` —— 而 `config/.env` 存在。"
                "凭据文件必须被忽略，否则一次 git add -A 就进历史了")

    return bad


def storage_main() -> int:
    """结构与边界守卫的独立入口。"""
    print("=" * 74)
    print("结构与边界守卫（STRUCTURE.md §1 目录职责 · §2 凭据政策 · 前后端边界）")
    print("=" * 74)
    print(f"项目根: {ROOT}")
    print(f"白名单: {len(ALLOWED_ROOT_ENTRIES)} 个条目")
    print()
    problems = (_check_storage() + _check_config_precedence()
                + _check_gitignore_shadows_src() + _check_gitignore_scope()
                + _check_frontend_backend_boundary()
                + _check_role_engine_contracts()
                + _check_check_module_contract()
                + _check_docs_numbering() + _check_research_index())
    if not problems:
        print("结果：PASS（项目根合规 · 凭据在项目外 · 配置取值规则成立"
              " · .gitignore 作用范围正确 · 前后端只经 contracts/ 交汇"
              " · 职业与引擎三契约交叉对齐"
              " · 自检脚本全部登记 · 文档编号成组连续且全在索引里"
              " · research/ 证据目录全部登记）")
        print("=" * 74)
        return 0
    print(f"发现 {len(problems)} 处违规：")
    for p in problems:
        print(f"  X {p}")
    print("=" * 74)
    print("结果：FAIL")
    return 1


def maintainability_report() -> int:
    """可维护性提示：**不判失败**，只把超长方法与超大模块列出来。

    ## 为什么只提示不判失败

    `run()` 曾是 1511 行，一个方法里塞了剧本/分镜/渲染/视觉/配音/配乐/混流/成片，
    2026-11-09~10 的四个事故**全部**出在它里面：

      · `_wdv` 未定义 → 视觉闸静默不跑
      · `_film_s` 被删 → 音乐床与混流整段没跑
      · 视觉闸写在重渲之后 → 判出崩脸没人重画
      · 越权判定在修复之前 → 修复白做

    但"多少行算太长"没有客观阈值 —— 判失败会逼着人为了过检查而机械拆函数。
    所以这里**只报数**，让人看见趋势：变长要解释，变短是常态。
    """
    import ast
    from pathlib import Path

    root = Path(__file__).resolve().parents[1] / "src" / "little_crew"
    methods: list[tuple[int, str, str]] = []
    modules: list[tuple[int, str]] = []
    for f in root.rglob("*.py"):
        if f.name.endswith("_check.py") or f.name.startswith("test_"):
            continue
        try:
            tree = ast.parse(f.read_text(encoding="utf-8", errors="replace"))
        except SyntaxError:
            continue
        n = len(f.read_text(encoding="utf-8", errors="replace").splitlines())
        modules.append((n, str(f.relative_to(root))))
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                ln = node.end_lineno - node.lineno + 1
                methods.append((ln, str(f.relative_to(root)), node.name))

    print()
    print("=" * 74)
    print("可维护性提示（**不判失败**）")
    print("=" * 74)
    big = [m for m in sorted(methods, reverse=True) if m[0] >= 200][:6]
    if big:
        print("  超长方法（>=200 行）：")
        for ln, f, name in big:
            print(f"    {ln:5d} 行  {name:28s} {f}")
    else:
        print("  ✅ 没有 >=200 行的方法")
    huge = [m for m in sorted(modules, reverse=True) if m[0] >= 1500][:5]
    if huge:
        print("  超大模块（>=1500 行）：")
        for ln, f in huge:
            print(f"    {ln:5d} 行  {f}")
    print("  说明：这两张表是趋势指标。变长需要解释，不是自动有罪。")
    print("=" * 74)
    return 0


if __name__ == "__main__":
    _rc = main()
    if _rc == 0:
        print()
        _rc = storage_main()
    if _rc == 0:
        maintainability_report()
    raise SystemExit(_rc)
