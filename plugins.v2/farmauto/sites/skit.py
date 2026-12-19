"""拾刻（StageAbove）JSON API 农场适配器。"""
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from .base import FarmSiteConfig


CAPABILITY_API_JSON = "api_json"
CAPABILITY_PLOT_BASED = "plot_based"
CAPABILITY_BUY_SEED = "buy_seed"
MAX_BUY_QUANTITY = 99


def _parse_iso_timestamp(value: Any) -> Optional[float]:
    """解析 RFC3339 时间戳（兼容纳秒小数与 Z 后缀）。"""
    if not value:
        return None
    text = str(value).strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    # Python 3.10 及以下 fromisoformat 最多支持 6 位微秒
    text = re.sub(r"(\.\d{6})\d+", r"\1", text)
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def _safe_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _safe_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _round_money(value: float) -> float:
    rounded = round(float(value), 2)
    return int(rounded) if rounded.is_integer() else rounded


def mask_token(token: str) -> str:
    """脱敏显示 API Token，避免日志或配置回读泄露凭证。"""
    text = str(token or "").strip()
    if not text:
        return ""
    if len(text) <= 8:
        return "***"
    return f"{text[:4]}...{text[-4:]}"


class SkitApiError(ValueError):
    """StageAbove API 业务错误信封（code != 0）。"""

    def __init__(self, message: str, code: int = 0):
        super().__init__(message)
        self.code = code


class SkitConfig(FarmSiteConfig):
    site_id = "skit"
    site_name = "拾刻"
    domains = ["stageabove.top", "www.stageabove.top"]
    base_url = "https://www.stageabove.top"
    api_base_url = "https://www.stageabove.top/api"
    currency = "魔力"
    farm_path = "/activities/farm"
    warehouse_path = "/activities/farm"
    capabilities = {
        CAPABILITY_API_JSON,
        CAPABILITY_PLOT_BASED,
        CAPABILITY_BUY_SEED,
    }
    # 静态占位，运行态由 resolve_crops_from_api() 动态回写服务端最新配置
    crops: Dict[str, Dict[str, Any]] = {}

    def get_session_token_url(self) -> str:
        return f"{self.base_url}/session/token"

    def get_api_farm_url(self) -> str:
        return f"{self.api_base_url}/farm"

    def get_harvest_plot_url(self) -> str:
        return f"{self.api_base_url}/farm/harvest"

    def get_plant_plot_url(self) -> str:
        return f"{self.api_base_url}/farm/plant"

    def get_buy_seed_url(self) -> str:
        return f"{self.api_base_url}/farm/shop/buy"

    def get_sell_produce_url(self) -> str:
        return f"{self.api_base_url}/farm/shop/sell"

    def get_neighbors_url(self) -> str:
        return f"{self.api_base_url}/farm/neighbors"

    def get_visit_url(self, owner_id: int) -> str:
        return f"{self.api_base_url}/farm/visit/{int(owner_id)}"

    def get_steal_url(self) -> str:
        return f"{self.api_base_url}/farm/steal"

    def get_help_url(self) -> str:
        return f"{self.api_base_url}/farm/help"

    def get_pet_url(self) -> str:
        return f"{self.api_base_url}/farm/pet"

    def get_warehouse_url(self) -> str:
        return self.get_farm_url()

    @staticmethod
    def parse_api_response(payload: Any) -> Any:
        """校验 `{code, data, message}` 信封并返回 data。"""
        if not isinstance(payload, dict):
            raise SkitApiError("响应不是有效的 JSON 对象")
        if "code" not in payload:
            return payload
        code = _safe_int(payload.get("code"), -1)
        if code != 0:
            message = str(payload.get("message") or f"API 错误 ({code})")
            raise SkitApiError(message, code=code)
        return payload.get("data")

    @staticmethod
    def plot_state(plot: Dict[str, Any], server_ts: Optional[float] = None) -> str:
        """判断单个地块状态：locked | empty | ripe | growing。"""
        if not isinstance(plot, dict):
            return "unknown"
        if plot.get("status") == "locked":
            return "locked"
        crop_id = str(plot.get("crop_id") or "").strip()
        if not crop_id:
            return "empty"
        mature_ts = _parse_iso_timestamp(plot.get("mature_at"))
        if mature_ts is not None and server_ts is not None and mature_ts <= server_ts:
            return "ripe"
        if mature_ts is None and _safe_int(plot.get("remaining_seconds"), 1) <= 0:
            return "ripe"
        return "growing"

    @staticmethod
    def inventory_counts(farm_data: Dict[str, Any], kind: str) -> Dict[str, int]:
        counts: Dict[str, int] = {}
        for item in farm_data.get("inventory") or []:
            if not isinstance(item, dict) or item.get("kind") != kind:
                continue
            item_id = str(item.get("item_id") or "").strip()
            qty = _safe_int(item.get("quantity"), 0)
            if item_id and qty > 0:
                counts[item_id] = counts.get(item_id, 0) + qty
        return counts

    @staticmethod
    def resolve_crops_from_api(farm_data: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
        crops: Dict[str, Dict[str, Any]] = {}
        for raw in farm_data.get("crops") or []:
            if not isinstance(raw, dict):
                continue
            crop_id = str(raw.get("id") or "").strip()
            if not crop_id:
                continue
            seed_cost = _safe_float(raw.get("seed_cost"), 0.0)
            sell_price = _safe_float(raw.get("sell_price"), 0.0)
            crop_yield = max(1, _safe_int(raw.get("yield"), 1))
            grow_seconds = max(1, _safe_int(raw.get("grow_seconds"), 60))
            revenue = _round_money(sell_price * crop_yield)
            crops[crop_id] = {
                "id": crop_id,
                "name": str(raw.get("name") or crop_id),
                "icon": str(raw.get("icon") or ""),
                "color": str(raw.get("color") or ""),
                "level": _safe_int(raw.get("level"), 1),
                "cost": _round_money(seed_cost),
                "seed_cost": _round_money(seed_cost),
                "sell_price": _round_money(sell_price),
                "yield": crop_yield,
                "revenue": revenue,
                "net_profit": _round_money(revenue - seed_cost),
                "grow_seconds": grow_seconds,
                "exp": _safe_int(raw.get("exp"), 0),
                "type": "crop",
                "action": "plant",
            }
        return crops

    def parse_farm_snapshot(self, farm_data: Dict[str, Any]) -> Dict[str, Any]:
        """解析 GET /api/farm 的 data 为插件统一快照。"""
        data = farm_data if isinstance(farm_data, dict) else {}
        server_ts = _parse_iso_timestamp(data.get("server_time"))
        crops = self.resolve_crops_from_api(data)
        balance = _round_money(_safe_float(data.get("balance"), 0.0))
        me = data.get("me") if isinstance(data.get("me"), dict) else {}
        level = _safe_int(me.get("level"), 1)

        market_prices = {
            crop_id: crop["revenue"]
            for crop_id, crop in crops.items()
        }
        seed_counts = self.inventory_counts(data, "seed")
        produce_counts = self.inventory_counts(data, "produce")

        plots: List[Dict[str, Any]] = []
        crop_status: Dict[str, Dict[str, Any]] = {}
        for raw_plot in data.get("plots") or []:
            if not isinstance(raw_plot, dict):
                continue
            position = raw_plot.get("position")
            if not isinstance(position, int):
                continue
            state = self.plot_state(raw_plot, server_ts)
            crop_id = str(raw_plot.get("crop_id") or "").strip()
            remaining_seconds = max(0, _safe_int(raw_plot.get("remaining_seconds"), 0))
            mature_ts = _parse_iso_timestamp(raw_plot.get("mature_at"))
            if state == "growing" and mature_ts is not None and server_ts is not None:
                remaining_seconds = max(0, int(mature_ts - server_ts))
            plot_info = {
                "id": raw_plot.get("id"),
                "position": position,
                "state": state,
                "status": raw_plot.get("status"),
                "required_level": _safe_int(raw_plot.get("required_level"), 1),
                "crop_id": crop_id,
                "crop_name": str(raw_plot.get("crop_name") or crops.get(crop_id, {}).get("name") or crop_id),
                "yield": _safe_int(raw_plot.get("yield"), 0),
                "remaining_seconds": remaining_seconds,
                "remaining_minutes": (remaining_seconds + 59) // 60 if remaining_seconds > 0 else 0,
                "mature_ts": mature_ts,
            }
            plots.append(plot_info)
            if crop_id:
                existing = crop_status.get(crop_id)
                can_harvest = state == "ripe"
                rem_min = plot_info["remaining_minutes"] if state == "growing" else None
                if existing is None:
                    crop_status[crop_id] = {
                        "can_harvest": can_harvest,
                        "remaining_minutes": rem_min,
                        "state": state,
                    }
                else:
                    existing["can_harvest"] = bool(existing["can_harvest"] or can_harvest)
                    if can_harvest:
                        existing["state"] = "ripe"
                        existing["remaining_minutes"] = None
                    elif rem_min is not None:
                        prev = existing["remaining_minutes"]
                        existing["remaining_minutes"] = rem_min if prev is None else min(prev, rem_min)

        warehouse = [
            {
                "name": crops.get(crop_id, {}).get("name", crop_id),
                "quantity": qty,
                "expire": "永久",
                "expire_raw": "永久",
                "expire_minutes": None,
                "sell_key": crop_id,
                "crop_key": crop_id,
            }
            for crop_id, qty in produce_counts.items()
        ]

        return {
            "enabled": data.get("enabled", True) is not False,
            "balance": balance,
            "level": level,
            "me": me,
            "unlocked_plots": _safe_int(data.get("unlocked_plots"), 0),
            "server_ts": server_ts,
            "crops": crops,
            "market_prices": market_prices,
            "seed_counts": seed_counts,
            "produce_counts": produce_counts,
            "plots": plots,
            "crop_status": crop_status,
            "warehouse": warehouse,
        }

    def select_best_crop(
        self,
        farm_data: Dict[str, Any],
        max_grow_seconds: Optional[int] = None,
        preferred_crop_id: str = "",
        balance_override: Optional[float] = None,
    ) -> Optional[Dict[str, Any]]:
        """按等级、余额和调度周期选择最合适的种子。

        优先规则：
        1. 若指定了 preferred_crop_id 且已解锁、买得起、净赚 > 0，直接使用；
        2. 否则在 grow_seconds <= max_grow_seconds 的已解锁可购作物中，选单坑净赚最高者；
        3. 若调度周期过短没有任何作物适配，回退到单位时间净赚最高者。
        """
        crops = self.resolve_crops_from_api(farm_data)
        if not crops:
            return None
        me = farm_data.get("me") if isinstance(farm_data.get("me"), dict) else {}
        level = _safe_int(me.get("level"), 1)
        balance = (
            _safe_float(balance_override, 0.0)
            if balance_override is not None
            else _safe_float(farm_data.get("balance"), 0.0)
        )

        candidates = [
            crop for crop in crops.values()
            if crop["level"] <= level
            and crop["net_profit"] > 0
            and crop["seed_cost"] <= balance
        ]
        if not candidates:
            return None

        preferred = str(preferred_crop_id or "").strip()
        if preferred:
            for crop in candidates:
                if crop["id"] == preferred:
                    return crop

        if max_grow_seconds and max_grow_seconds > 0:
            fitting = [
                crop for crop in candidates
                if crop["grow_seconds"] <= max_grow_seconds
            ]
            if fitting:
                return max(
                    fitting,
                    key=lambda c: (c["net_profit"], c["exp"], -c["grow_seconds"]),
                )

        return max(
            candidates,
            key=lambda c: (c["net_profit"] / max(c["grow_seconds"], 1), c["net_profit"]),
        )

    def crop_emoji(self, name: str) -> str:
        for crop in self.crops.values():
            if crop.get("name") == name and crop.get("icon"):
                return str(crop["icon"])
        return super().crop_emoji(name)

    def to_land_states(self, farm_data: Any) -> List["LandState"]:
        if not isinstance(farm_data, dict):
            return []
        try:
            from ..core.models import LandState
        except ImportError:  # 支持按插件根目录加入 sys.path 的离线测试方式
            from core.models import LandState

        snapshot = self.parse_farm_snapshot(farm_data)
        crops = snapshot["crops"]
        states: List[LandState] = []
        for plot in snapshot["plots"]:
            crop_id = plot["crop_id"] or None
            crop = crops.get(crop_id or "", {})
            states.append(LandState(
                land_id=f"{self.site_id}:{plot['position']}",
                site_id=self.site_id,
                crop_key=crop_id,
                plot_index=plot["position"],
                state=plot["state"],
                can_harvest=plot["state"] == "ripe",
                seed_id=None,
                seed_name=plot["crop_name"] or crop.get("name") or None,
                harvest_time=plot["mature_ts"],
                remaining_minutes=plot["remaining_minutes"] if plot["state"] == "growing" else None,
                grow_time=crop.get("grow_seconds"),
                cost=crop.get("seed_cost"),
                sellable=False,
            ))
        return states

    # 兼容 FarmSiteConfig 抽象方法：新站不再解析 HTML
    def parse_market_prices(self, html: str) -> Dict[str, int]:
        return {}

    def get_sell_key(self, html: str, item_type: str, item_id: int) -> Optional[str]:
        return None
