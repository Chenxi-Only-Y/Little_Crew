"""系列出图预算。用分记账，在已有台账锁内完成扣款与档位分配。"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
import ipaddress
import json
from pathlib import Path
import re
from typing import Any, Mapping, Sequence
from urllib.parse import urlsplit
from uuid import uuid4

from little_crew.runtime import series_bible

IMAGE_FEN = 5
PRICED_MODELS = {"gpt-image-2.6-sunburst"}
CHANNELS = {"text", "image", "video", "audio", "other"}
IMAGE_CATEGORIES = {"main", "retake", "sceneViews", "concept", "image"}


def _channel(category: str) -> str:
    return "image" if category in IMAGE_CATEGORIES else category


class BudgetExceeded(ValueError):
    """当前集或全剧余额不足，调用方应在提交请求前停下。"""


def _fen(value: str | None) -> int | None:
    if value is None:
        return None
    try:
        amount = Decimal(value)
        cents = amount * 100
        if cents.is_finite() and cents >= 0 and cents == cents.to_integral_value():
            return int(cents)
    except (InvalidOperation, TypeError, ValueError):
        pass
    raise ValueError("预算必须是非负金额，最多两位小数（单位为元）")


def _policy(data: Mapping[str, Any]) -> dict:
    budget = data.get("budget", {})
    if not isinstance(budget, dict):
        raise ValueError("series.json 的 budget 必须是对象")
    for key in ("limitFen", "episodeLimitFen", "tier3Max"):
        value = budget.get(key)
        if value is not None and (type(value) is not int or value < 0):
            raise ValueError(f"系列预算字段 {key} 必须为非负整数")
    if budget.get("scope", "images") not in ("images", "all"):
        raise ValueError("系列预算 scope 只能为 images 或 all")
    if type(budget.get("enabled", True)) is not bool:
        raise ValueError("系列预算 enabled 必须为布尔值")
    return budget


def _tier3_keys(data: Mapping[str, Any], budget: Mapping[str, Any]) -> set[str]:
    return set(budget.get("tier3SceneKeys", ())) | {
        key for key, scene in (data.get("scenes") or {}).items()
        if isinstance(scene, Mapping) and int(scene.get("tier") or 1) >= 3
    }


def _balances(budget: Mapping[str, Any], episode_id: str) -> tuple[int, int]:
    episodes = budget.get("chargedFenByEpisode", {})
    spent = sum(sum(row.values()) for row in episodes.values())
    in_episode = sum(episodes.get(episode_id, {}).values())
    for hold in budget.get("holds", {}).values():
        spent += hold["fen"]
        if hold["episodeId"] == episode_id:
            in_episode += hold["fen"]
    return spent, in_episode


def _channel_spent(budget: Mapping[str, Any], channel: str, *, include_holds: bool = True) -> int:
    spent = sum(value for row in budget.get("chargedFenByEpisode", {}).values()
                for category, value in row.items() if _channel(category) == channel)
    if include_holds and channel == "image":
        spent += sum(hold["fen"] for hold in budget.get("holds", {}).values())
    return spent


def _episode_limit(budget: Mapping[str, Any], episode_id: str) -> int | None:
    return budget.get("episodeLimitsFen", {}).get(episode_id, budget.get("episodeLimitFen"))


def _denial(budget: Mapping[str, Any], episode_id: str, amount: int, channel: str) -> str:
    if amount == 0:
        return ""
    total_limit, episode_limit = budget.get("limitFen"), _episode_limit(budget, episode_id)
    spent, in_episode = _balances(budget, episode_id)
    if total_limit is not None and spent + amount > total_limit:
        return "全剧预算余额不足"
    if episode_limit is not None and in_episode + amount > episode_limit:
        return "本集预算余额不足"
    channel_limit = budget.get("channelLimitFen", {}).get(channel)
    if channel_limit is not None and _channel_spent(budget, channel) + amount > channel_limit:
        return f"全剧 {channel} 预算余额不足"
    return ""


def snapshot(data: Mapping[str, Any]) -> dict:
    """公开对账。费用按发起请求的固定单价估算，待结算余额单列。"""
    if "budget" not in data:
        return {}
    budget = _policy(data)
    episodes = budget.get("chargedFenByEpisode", {})
    pending = budget.get("holds", {})

    def cny(fen):
        return None if fen is None else fen / 100

    def episode_row(episode_id):
        amounts = episodes.get(episode_id, {})
        held = sum(row["fen"] for row in pending.values() if row["episodeId"] == episode_id)
        return {"spentCny": cny(sum(amounts.values())), "reservedCny": cny(held),
                "limitCny": cny(_episode_limit(budget, episode_id)),
                "byCategoryCny": {key: cny(value) for key, value in amounts.items()}}

    keys = _tier3_keys(data, budget)
    spent = sum(sum(row.values()) for row in episodes.values())
    reserved = sum(row["fen"] for row in pending.values())
    limit = budget.get("limitFen")
    channel_spent = {channel: cny(_channel_spent(budget, channel, include_holds=False))
                     for channel in sorted(CHANNELS)}
    return {"enabled": budget.get("enabled", True), "scope": budget.get("scope", "images"),
            "limitCny": cny(limit), "episodeLimitCny": cny(budget.get("episodeLimitFen")),
            "episodeLimitsCny": {key: cny(value) for key, value in budget.get("episodeLimitsFen", {}).items()},
            "channelLimitsCny": {key: cny(value) for key, value in budget.get("channelLimitFen", {}).items()},
            "requestMaxCny": {key: cny(value) for key, value in budget.get("requestMaxFen", {}).items()},
            "byChannelCny": channel_spent,
            "spentCny": cny(spent), "reservedCny": cny(reserved),
            "remainingCny": cny(limit - spent - reserved) if limit is not None else None,
            "tier3SeriesMax": budget.get("tier3Max"), "tier3Used": len(keys),
            "tier3SceneKeys": sorted(keys),
            "episodes": {ep: episode_row(ep) for ep in sorted(
                set(episodes) | {row["episodeId"] for row in pending.values()})}}


def configure(base: str | Path, *, limit_cny: str | None = None,
              episode_limit_cny: str | None = None, tier3_max: int | None = None,
              config: Mapping[str, Any] | None = None) -> dict:
    """配置整个系列和默认的单集资金池。未指定的字段沿用台账。"""
    if config is not None and not isinstance(config, Mapping):
        raise ValueError("预算配置需要 JSON 对象")
    config = config or {}
    unknown = set(config) - {"enabled", "scope", "limitCny", "episodeLimitCny", "episodeLimitsCny", "tier3SeriesMax",
                             "channelLimitsCny", "requestMaxCny"}
    if unknown:
        raise ValueError(f"未知预算字段：{', '.join(sorted(unknown))}")
    limit_cny = config.get("limitCny") if limit_cny is None else limit_cny
    episode_limit_cny = config.get("episodeLimitCny") if episode_limit_cny is None else episode_limit_cny
    tier3_max = config.get("tier3SeriesMax") if tier3_max is None else tier3_max
    updates = {key: value for public, key, value in (
        ("limitCny", "limitFen", _fen(limit_cny)),
        ("episodeLimitCny", "episodeLimitFen", _fen(episode_limit_cny)),
        ("tier3SeriesMax", "tier3Max", tier3_max),
        ("scope", "scope", config.get("scope")),
        ("enabled", "enabled", config.get("enabled")),
    ) if value is not None or public in config}
    for public, storage in (("channelLimitsCny", "channelLimitFen"),
                            ("requestMaxCny", "requestMaxFen"),
                            ("episodeLimitsCny", "episodeLimitsFen")):
        if public in config:
            amounts = config[public]
            if not isinstance(amounts, Mapping):
                raise ValueError(f"{public} 必须为 JSON 对象")
            if any(not isinstance(key, str) or not key or value is None for key, value in amounts.items()):
                raise ValueError(f"{public} 的键须为非空字符串，金额须为非负数")
            if public != "episodeLimitsCny" and any(key.split(":", 1)[0] not in CHANNELS for key in amounts):
                raise ValueError(f"{public} 的键须为服务类别或 类别:模型，金额须为非负数")
            if public == "channelLimitsCny" and (set(amounts) - CHANNELS):
                raise ValueError("分类上限以服务类别为键")
            updates[storage] = {key: _fen(value) for key, value in amounts.items()}
    if not updates:
        return snapshot(series_bible.load(base, strict=True))

    def mutate(data):
        budget = _policy(data)
        data["budget"] = budget
        for key, value in updates.items():
            if isinstance(value, dict):
                budget.setdefault(key, {}).update(value)
            else:
                budget[key] = value
        report = snapshot(data)
        if report["remainingCny"] is not None and report["remainingCny"] < 0:
            raise ValueError("全剧预算不能低于已发生和预留的金额")
        for episode_id in report["episodes"]:
            limit = _episode_limit(budget, episode_id)
            if limit is not None and _balances(budget, episode_id)[1] > limit:
                raise ValueError(f"剧集 {episode_id} 的预算不能低于已用和预留金额")
        for channel, limit in budget.get("channelLimitFen", {}).items():
            if _channel_spent(budget, channel) > limit:
                raise ValueError(f"分类 {channel} 的上限不能低于已用和预留金额")
        if tier3_max is not None and report["tier3Used"] > tier3_max:
            raise ValueError(f"Tier3 上限不能低于已占用的 {report['tier3Used']} 场")

    result = series_bible.locked_merge(base, mutate, strict=True)
    return result["summary"]["budget"]


@dataclass
class SceneAllocation:
    budget: SeriesBudget
    tier: int
    reason: str = ""
    token: str = ""
    reserved: int = 0
    used: int = 0

    def authorize(self, *, retry: bool = False) -> None:
        if not retry and self.used < self.reserved:
            self.used += 1
        else:
            self.budget.charge("sceneViews")

    def __enter__(self) -> SceneAllocation:
        return self

    def __exit__(self, *_exc) -> None:
        if self.token:
            self.budget.settle(self.token, self.used)


@dataclass(frozen=True)
class SeriesBudget:
    base: Path
    episode_id: str

    @classmethod
    def open(cls, base: str | Path, episode_id: str) -> SeriesBudget | None:
        if base:
            data = series_bible.load(base, strict=True)
            if "budget" in data and _policy(data).get("enabled", True):
                return cls(Path(base), episode_id)
        return None

    def _change(self, operation) -> None:
        def mutate(data):
            if "budget" not in data:
                raise ValueError("系列运行期间预算配置缺失")
            operation(data, _policy(data))

        series_bible.locked_merge(self.base, mutate, strict=True)

    def _record(self, budget: dict, category: str, amount: int) -> None:
        amounts = budget.setdefault("chargedFenByEpisode", {}).setdefault(self.episode_id, {})
        amounts[category] = amounts.get(category, 0) + amount

    def charge(self, category: str, amount: int = IMAGE_FEN) -> None:
        """每次新请求在提交前扣除一张的估算费用。"""
        def debit(_data, budget):
            reason = _denial(budget, self.episode_id, amount, _channel(category))
            if reason:
                raise BudgetExceeded(reason)
            self._record(budget, category, amount)

        self._change(debit)

    def authorize_render(self, category: str, model: str) -> None:
        if model not in PRICED_MODELS:
            self._charge_quoted(category, model)
            return
        self.charge(category)

    def _charge_quoted(self, category: str, model: str, units: int = 1) -> None:
        channel = _channel(category)

        def debit(_data, budget):
            if budget.get("scope", "images") == "images" and channel != "image":
                return
            tariffs = budget.get("requestMaxFen", {})
            rate = tariffs.get(f"{channel}:{model}", tariffs.get(channel))
            if rate is None:
                raise BudgetExceeded(f"未配置 {channel} 请求 {model or '未知模型'} 的费用上界")
            amount = rate * units
            reason = _denial(budget, self.episode_id, amount, channel)
            if reason:
                raise BudgetExceeded(reason)
            self._record(budget, category, amount)

        self._change(debit)

    def authorize_request(self, request) -> None:
        from little_crew.config import env_value, local_gen_endpoint

        url = urlsplit(request.full_url)
        host = url.hostname or ""
        if host in {"localhost", "host.docker.internal"} or not host:
            return
        try:
            if ipaddress.ip_address(host).is_private:
                return
        except ValueError:
            pass
        external_local_services = (local_gen_endpoint(), env_value("BREEZE_TTS_ENDPOINT", ""),
                                   env_value("COMFYUI_ENDPOINT", ""))
        if url.netloc in (urlsplit(endpoint).netloc for endpoint in external_local_services if endpoint):
            return
        body = request.data or b""
        path = url.path.lower()
        try:
            obj = json.loads(body)
            if not isinstance(obj, dict):
                obj = {}
        except (ValueError, TypeError):
            obj = {}
        model = str(obj.get("model") or "")
        units = obj.get("n", 1)
        if not model and "multipart/form-data" in request.get_header("Content-type", ""):
            match = re.search(rb'name="model"\r\n\r\n([^\r\n]+)', body)
            model = match[1].decode("utf-8", "replace") if match else ""
            count = re.search(rb'name="n"\r\n\r\n([0-9]+)', body)
            units = int(count[1]) if count else 1
        units = units if type(units) is int and units > 0 else 1
        if "/images/" in path or "image-synthesis" in path:
            if host == "api.sudorelay.com" and model in PRICED_MODELS:
                self.charge("image", units * IMAGE_FEN)
            else:
                self._charge_quoted("image", model, units)
        elif "/chat/" in path or path.endswith("/responses"):
            self._charge_quoted("text", model)
        elif "/video" in path or "video-synthesis" in path or model.startswith(("wan", "minimax-h3")):
            self._charge_quoted("video", model)
        elif "/audio" in path or "/tts" in path or "speech-synthesis" in path:
            self._charge_quoted("audio", model)
        else:
            self._charge_quoted("other", model or f"{host}{path}")

    def allocate_scene(self, key: str, candidates: Sequence[tuple[int, int]]) -> SceneAllocation:
        """从高到低选择档位，锁内同时保留场景额度与全部首轮图片费用。"""
        choice = SceneAllocation(self, 0)

        def choose(data, budget):
            cap = budget.get("tier3Max")
            existing = _tier3_keys(data, budget)
            reasons = []
            for tier, images in candidates:
                if tier >= 3 and cap is not None and key not in existing and len(existing) >= cap:
                    reasons.append("全剧 Tier3 场景额度已满")
                    continue
                denial = _denial(budget, self.episode_id, images * IMAGE_FEN, "image")
                if denial:
                    if denial not in reasons:
                        reasons.append(denial)
                    continue
                choice.tier = tier
                if images:
                    choice.token = uuid4().hex
                    choice.reserved = images
                    budget.setdefault("holds", {})[choice.token] = {
                        "episodeId": self.episode_id, "fen": images * IMAGE_FEN,
                    }
                if tier >= 3:
                    budget["tier3SceneKeys"] = sorted(existing | {key})
                break
            choice.reason = "；".join(reasons)

        self._change(choose)
        return choice

    def settle(self, token: str, used: int) -> None:
        def finish(_data, budget):
            hold = budget["holds"][token]
            amount = used * IMAGE_FEN
            if hold["episodeId"] != self.episode_id or not 0 <= amount <= hold["fen"]:
                raise ValueError("系列场景预留与结算不一致")
            if amount:
                self._record(budget, "sceneViews", amount)
            del budget["holds"][token]

        self._change(finish)

    def status(self) -> dict:
        return snapshot(series_bible.load(self.base, strict=True))
