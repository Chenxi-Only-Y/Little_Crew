"""同步并核对应用版本。

用法：python tests/bump_version.py OLD NEW
传入相同版本时只校验。README、文档索引和变更记录应随发行手动更新。
"""

from __future__ import annotations

import json
import pathlib
import re
import sys

BASE = pathlib.Path(__file__).resolve().parents[1]

#: 需要同步版本号的文件
PYTHON_VERSION_FILES = (
    "pyproject.toml",
    "src/little_crew/version.py",
)
APP_VERSION_FILES = ("config/project.toml", "frontend/package.json", "frontend/package-lock.json")


def pep440(v: str) -> str:
    """Support legacy dotted prereleases and the public 1.0.0-rc1 tag."""
    m = re.fullmatch(r"(\d+\.\d+\.\d+)-(alpha|beta|rc)\.?(\d+)", v)
    if not m:
        return v
    tag = {"alpha": "a", "beta": "b", "rc": "rc"}[m.group(2)]
    return f"{m.group(1)}{tag}{m.group(3)}"


def main() -> int:
    if len(sys.argv) != 3:
        print(__doc__)
        return 2
    old, new = sys.argv[1], sys.argv[2]
    old_p, new_p = pep440(old), pep440(new)

    print("=" * 70)
    print(f"版本提升: {old} -> {new}   (PEP440: {old_p} -> {new_p})")
    print("=" * 70)

    if old != new:
        updates = {
            "pyproject.toml": ((f'version = "{old_p}"', f'version = "{new_p}"', 1),),
            "src/little_crew/version.py": (
                (f'\nVERSION = "{old}"', f'\nVERSION = "{new}"', 1),
                (f'\nPEP440_VERSION = "{old_p}"', f'\nPEP440_VERSION = "{new_p}"', 1),
            ),
            "config/project.toml": ((f'version = "{old}"', f'version = "{new}"', 1),),
            "frontend/package.json": ((f'  "version": "{old}"', f'  "version": "{new}"', 1),),
            "frontend/package-lock.json": (
                (f'\n  "version": "{old}"', f'\n  "version": "{new}"', 1),
                (f'\n      "version": "{old}"', f'\n      "version": "{new}"', 1),
            ),
        }
        pending = {}
        for rel in PYTHON_VERSION_FILES + APP_VERSION_FILES:
            path = BASE / rel
            content = path.read_text(encoding="utf-8")
            for previous, replacement, count in updates[rel]:
                if previous not in content:
                    print(f"  [X] {rel} 未找到旧版本字段")
                    return 1
                content = content.replace(previous, replacement, count)
            pending[path] = content
        for path, content in pending.items():
            path.write_text(content, encoding="utf-8")
            print(f"  updated  {path.relative_to(BASE)}")

    # ---------- 一致性校验 ----------
    print()
    print("=" * 70)
    print("一致性校验")
    print("=" * 70)

    sys.path.insert(0, str(BASE / "src"))
    import tomllib

    from little_crew.version import PEP440_VERSION, VERSION, VERSION_STAGE, version_summary

    ok = True

    def chk(name: str, cond: bool, detail: str = "") -> None:
        nonlocal ok
        print(f"  [{'v' if cond else 'X'}] {name}" + (f"   {detail}" if detail else ""))
        if not cond:
            ok = False

    chk("version.py VERSION", VERSION == new, VERSION)
    if stage := re.fullmatch(r"\d+\.\d+\.\d+-(alpha|beta|rc)\.?\d+", new):
        chk("version.py VERSION_STAGE", VERSION_STAGE == stage[1], VERSION_STAGE)
    chk("version.py PEP440_VERSION", PEP440_VERSION == new_p, PEP440_VERSION)

    pp = tomllib.loads((BASE / "pyproject.toml").read_text(encoding="utf-8"))
    chk("pyproject.toml（须 PEP440 写法）", pp["project"]["version"] == new_p,
        pp["project"]["version"])

    cp = tomllib.loads((BASE / "config" / "project.toml").read_text(encoding="utf-8"))
    chk("config/project.toml", cp["project"]["version"] == new, cp["project"]["version"])

    package = json.loads((BASE / "frontend/package.json").read_text(encoding="utf-8"))
    lock = json.loads((BASE / "frontend/package-lock.json").read_text(encoding="utf-8"))
    chk("frontend/package.json", package["version"] == new, package["version"])
    chk("frontend/package-lock.json", lock["version"] == lock["packages"][""]["version"] == new, lock["version"])
    for rel in ("README.md", "docs/README.md"):
        chk(f"{rel} 含当前版本", new in (BASE / rel).read_text(encoding="utf-8"))

    cl = (BASE / "CHANGELOG.md").read_text(encoding="utf-8")
    chk(f"CHANGELOG 含 [{new}]", f"## [{new}]" in cl)
    # 同版本自检（幂等性验证）时 old == new，这条检查没有意义，跳过
    if old != new:
        chk(f"CHANGELOG 仍含 [{old}]（历史保留）", f"## [{old}]" in cl)

    chk("包路径指向 little_crew",
        pp["tool"]["hatch"]["build"]["targets"]["wheel"]["packages"] == ["src/little_crew"])

    print()
    print(f"  协议版本: {version_summary()['protocols']}")
    print()
    print("  结果:", "PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
