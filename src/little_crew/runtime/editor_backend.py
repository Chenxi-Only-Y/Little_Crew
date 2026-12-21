"""Capability gates for common editor functions. Native APIs keep their own gates."""
from little_crew.runtime import jianying_plugin, openfilm_plugin


def enabled(selection=None):
    # Old clients didn't send a preference. A pinned project must never fall back.
    return ((selection in (None, "openfilm") and openfilm_plugin.enabled())
            or (selection in (None, "jianying") and jianying_plugin.enabled()))


def editor_enabled(selection=None):
    return ((selection in (None, "openfilm") and openfilm_plugin.editor_enabled())
            or (selection in (None, "jianying") and jianying_plugin.enabled()))


def require_enabled():
    if not jianying_plugin.enabled():
        openfilm_plugin.require_enabled()


def require_action(action, selection=None):
    if selection is None:
        if not jianying_plugin.enabled():
            openfilm_plugin.require_action(action)
    elif openfilm_plugin.is_editing_action(action) and not enabled(selection):
        raise ValueError("本项目未启用所选剪辑工具，请先在编排设置中选择可用的剪辑工具。")
