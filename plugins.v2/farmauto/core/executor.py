import time
from typing import Any, Dict, List, Optional

from .captcha import OcrRecognizer
from .http_client import AuthError, FarmHttpClient
from .models import ActionResult, SiteRunReport
from .strategy import DEFAULT_POLICY, plan_run, plan_siqi_run, plan_warehouse_sales
from .trend import PriceTrendStore


WAREHOUSE_MAX_PAGES = 20


class FarmExecutor:
    ACTION_NAMES = {
        "harvest_all": "一键收获",
        "harvest": "收获",
        "buy_seed": "买种",
        "plant": "种植",
        "sell": "出售",
        "steal": "偷菜",
        "like": "点赞",
        "buy_slot": "扩地",
    }

    def __init__(
        self,
        http_client: FarmHttpClient,
        logger,
        trend_store: Optional[PriceTrendStore] = None,
        ocr_recognizer: Optional[OcrRecognizer] = None,
    ):
        self.http_client = http_client
        self.logger = logger
        self.trend_store = trend_store
        self.ocr_recognizer = ocr_recognizer or OcrRecognizer()

    def _log(self, level: str, message: str) -> None:
        try:
            getattr(self.logger, level)(f"[FarmAuto] {message}")
        except (AttributeError, TypeError):
            pass

    def _log_action(self, site_name: str, result: ActionResult) -> None:
        action = self.ACTION_NAMES.get(result.action, result.action)
        outcome = "成功" if result.success else "失败"
        self._log(
            "info",
            f"{site_name} {action} {result.target} {outcome}: {result.message}",
        )

    @staticmethod
    def _error_context(error: BaseException, url: str = "") -> str:
        response = getattr(error, "response", None)
        error_url = url or getattr(response, "url", "")
        status = getattr(response, "status_code", None)
        context = []
        if error_url:
            context.append(f"url={error_url}")
        if status is not None:
            context.append(f"status={status}")
        return f"{error} ({', '.join(context)})" if context else str(error)

    @staticmethod
    def _cookie_dict(cookie: str) -> Dict[str, str]:
        cookies: Dict[str, str] = {}
        for part in (cookie or "").split(";"):
            if "=" in part:
                key, value = part.strip().split("=", 1)
                cookies[key.strip()] = value.strip()
        return cookies

    def run_site(
        self,
        cookie: str,
        site_config,
        policy: dict,
        siqi_options: dict = None,
        skit_options: dict = None,
    ) -> SiteRunReport:
        policy = {**DEFAULT_POLICY, **(policy or {})}
        report = SiteRunReport(site_config.site_id, site_config.site_name)
        site_name = site_config.site_name
        dry_run = bool(policy.get("dry_run", False))
        self._log("info", f"{site_name} 开始执行（dry_run={dry_run}）")
        cookies = self._cookie_dict(cookie)
        if site_config.site_id == "skit" or site_config.supports("api_json"):
            return self._run_skit_api(
                report, cookies, site_config, policy, skit_options or {}
            )
        if not cookies:
            report.status = "failed"
            report.message = "未提供有效 Cookie"
            self._log("error", f"{site_name} 认证 异常：{report.message}")
            return report

        current_action = "拉取农场页"
        current_url = site_config.get_farm_url()
        try:
            self._log("debug", f"{site_name} 拉取农场页 {current_url}")
            farm_response = self.http_client.get(current_url, cookies)
            farm_response.raise_for_status()
            farm_html = farm_response.text
            if not site_config.check_auth(farm_html):
                raise AuthError("Cookie 已失效")

            report.bonus = site_config.parse_bonus(farm_html)
            report.market_prices = site_config.parse_market_prices(farm_html)
            if self.trend_store is not None:
                self.trend_store.record(site_config.site_id, report.market_prices)
            report.crop_status = site_config.parse_crop_status(farm_html)
            resolved_crops = site_config.resolve_crops(farm_html)
            if resolved_crops is not None:
                # 回写 site_config.crops，使 detail API 能输出完整动态作物
                site_config.crops = resolved_crops
            crops = site_config.crops
            snapshot = {
                "market_prices": report.market_prices,
                "crop_status": report.crop_status,
            }
            # 思齐实盘从初始 fetch 直接进入独立状态机；避免通用仓库预读额外消耗一次 fetch 快照。
            if site_config.site_id == "siqi" and not policy["dry_run"]:
                return self._run_siqi_staged(
                    report, cookies, site_config, policy, crops, farm_html, siqi_options,
                )
            current_action = "拉取仓库"
            current_url = site_config.get_warehouse_url()
            warehouse = self._fetch_warehouse(cookies, site_config)
            report.warehouse = warehouse
            harvestable = sum(
                bool(status.get("can_harvest"))
                for status in report.crop_status.values()
                if isinstance(status, dict)
            )
            self._log(
                "info",
                f"{site_name} 解析到 {len(report.market_prices)} 种价格、"
                f"{harvestable} 可收获、{len(warehouse)} 仓库项",
            )

            current_action = "生成计划"
            current_url = ""
            plan = plan_run(
                snapshot, warehouse, site_config, policy,
                crops_override=resolved_crops,
            )

            self._log("debug", f"{site_name} 执行计划 {len(plan)} 步")
            if policy["dry_run"]:
                for action in plan:
                    crop = crops.get(action["crop_key"], {})
                    target = crop.get("name", action["crop_key"])
                    for _ in range(int(action.get("quantity", 1))):
                        result = ActionResult(
                            action["op"], target, True, message="dry-run：仅记录计划"
                        )
                        result.balance_after = getattr(report, "bonus", None)
                        report.actions.append(result)
                        self._log_action(site_name, result)
                report.status = "skipped"
                report.message = f"dry-run：记录 {len(report.actions)} 个计划操作"
                self._log(
                    "info",
                    f"{site_name} 完成：{report.trades_count} 笔交易，利润 "
                    f"{report.total_profit} {site_config.currency}",
                )
                return report

            sold_count = 0
            field_html = farm_html
            blocked_crops = set()
            batch_sell_indexes = [
                index for index, action in enumerate(plan)
                if action.get("op") == "sell" and action.get("source") == "warehouse"
            ] if site_config.supports_batch_sell() else []
            batch_sell_index_set = set(batch_sell_indexes)
            first_batch_sell_index = batch_sell_indexes[0] if batch_sell_indexes else None

            for index, action in enumerate(plan):
                if index in batch_sell_index_set:
                    if index != first_batch_sell_index:
                        continue
                    allowed = max(0, int(policy["max_sell_per_run"]) - sold_count)
                    batch_actions = [plan[action_index] for action_index in batch_sell_indexes]
                    results = self._execute_batch_sell(
                        batch_actions,
                        cookies,
                        site_config,
                        report.market_prices,
                        allowed,
                        crops,
                    )
                    report.actions.extend(results)
                    for result in results:
                        self._log_action(site_name, result)
                        if result.success:
                            report.trades_count += 1
                            report.total_profit += result.profit
                            sold_count += 1
                    time.sleep(max(0.0, float(policy["request_interval"])))
                    continue

                crop_key = action["crop_key"]
                if crop_key in blocked_crops and action["op"] in ("plant", "sell") and action.get("source") == "field":
                    continue
                quantity = int(action.get("quantity", 1))
                if action["op"] == "sell":
                    allowed = max(0, int(policy["max_sell_per_run"]) - sold_count)
                    quantity = min(quantity, allowed)
                for _ in range(quantity):
                    result, field_html = self._execute_generic_action(
                        action,
                        cookies,
                        site_config,
                        field_html,
                        report.market_prices,
                        crops,
                        report.crop_status,
                    )
                    try:
                        latest_bonus = site_config.parse_bonus(field_html)
                        if latest_bonus is not None:
                            report.bonus = latest_bonus
                    except Exception:
                        latest_bonus = None
                    result.balance_after = latest_bonus if latest_bonus is not None else getattr(report, "bonus", None)
                    report.actions.append(result)
                    self._log_action(site_name, result)
                    if result.success:
                        report.trades_count += 1
                        report.total_profit += result.profit
                        if action["op"] == "sell":
                            sold_count += 1
                    elif action["op"] == "harvest" and action.get("source") == "field":
                        blocked_crops.add(crop_key)
                        break
                    elif action["op"] == "sell":
                        # 库存不足或出售失败时停止该作物后续出售，避免对空库存反复请求。
                        break
                    time.sleep(max(0.0, float(policy["request_interval"])))

            failures = sum(
                not action.success and not getattr(action, "skipped", False)
                for action in report.actions
            )
            report.status = "partial" if failures else "completed"
            report.message = (
                f"完成 {report.trades_count} 个操作"
                if report.actions
                else "无可执行操作"
            )
            self._log(
                "info",
                f"{site_name} 完成：{report.trades_count} 笔交易，利润 "
                f"{report.total_profit} {site_config.currency}",
            )
        except AuthError as error:
            report.status = "failed"
            report.message = f"认证失败：{error}"
            failed_action = getattr(error, "farm_action", current_action)
            failed_url = getattr(error, "farm_url", current_url)
            self._log(
                "error",
                f"{site_name} {failed_action} 异常："
                f"{self._error_context(error, failed_url)}",
            )
        except Exception as error:
            report.status = "failed"
            report.message = str(error)
            self._log(
                "error",
                f"{site_name} {current_action} 异常："
                f"{self._error_context(error, current_url)}",
            )
        return report

    def _run_siqi_staged(
        self, report, cookies, site_config, policy, crops, farm_html, siqi_options
    ) -> SiteRunReport:
        """思齐独立状态机：逐格收获 → 刷新 → 一次种植 → 刷新背包 → 出售。"""
        interval = max(0.0, float(policy["request_interval"]))

        def record(result: ActionResult, latest_html: str) -> None:
            try:
                balance = site_config.parse_bonus(latest_html)
                if balance is not None:
                    report.bonus = balance
            except Exception:
                balance = None
            result.balance_after = balance if balance is not None else report.bonus
            report.actions.append(result)
            self._log_action(site_config.site_name, result)
            if result.success and not getattr(result, "skipped", False):
                report.trades_count += 1
                report.total_profit += result.profit

        def refresh() -> str:
            response = self.http_client.get(site_config.get_farm_url(), cookies, retryable=False)
            response.raise_for_status()
            html = response.text
            if not site_config.check_auth(html):
                raise AuthError("Cookie 已失效")
            resolved = site_config.resolve_crops(html)
            if resolved is not None:
                site_config.crops = resolved
                crops.clear()
                crops.update(resolved)
            report.market_prices = site_config.parse_market_prices(html)
            report.crop_status = site_config.parse_crop_status(html)
            report.bonus = site_config.parse_bonus(html)
            return html

        # 阶段一：OCR 开启时优先使用站点原生一键收获；失败才逐格降级。
        harvest_plan = plan_siqi_run(
            {"market_prices": report.market_prices, "crop_status": report.crop_status},
            [], site_config, {**policy, "auto_plant": False, "auto_sell": False, "expiry_sale": False},
            crops_override=crops,
        )
        harvest_plan = [action for action in harvest_plan if action.get("op") == "harvest"]
        batch_result = None
        if harvest_plan and (siqi_options or {}).get("captcha_ocr", True):
            batch_result = self._try_siqi_harvest_all(
                cookies, site_config, harvest_plan, crops, report.crop_status,
            )
        if batch_result is None:
            for action in harvest_plan:
                result, farm_html = self._execute_siqi_action(
                    action, cookies, site_config, farm_html,
                    report.market_prices, crops, report.crop_status, siqi_options,
                )
                record(result, farm_html)
                time.sleep(interval)

        # 阶段二：收获全部结束后刷新真实地块；存在已解锁空地时只种一次。
        farm_html = refresh()
        if batch_result is not None:
            record(batch_result, farm_html)
            time.sleep(interval)
        empty_plot_count = sum(
            isinstance(status, dict)
            and status.get("state") == "empty"
            and status.get("plot_index") is not None
            for status in report.crop_status.values()
        )
        if policy["auto_plant"] and empty_plot_count:
            action = {
                "op": "plant", "crop_key": "all", "source": "field",
                "quantity": empty_plot_count,
            }
            result, farm_html = self._execute_siqi_action(
                action, cookies, site_config, farm_html,
                report.market_prices, crops, report.crop_status, siqi_options,
            )
            record(result, farm_html)
            time.sleep(interval)
            farm_html = refresh()

        # 阶段三：逐作物查询真实背包再出售，不信任快照 quantity，避免“数量不足”误报。
        warehouse = self._fetch_warehouse(cookies, site_config)
        report.warehouse = warehouse
        sell_plan = plan_warehouse_sales(
            warehouse, report.market_prices, crops, site_config, policy,
        )
        # 汇总计划涉及的 crop_key → sell_key，逐个查库存后出售。
        sell_targets: Dict[str, str] = {}
        for action in sell_plan:
            crop_key = action.get("crop_key") or ""
            if crop_key and crop_key not in sell_targets:
                sell_targets[crop_key] = str(action.get("sell_key") or "")
        remaining_sales = int(policy.get("max_sell_per_run", 50))
        for crop_key, sell_key in sell_targets.items():
            while remaining_sales > 0:
                # 每次出售前查询真实背包，库存为 0 则该作物软停止。
                farm_html = refresh()
                inventory = site_config.parse_warehouse_items(farm_html)
                item = next((it for it in inventory if it.get("crop_key") == crop_key), None)
                quantity = int(item.get("quantity", 0)) if item else 0
                if quantity <= 0:
                    break
                single_action = {
                    "op": "sell", "crop_key": crop_key, "source": "warehouse",
                    "quantity": 1, "sell_key": sell_key,
                }
                result, farm_html = self._execute_siqi_action(
                    single_action, cookies, site_config, farm_html,
                    report.market_prices, crops, report.crop_status, siqi_options,
                )
                record(result, farm_html)
                time.sleep(interval)
                if not result.success:
                    break
                remaining_sales -= 1
            if remaining_sales <= 0:
                break

        failures = sum(
            not action.success and not getattr(action, "skipped", False)
            for action in report.actions
        )
        report.status = "partial" if failures else "completed"
        report.message = f"完成 {report.trades_count} 个操作" if report.actions else "无可执行操作"
        return report

    def run_siqi_extras(
        self,
        cookie: str,
        site_config,
        options: Optional[Dict[str, bool]] = None,
        skip_daily: Optional[Dict[str, bool]] = None,
    ) -> List[ActionResult]:
        """执行思齐高风险动作；调用方负责每日状态的读取与保存。"""
        options = options or {}
        skip_daily = skip_daily or {}
        if site_config.site_id != "siqi" or not site_config.supports("captcha"):
            return []
        cookies = self._cookie_dict(cookie)
        if not cookies:
            return []

        results: List[ActionResult] = []
        actions = (
            ("auto_steal", "steal", lambda: self._do_siqi_steal(cookies, site_config)),
            ("auto_like", "like", lambda: self._do_siqi_like(cookies, site_config)),
            ("auto_buy_slot", "buy_slot", lambda: self._do_siqi_buy_slot(cookies, site_config)),
        )
        for option, action, operation in actions:
            if not options.get(option, False) or skip_daily.get(action, False):
                continue
            try:
                result = operation()
            except Exception as error:
                self._log(
                    "error",
                    f"{site_config.site_name} {self.ACTION_NAMES.get(action, action)} "
                    f"异常：{self._error_context(error)}",
                )
                result = ActionResult(
                    action, site_config.site_name, False, message=str(error)
                )
            results.append(result)
            self._log_action(site_config.site_name, result)
        return results

    def _try_siqi_harvest_all(
        self, cookies, site_config, harvest_plan, crops, crop_status
    ) -> Optional[ActionResult]:
        """每轮刷新验证码并尝试原生一键收获，三轮失败后返回 None 逐格降级。"""
        max_attempts = 3
        for attempt in range(1, max_attempts + 1):
            try:
                response = self.http_client.post(
                    site_config.get_action_submit_url(),
                    cookies,
                    data={"action": "get_harvest_all_captcha"},
                    retryable=False,
                )
                response.raise_for_status()
                captcha = site_config.parse_captcha_info(response.text)
                imagehash = captcha.get("imagehash")
                image_url = captcha.get("image_url") or (
                    site_config.get_captcha_image_url(imagehash) if imagehash else ""
                )
                if image_url and not str(image_url).startswith(("http://", "https://")):
                    image_url = f"{site_config.base_url.rstrip('/')}/{str(image_url).lstrip('/')}"
                if not imagehash or not image_url:
                    self._log(
                        "debug",
                        f"{site_config.site_name} OCR 一键收获第 {attempt}/{max_attempts} 轮"
                        "未取得完整验证码参数",
                    )
                    continue

                recognized = self.ocr_recognizer.recognize(
                    image_url, cookies, self.http_client
                )
                if not recognized:
                    self._log(
                        "debug",
                        f"{site_config.site_name} OCR 一键收获第 {attempt}/{max_attempts} 轮"
                        "识别失败，刷新验证码重试",
                    )
                    continue

                submitted = self.http_client.post(
                    site_config.get_harvest_all_submit_url(),
                    cookies,
                    data={
                        "action": "harvest_all",
                        "imagehash": imagehash,
                        "imagestring": recognized,
                    },
                    retryable=False,
                )
                submitted.raise_for_status()
                parsed = site_config.parse_harvest_all_result(submitted.text)
                if not parsed.get("success"):
                    self._log(
                        "debug",
                        f"{site_config.site_name} OCR 一键收获第 {attempt}/{max_attempts} 轮"
                        f"提交失败，刷新验证码重试：{parsed.get('message', '未知响应')}",
                    )
                    continue

                names: Dict[str, int] = {}
                for action in harvest_plan:
                    status = crop_status.get(action.get("crop_key", ""), {})
                    crop = crops.get(status.get("crop_key", ""), {})
                    name = str(crop.get("name") or "作物")
                    names[name] = names.get(name, 0) + 1
                target = "、".join(
                    f"{name}×{count}" for name, count in names.items()
                ) or "全部成熟作物"
                reward = int(parsed.get("reward") or 0)
                return ActionResult(
                    "harvest_all",
                    target,
                    True,
                    # 收获值用于种子/土地解锁，不计入魔力净收益。
                    profit=0,
                    value=reward,
                    message=str(parsed.get("message") or "一键收获成功"),
                    quantity=len(harvest_plan),
                    value_unit="收获值",
                )
            except Exception as error:
                self._log(
                    "debug",
                    f"{site_config.site_name} OCR 一键收获第 {attempt}/{max_attempts} 轮"
                    f"异常，刷新验证码重试：{self._error_context(error)}",
                )

        self._log(
            "debug",
            f"{site_config.site_name} OCR 一键收获连续 {max_attempts} 轮失败，降级逐格收获",
        )
        return None

    @staticmethod
    def _siqi_target_fields(target: Any) -> Dict[str, Any]:
        if not isinstance(target, dict):
            return {"target_id": target}
        result = dict(target)
        result["target_id"] = (
            target.get("target_id") or target.get("victim_id") or target.get("farm_id")
            or target.get("id") or target.get("username")
        )
        return result

    @staticmethod
    def _siqi_daily_exhausted(data: Dict[str, Any]) -> bool:
        message = str(data.get("message") or data.get("msg") or "")
        return any(token in message for token in ("已用完", "额度用完", "今日已", "达到上限"))

    def _do_siqi_steal(self, cookies, site_config) -> ActionResult:
        target_response = self.http_client.post(
            site_config.get_steal_target_url(), cookies,
            data={"action": "get_victim_farm"},
        )
        target_response.raise_for_status()
        raw_target = site_config._json_dict(target_response.text)
        if self._siqi_daily_exhausted(raw_target):
            return ActionResult(
                "steal", "随机农场", True, skipped=True,
                reason="daily_exhausted", message=str(raw_target.get("message") or raw_target.get("msg")),
            )
        targets = site_config.parse_steal_targets(target_response.text)
        if not targets:
            self._log("info", f"{site_config.site_name} 偷菜：跳过，无可偷菜目标")
            return ActionResult(
                "steal", "随机农场", True, skipped=True,
                reason="no_target", message="无可偷菜目标，跳过",
            )
        target = self._siqi_target_fields(targets[0])
        plots = target.get("plots") or target.get("victim_plots") or []
        plot = next(
            (
                item for item in plots
                if isinstance(item, dict) and str(item.get("is_ready", "1")) == "1"
            ),
            {},
        )
        data = {
            "victim_id": target.get("target_id"),
            "land_id": plot.get("land_id", target.get("land_id")),
            "plot_index": plot.get("plot_index", target.get("plot_index")),
        }
        data["action"] = "steal_vegetable"
        if any(value is None for value in [data.get("victim_id"), data.get("land_id"), data.get("plot_index")]):
            return ActionResult(
                "steal", str(data.get("victim_id") or "随机农场"), True,
                skipped=True, reason="no_ready_plot", message="目标没有成熟可偷坑位，跳过",
            )
        response = self.http_client.post(site_config.get_steal_plot_url(), cookies, data=data)
        response.raise_for_status()
        parsed = site_config.parse_steal_result(response.text)
        if parsed.get("success"):
            finished = self.http_client.post(
                site_config.get_action_submit_url(), cookies,
                data={"action": "finish_stealing"},
            )
            finished.raise_for_status()
        message = f"{str(parsed.get('message') or '')} 目标{data['victim_id']}".strip()
        return ActionResult(
            "steal",
            str(data["victim_id"]),
            bool(parsed.get("success")),
            message=message,
        )

    def _do_siqi_like(self, cookies, site_config) -> ActionResult:
        target_response = self.http_client.post(
            site_config.get_like_target_url(), cookies,
            data={"action": "random_like_targets"},
        )
        target_response.raise_for_status()
        raw_targets = site_config._json_dict(target_response.text)
        remaining = site_config._number(raw_targets.get("remaining_in_window"))
        if remaining is not None and remaining <= 0:
            return ActionResult(
                "like", "随机农场", True, skipped=True,
                reason="daily_exhausted", message="今日点赞额度已用完",
            )
        if self._siqi_daily_exhausted(raw_targets):
            return ActionResult(
                "like", "随机农场", True, skipped=True,
                reason="daily_exhausted", message=str(raw_targets.get("message") or raw_targets.get("msg")),
            )
        targets = site_config.parse_like_targets(target_response.text)
        if not targets:
            return ActionResult(
                "like", "随机农场", True, skipped=True,
                reason="no_target", message="无可点赞目标，跳过",
            )
        quota = site_config.parse_like_quota(target_response.text)
        remaining = quota["remaining"]
        max_count = quota["maximum"]
        limit = max(0, int(remaining)) if remaining is not None else len(targets)
        usernames: List[str] = []
        for raw_target in targets:
            target = self._siqi_target_fields(raw_target)
            username = target.get("username") or target.get("name") or target.get("target_id")
            if username and str(username) not in usernames:
                usernames.append(str(username))
            if len(usernames) >= limit:
                break
        if not usernames:
            self._log("info", f"{site_config.site_name} 点赞：跳过，无可点赞目标")
            return ActionResult(
                "like", "随机农场", True, skipped=True,
                reason="no_target", message="无可点赞目标，跳过",
            )
        response = self.http_client.post(
            site_config.get_like_submit_url(), cookies,
            data={"action": "like_farm_batch", "usernames": "\n".join(usernames)},
        )
        response.raise_for_status()
        parsed = site_config.parse_like_result(response.text)
        result_remaining = site_config._number(parsed.get("remaining_in_window"))
        if result_remaining is None and parsed.get("success") and remaining is not None:
            result_remaining = max(0, int(remaining) - len(usernames))
        quota = f"，剩余 {int(result_remaining)}/{int(max_count)}" if result_remaining is not None and max_count else ""
        message = f"{str(parsed.get('message') or '')} 目标{'、'.join(usernames)}{quota}".strip()
        return ActionResult(
            "like", "、".join(usernames), bool(parsed.get("success")),
            message=message, quantity=len(usernames),
            reason="daily_exhausted" if result_remaining == 0 else "",
        )

    def _do_siqi_buy_slot(self, cookies, site_config) -> ActionResult:
        # 提交前重新读取余额、土地解锁状态和下一坑位价格，绝不信任旧页面数据。
        farm_response = self.http_client.get(site_config.get_warehouse_url(), cookies)
        farm_response.raise_for_status()
        farm_data = site_config._json_dict(farm_response.text)
        farm_info = site_config.parse_farm_info(farm_response.text)
        targets = site_config.parse_buy_slot_targets(farm_response.text)
        if not targets:
            return ActionResult(
                "buy_slot", "农场坑位", True, skipped=True,
                reason="no_buyable_slot", message="没有可购买坑位，跳过",
            )
        land_id = targets[0]
        land = next(
            (item for item in farm_data.get("lands") or []
             if str(item.get("id", item.get("land_id"))) == str(land_id)),
            {},
        )
        total_harvest = site_config._number(
            (farm_data.get("user_stats") or {}).get("total_harvest")
        ) or 0
        unlock_harvest = site_config._number(land.get("unlock_harvest")) or 0
        if unlock_harvest > total_harvest:
            return ActionResult(
                "buy_slot", str(land_id), True, skipped=True,
                reason="land_locked", message=f"地块未解锁，还需总收获 {unlock_harvest}",
            )
        costs = farm_info.get("plot_slot", {}).get("next_slot_cost_by_land", {})
        cost = site_config._number(costs.get(str(land_id), costs.get(land_id)))
        bonus = site_config._number(farm_info.get("user_bonus")) or 0
        if cost is None or cost <= 0:
            self._log("info", f"{site_config.site_name} 扩地：跳过，下一坑位价格不可用")
            return ActionResult(
                "buy_slot", str(land_id), True, skipped=True,
                reason="no_buyable_slot", message="下一坑位价格不可用，跳过",
            )
        if bonus < cost:
            self._log("info", f"{site_config.site_name} 扩地：跳过，魔力不足，还差 {cost - bonus}")
            return ActionResult(
                "buy_slot", str(land_id), True, skipped=True,
                reason="insufficient_bonus", message=f"魔力不足，还差 {cost - bonus}",
            )
        response = self.http_client.post(
            site_config.get_buy_plot_slot_url(), cookies,
            data={"action": "buy_plot_slot", "land_id": land_id},
        )
        response.raise_for_status()
        parsed = site_config.parse_buy_slot_result(response.text)
        message = f"{str(parsed.get('message') or '')} 地块{land_id}".strip()
        return ActionResult(
            "buy_slot", str(land_id), bool(parsed.get("success")), message=message
        )

    def _fetch_warehouse(self, cookies: Dict[str, str], site_config) -> List[Dict[str, Any]]:
        response = self.http_client.get(site_config.get_warehouse_url(), cookies)
        response.raise_for_status()
        items, next_page = site_config.parse_warehouse_page(response.text)
        page_count = 1
        seen_pages = set()
        while (
            site_config.supports("warehouse_pagination")
            and next_page is not None
            and page_count < WAREHOUSE_MAX_PAGES
        ):
            if next_page in seen_pages:
                self._log("warning", f"{site_config.site_name} 仓库分页循环检测，中止")
                break
            seen_pages.add(next_page)
            response = self.http_client.get(
                site_config.get_warehouse_page_url(next_page), cookies
            )
            response.raise_for_status()
            page_items, next_page = site_config.parse_warehouse_page(response.text)
            items.extend(page_items)
            page_count += 1
        if next_page is not None and page_count >= WAREHOUSE_MAX_PAGES:
            self._log(
                "warning",
                f"{site_config.site_name} 仓库分页达上限 {WAREHOUSE_MAX_PAGES}，可能存在未处理物品",
            )
        return items

    def _execute_batch_sell(
        self, action_group, cookies, site_config, market_prices, max_items, crops
    ) -> List[ActionResult]:
        pending = action_group[:max_items]
        if not pending:
            return []

        sell_keys = [str(action.get("sell_key", "")) for action in pending]
        if not all(sell_keys):
            return [
                ActionResult(
                    "sell",
                    crops.get(action.get("crop_key", ""), {}).get(
                        "name", action.get("crop_key", "")
                    ),
                    False,
                    message="未找到出售标识",
                )
                for action in pending
            ]

        try:
            response = self.http_client.post(
                site_config.get_batch_sell_url(),
                cookies,
                data={"batch_keys[]": sell_keys},
            )
            response.raise_for_status()
            parsed = site_config.parse_batch_sell_result(response.text)
            sold_count = int(parsed.get("sold_count", -1))
            if sold_count < 0:
                sold_count = len(pending) if parsed.get("success") else 0
            sold_count = min(max(sold_count, 0), len(pending))
            message = parsed.get("message", "")
            results = []
            for index, action in enumerate(pending):
                crop_key = action.get("crop_key", "")
                crop = crops.get(crop_key, {})
                success = index < sold_count
                profit = 0
                if success:
                    # 利润口径：sell 仅计售价收入，成本由 plant profit=-cost 承担
                    price = int(market_prices.get(crop_key, 0))
                    qty = max(1, int(action.get("quantity", 1)))
                    if price > 0:
                        profit = price * qty
                results.append(ActionResult(
                    "sell",
                    crop.get("name", crop_key),
                    success,
                    profit=profit,
                    message=message,
                ))
            return results
        except Exception as error:
            self._log(
                "error",
                f"{site_config.site_name} 出售 异常："
                f"{self._error_context(error, site_config.get_batch_sell_url())}",
            )
            return [
                ActionResult(
                    "sell",
                    crops.get(action.get("crop_key", ""), {}).get(
                        "name", action.get("crop_key", "")
                    ),
                    False,
                    message=str(error),
                )
                for action in pending
            ]

    def _execute_siqi_action(
        self, action, cookies, site_config, farm_html, market_prices, crops,
        crop_status=None, siqi_options=None,
    ):
        """执行思齐核心动作；与普通农场 URL、参数和收益口径完全隔离。"""
        crop_key = action.get("crop_key", "")
        operation = action.get("op", "unknown")
        status = (crop_status or {}).get(crop_key, {})
        ref_crop_key = status.get("crop_key") if isinstance(status, dict) else None
        crop = crops.get(ref_crop_key or crop_key, {})
        target = crop.get("name", crop_key)
        submit_url = site_config.get_action_submit_url()
        try:
            if operation == "harvest":
                response = self.http_client.post(
                    submit_url,
                    cookies,
                    data={
                        "action": "harvest",
                        "land_id": status.get("land_id"),
                        "plot_index": status.get("plot_index"),
                    },
                    retryable=False,
                )
                response.raise_for_status()
                parsed = site_config.parse_harvest_result(response.text)
            elif operation == "plant":
                seed_id = (siqi_options or {}).get("default_seed_id") or 1
                crop = next((item for item in crops.values() if item.get("id") == seed_id), {})
                target = crop.get("name", f"种子{seed_id}")
                response = self.http_client.post(
                    submit_url, cookies,
                    data={"action": "plant_fill_empty", "seed_id": seed_id},
                    retryable=False,
                )
                response.raise_for_status()
                parsed = site_config.parse_plant_result(response.text, "plant")
            elif operation == "sell":
                response = self.http_client.post(
                    submit_url, cookies,
                    data={
                        "action": "sell_inventory",
                        "seed_id": crop.get("id", ""),
                        "quantity": int(action.get("quantity", 1)),
                    },
                    retryable=False,
                )
                response.raise_for_status()
                parsed = site_config.parse_sell_result(response.text)
            else:
                return ActionResult(operation, target, False, message="未知思齐操作"), farm_html

            success = bool(parsed.get("success"))
            skipped = bool(parsed.get("skipped", False))
            # 批量种植的接口响应可能只返回单次默认数量，通知数量以执行前确认的空地数为准。
            quantity = max(1, int(action.get("quantity", 1)))
            profit = 0
            message = str(parsed.get("message") or "")
            if success and not skipped and operation == "plant":
                profit = -int(crop.get("cost", 0) or 0) * quantity
                if profit:
                    message = f"{message} 成本{-profit}".strip()
            elif success and not skipped and operation == "sell":
                price = int(market_prices.get(ref_crop_key or crop_key, 0))
                profit = price * quantity
                message = f"{message} 价格{price}×{quantity}".strip()

            crop_name = str(crop.get("name") or target)
            try:
                crop_icon = site_config.crop_image(crop_name)
            except Exception:
                crop_icon = ""
            value = profit
            value_unit = "魔力值"
            if operation == "harvest":
                value = int(parsed.get("reward") or 0) if success and not skipped else 0
                value_unit = "收获值"
            result = ActionResult(
                operation, target, success,
                profit=profit,
                value=value,
                message=message,
                skipped=skipped,
                reason=str(parsed.get("reason") or ""),
                crop_name=crop_name,
                crop_icon=crop_icon,
                land_name=(
                    f"地块{status.get('land_id')}"
                    if isinstance(status, dict) and status.get("land_id") is not None else ""
                ),
                plot_index=status.get("plot_index") if isinstance(status, dict) else None,
                quantity=quantity,
                value_unit=value_unit,
            )
            return result, farm_html
        except Exception as error:
            self._log(
                "error",
                f"{site_config.site_name} {self.ACTION_NAMES.get(operation, operation)} "
                f"异常：{self._error_context(error)}",
            )
            return ActionResult(operation, target, False, message=str(error)), farm_html

    def _execute_generic_action(
        self, action, cookies, site_config, farm_html, market_prices, crops, crop_status=None
    ):
        crop_key = action.get("crop_key", "")
        crop = crops.get(crop_key, {})
        target = crop.get("name", crop_key)
        operation = action.get("op", "unknown")
        action_url = ""
        st_info = (crop_status or {}).get(crop_key, {}) if isinstance(crop_status, dict) else {}

        try:
            if operation == "harvest_all":
                # 执行前从 crop_status 收集可收获作物名，作为收获明细
                harvestable_names = [
                    crops.get(ck, {}).get("name", ck)
                    for ck, st in (crop_status or {}).items()
                    if st.get("can_harvest") and ck in crops
                ]
                # 背包对比拆分：执行前记录库存快照，执行后对比差值
                inv_before: Dict[str, int] = {}
                try:
                    for item in site_config.parse_warehouse_items(farm_html):
                        name = str(item.get("name") or "")
                        qty = int(item.get("quantity") or 0)
                        if name and qty > 0:
                            inv_before[name] = inv_before.get(name, 0) + qty
                except Exception:
                    inv_before = {}
                action_url = site_config.get_harvest_all_url()
                response = self.http_client.get(action_url, cookies, retryable=False)
                response.raise_for_status()
                parsed = site_config.parse_harvest_result(response.text)
                # 收获明细（从执行前可收获作物名生成，覆盖 target='收获了xxx')
                if harvestable_names:
                    parsed["harvest_detail"] = "、".join(harvestable_names)
                # 收获后重新拉农场页对比背包差值，生成收获明细
                if parsed.get("success"):
                    try:
                        after_resp = self.http_client.get(site_config.get_farm_url(), cookies, retryable=False)
                        after_resp.raise_for_status()
                        farm_html = after_resp.text
                        inv_after: Dict[str, int] = {}
                        for item in site_config.parse_warehouse_items(farm_html):
                            name = str(item.get("name") or "")
                            qty = int(item.get("quantity") or 0)
                            if name and qty > 0:
                                inv_after[name] = inv_after.get(name, 0) + qty
                        diff = {
                            name: inv_after.get(name, 0) - inv_before.get(name, 0)
                            for name in inv_after
                            if inv_after.get(name, 0) > inv_before.get(name, 0)
                        }
                        if diff:
                            parsed["harvest_detail"] = "、".join(f"{name}×{qty}" for name, qty in diff.items())
                            parsed["harvest_crops"] = diff
                    except Exception:
                        pass
            elif operation == "harvest":
                action_url = site_config.get_harvest_url(crop["type"], crop["id"])
                response = self.http_client.get(action_url, cookies, retryable=False)
                response.raise_for_status()
                parsed = site_config.parse_harvest_result(response.text)
            elif operation == "plant":
                crop_action = crop.get("action", "plant")
                action_url = (
                    site_config.get_breed_url(crop["type"], crop["id"])
                    if crop_action == "breed"
                    else site_config.get_plant_url(crop["type"], crop["id"])
                )
                response = self.http_client.get(action_url, cookies, retryable=False)
                response.raise_for_status()
                parsed = site_config.parse_plant_result(response.text, crop_action)
            elif operation == "sell":
                sell_key = action.get("sell_key")
                if action.get("source") == "field":
                    action_url = site_config.get_farm_url()
                    latest = self.http_client.get(action_url, cookies)
                    latest.raise_for_status()
                    farm_html = latest.text
                    sell_key = site_config.get_sell_key(farm_html, crop["type"], crop["id"])
                    sell_key = sell_key or f"{crop['type']}_{crop['id']}"
                if not sell_key:
                    return ActionResult("sell", target, False, message="未找到出售标识"), farm_html
                action_url = site_config.get_sell_url(sell_key)
                response = self.http_client.get(action_url, cookies, retryable=False)
                response.raise_for_status()
                parsed = site_config.parse_sell_result(response.text)
            else:
                return ActionResult(operation, target, False, message="未知操作"), farm_html

            if not parsed.get("success"):
                # 失败时记录站点返回的可见文本，完整 HTML 记到 debug，便于定位站点改版
                self._log(
                    "warning",
                    f"{site_config.site_name} {self.ACTION_NAMES.get(operation, operation)} {target} "
                    f"站点返回（{self._error_context(None, action_url)}）："
                    f"{site_config._action_result_text(response.text)[:800]}",
                )
                self._log("debug", f"{site_config.site_name} {operation} {action_url} 原始HTML：{response.text}")
            success = bool(parsed.get("success"))
            profit = 0
            message = str(parsed.get("message") or "")
            if success and operation == "sell":
                # 利润口径：sell 仅计售价收入，种植成本由 plant profit=-cost 承担
                # 避免同一作物 plant(-cost)+sell((price-cost)*qty) 重复扣 cost
                price = int(market_prices.get(crop_key, 0))
                quantity = max(1, int(action.get("quantity", 1)))
                if price > 0:
                    profit = price * quantity
                message = f"{message} 价格{price}×{quantity}".strip()
            elif success and operation == "harvest_all":
                detail = str(parsed.get("harvest_detail") or "")
                if detail:
                    target = f"收获了{detail}"
            elif success and operation == "plant":
                # skipped(无空地) 不扣魔力
                if parsed.get("skipped"):
                    profit = 0
                    operation = "plant"
                else:
                    cost = int(crop.get("cost", 0))
                    if crop.get("type") == "animal":
                        operation = "breed"
                    if cost > 0:
                        profit = -cost
                        message = f"{message} 成本{cost}".strip()
            # 填充 KoWming logMeta 所需字段(所有站点统一)
            crop_name = str(crop.get("name") or target or "")
            crop_icon = ""
            try:
                crop_icon = site_config.crop_image(crop_name) if hasattr(site_config, "crop_image") else ""
            except Exception:
                crop_icon = ""
            value_unit = (
                "魔力值" if operation in ("sell", "plant", "breed")
                else ("收获值" if operation in ("harvest", "harvest_all") else "")
            )
            action_quantity = int(action.get("quantity", 1) or 1)
            land_id = st_info.get("land_id") if isinstance(st_info, dict) else None
            plot_index = st_info.get("plot_index") if isinstance(st_info, dict) else None
            result = ActionResult(
                operation,
                target,
                success,
                double=bool(parsed.get("double", False)),
                profit=profit,
                message=message,
                skipped=bool(parsed.get("skipped", False)),
                crop_name=crop_name,
                crop_icon=crop_icon,
                land_name=f"地块{land_id}" if land_id is not None else "",
                plot_index=plot_index,
                quantity=action_quantity,
                value=profit,
                value_unit=value_unit,
            )
            return result, farm_html
        except AuthError as error:
            error.farm_action = self.ACTION_NAMES.get(operation, operation)
            error.farm_url = action_url
            raise
        except Exception as error:
            self._log(
                "error",
                f"{site_config.site_name} {self.ACTION_NAMES.get(operation, operation)} "
                f"异常：{self._error_context(error, action_url)}",
            )
            return ActionResult(operation, target, False, message=str(error)), farm_html

    def _skit_api_request(
        self,
        method: str,
        url: str,
        cookies: Dict[str, str],
        headers: Dict[str, str],
        site_config,
        payload: Optional[dict] = None,
        retryable: bool = False,
    ) -> tuple:
        """发送 StageAbove API 请求，返回 (status_code, data, error_message)。"""
        if method == "GET":
            response = self.http_client.get(
                url,
                cookies,
                retryable=retryable,
                headers=headers,
                check_403_as_auth=False,
            )
        else:
            response = self.http_client.post(
                url,
                cookies,
                json=payload,
                retryable=retryable,
                headers=headers,
                check_403_as_auth=False,
            )

        status = int(getattr(response, "status_code", 0) or 0)
        if status == 403:
            return status, None, "农场未开放"
        try:
            body = response.json()
        except Exception:
            text = (getattr(response, "text", "") or "").strip()[:300]
            if status >= 400:
                return status, None, text or f"HTTP {status}"
            return status, None, f"非 JSON 响应：{text}"

        if status == 401 or (isinstance(body, dict) and body.get("code") == 401):
            message = body.get("message") if isinstance(body, dict) else "HTTP 401"
            raise AuthError(str(message or "API Token 或会话已失效"), response=response)

        try:
            data = site_config.parse_api_response(body)
        except ValueError as error:
            return status, None, str(error)

        if status >= 400:
            message = body.get("message") if isinstance(body, dict) else f"HTTP {status}"
            return status, None, str(message)
        return status, data, ""

    def _resolve_skit_bearer(
        self,
        cookies: Dict[str, str],
        site_config,
        policy: dict,
        skit_options: dict,
    ) -> str:
        """优先使用长期 API Token，未配置时回退 Cookie 换取 /session/token。"""
        api_token = str(
            skit_options.get("api_token") or policy.get("api_token") or ""
        ).strip()
        if api_token:
            return api_token
        if not cookies:
            return ""
        status, data, error_msg = self._skit_api_request(
            "GET",
            site_config.get_session_token_url(),
            cookies,
            {"Accept": "application/json"},
            site_config,
            retryable=True,
        )
        if error_msg:
            raise AuthError(f"换取会话 Token 失败：{error_msg}")
        token = str((data or {}).get("token") or "").strip() if isinstance(data, dict) else ""
        if not token:
            raise AuthError(f"换取会话 Token 返回为空（status={status}）")
        return token

    def _run_skit_api(
        self,
        report: SiteRunReport,
        cookies: Dict[str, str],
        site_config,
        policy: dict,
        skit_options: dict,
    ) -> SiteRunReport:
        """拾刻 StageAbove JSON API 分阶段状态机：收获 → 出售 → 用库存种子 → 买种 → 种植。"""
        site_name = site_config.site_name
        dry_run = bool(policy.get("dry_run", False))
        interval = max(0.0, float(policy["request_interval"]))
        max_grow_seconds = skit_options.get("max_grow_seconds")
        if max_grow_seconds is None:
            max_grow_seconds = policy.get("max_grow_seconds")
        try:
            max_grow_seconds = int(max_grow_seconds) if max_grow_seconds else None
        except (TypeError, ValueError):
            max_grow_seconds = None
        preferred_crop_id = str(
            skit_options.get("preferred_crop_id") or policy.get("preferred_crop_id") or ""
        ).strip()

        current_action = "认证"
        current_url = site_config.get_api_farm_url()
        try:
            bearer = self._resolve_skit_bearer(cookies, site_config, policy, skit_options)
            if not bearer:
                report.status = "failed"
                report.message = "未配置拾刻 API Token 或有效 Cookie"
                self._log("error", f"{site_name} 认证 异常：{report.message}")
                return report

            headers = {
                "Accept": "application/json",
                "Authorization": f"Bearer {bearer}",
            }

            current_action = "拉取农场"
            current_url = site_config.get_api_farm_url()
            status, farm_data, err = self._skit_api_request(
                "GET", current_url, {}, headers, site_config, retryable=True
            )
            if status == 403 or (isinstance(farm_data, dict) and farm_data.get("enabled") is False):
                report.status = "skipped"
                report.message = "农场未开放"
                self._log("warning", f"{site_name} {report.message}，跳过")
                return report
            if err or not isinstance(farm_data, dict):
                report.status = "failed"
                report.message = err or "农场数据为空"
                self._log("error", f"{site_name} {current_action} 异常：{report.message} (url={current_url})")
                return report

            def sync_snapshot(data: dict) -> dict:
                snap = site_config.parse_farm_snapshot(data)
                if snap["crops"]:
                    site_config.crops = snap["crops"]
                report.bonus = snap["balance"]
                report.market_prices = snap["market_prices"]
                report.crop_status = snap["crop_status"]
                report.warehouse = snap["warehouse"]
                return snap

            snapshot = sync_snapshot(farm_data)
            crops = snapshot["crops"]
            ripe_plots = [p for p in snapshot["plots"] if p["state"] == "ripe"]
            empty_plots = [p for p in snapshot["plots"] if p["state"] == "empty"]
            self._log(
                "info",
                f"{site_name} 解析到余额 {snapshot['balance']}、Lv{snapshot['level']}、"
                f"{len(crops)} 种作物、{len(ripe_plots)} 可收获、{len(empty_plots)} 空地、"
                f"{len(snapshot['warehouse'])} 产物项",
            )

            def record(result: ActionResult) -> None:
                result.balance_after = getattr(report, "bonus", None)
                report.actions.append(result)
                self._log_action(site_name, result)
                if result.success and not result.skipped:
                    report.trades_count += 1
                    report.total_profit = round(float(report.total_profit) + float(result.profit), 2)

            if dry_run:
                if policy["auto_harvest"]:
                    for plot in ripe_plots:
                        record(ActionResult(
                            "harvest", plot["crop_name"] or plot["crop_id"], True,
                            plot_index=plot["position"], quantity=max(1, plot["yield"]),
                            message="dry-run：计划收获",
                        ))
                if policy["auto_sell"]:
                    remaining = max(0, int(policy["max_sell_per_run"]))
                    for crop_id, qty in snapshot["produce_counts"].items():
                        if remaining <= 0:
                            break
                        sell_qty = min(qty, remaining)
                        crop = crops.get(crop_id, {})
                        revenue = round(float(crop.get("sell_price", 0)) * sell_qty, 2)
                        record(ActionResult(
                            "sell", crop.get("name", crop_id), True,
                            profit=revenue, quantity=sell_qty,
                            message="dry-run：计划出售",
                        ))
                        remaining -= sell_qty
                if policy["auto_plant"] and empty_plots:
                    planned_empty = len(empty_plots)
                    level = snapshot["level"]
                    inv_seeds = [
                        (cid, qty) for cid, qty in snapshot["seed_counts"].items()
                        if qty > 0 and crops.get(cid, {}).get("level", 999) <= level
                    ]
                    inv_seeds.sort(key=lambda item: crops.get(item[0], {}).get("net_profit", 0), reverse=True)
                    used = 0
                    for cid, qty in inv_seeds:
                        if used >= planned_empty:
                            break
                        plant_qty = min(qty, planned_empty - used)
                        crop = crops.get(cid, {})
                        record(ActionResult(
                            "plant", crop.get("name", cid), True,
                            quantity=plant_qty, message="dry-run：计划用库存种子种植",
                        ))
                        used += plant_qty
                    still_empty = planned_empty - used
                    if still_empty > 0:
                        best = site_config.select_best_crop(
                            farm_data,
                            max_grow_seconds=max_grow_seconds,
                            preferred_crop_id=preferred_crop_id,
                            balance_override=snapshot["balance"],
                        )
                        if best:
                            afford = int(float(snapshot["balance"]) // float(best["seed_cost"]))
                            buy_qty = min(still_empty, afford, 99)
                            if buy_qty >= 1:
                                cost = round(float(best["seed_cost"]) * buy_qty, 2)
                                record(ActionResult(
                                    "buy_seed", best["name"], True,
                                    profit=-cost, quantity=buy_qty,
                                    message="dry-run：计划买种",
                                ))
                                record(ActionResult(
                                    "plant", best["name"], True,
                                    quantity=buy_qty, message="dry-run：计划种植",
                                ))
                report.status = "skipped"
                report.message = f"dry-run：记录 {len(report.actions)} 个计划操作"
                self._log(
                    "info",
                    f"{site_name} 完成：{report.trades_count} 笔交易，利润 "
                    f"{report.total_profit} {site_config.currency}",
                )
                return report

            # 1) 收获所有已成熟地块
            if policy["auto_harvest"]:
                for plot in ripe_plots:
                    pos = plot["position"]
                    current_action = "收获"
                    current_url = site_config.get_harvest_plot_url()
                    _, res_data, err = self._skit_api_request(
                        "POST", current_url, {}, headers, site_config,
                        payload={"position": pos}, retryable=False,
                    )
                    if err or not isinstance(res_data, dict):
                        self._log("warning", f"{site_name} 收获坑位 {pos} 失败：{err} (url={current_url})")
                        record(ActionResult(
                            "harvest", plot["crop_name"] or plot["crop_id"], False,
                            plot_index=pos, message=err or "收获失败",
                        ))
                        continue
                    if isinstance(res_data.get("farm"), dict):
                        farm_data = res_data["farm"]
                        snapshot = sync_snapshot(farm_data)
                        crops = snapshot["crops"]
                    r_info = res_data.get("result") or {}
                    crop_id = str(r_info.get("crop_id") or plot["crop_id"] or "")
                    crop_name = crops.get(crop_id, {}).get("name") or plot["crop_name"] or crop_id
                    qty = int(r_info.get("quantity") or plot["yield"] or 1)
                    exp = int(r_info.get("exp") or 0)
                    msg = f"收获 {qty} 个" + (f"，经验 +{exp}" if exp else "")
                    record(ActionResult(
                        "harvest", crop_name, True,
                        profit=0, value=qty, value_unit="个",
                        plot_index=pos, quantity=qty, message=msg,
                    ))
                    time.sleep(interval)

            # 2) 出售背包所有产物（受 max_sell_per_run 限制）
            if policy["auto_sell"]:
                remaining_sales = max(0, int(policy["max_sell_per_run"]))
                for crop_id, qty in list(snapshot["produce_counts"].items()):
                    if remaining_sales <= 0 or qty <= 0:
                        break
                    sell_qty = min(qty, remaining_sales)
                    crop = crops.get(crop_id, {})
                    crop_name = crop.get("name", crop_id)
                    current_action = "出售"
                    current_url = site_config.get_sell_produce_url()
                    _, res_data, err = self._skit_api_request(
                        "POST", current_url, {}, headers, site_config,
                        payload={"crop_id": crop_id, "quantity": sell_qty}, retryable=False,
                    )
                    if err or not isinstance(res_data, dict):
                        self._log("warning", f"{site_name} 出售 {crop_name} 失败：{err} (url={current_url})")
                        record(ActionResult(
                            "sell", crop_name, False, quantity=sell_qty, message=err or "出售失败",
                        ))
                        continue
                    if isinstance(res_data.get("farm"), dict):
                        farm_data = res_data["farm"]
                        snapshot = sync_snapshot(farm_data)
                        crops = snapshot["crops"]
                    r_info = res_data.get("result") or {}
                    actual_qty = int(r_info.get("quantity") or sell_qty)
                    revenue = round(float(r_info.get("revenue") or float(crop.get("sell_price", 0)) * actual_qty), 2)
                    record(ActionResult(
                        "sell", crop_name, True,
                        profit=revenue, quantity=actual_qty,
                        message=f"出售成功 收入 {revenue}",
                    ))
                    remaining_sales -= actual_qty
                    time.sleep(interval)

            # 3) 种植：优先消耗背包已有种子，再按周期/等级/余额差额购买并种满空地
            if policy["auto_plant"]:
                empty_plots = [p for p in snapshot["plots"] if p["state"] == "empty"]
                level = snapshot["level"]
                seed_queue: List[str] = []
                inv_seeds = [
                    (cid, qty) for cid, qty in snapshot["seed_counts"].items()
                    if qty > 0 and crops.get(cid, {}).get("level", 999) <= level
                ]
                inv_seeds.sort(key=lambda item: crops.get(item[0], {}).get("net_profit", 0), reverse=True)
                for cid, qty in inv_seeds:
                    seed_queue.extend([cid] * qty)

                still_empty = len(empty_plots) - len(seed_queue)
                if still_empty > 0:
                    best = site_config.select_best_crop(
                        farm_data,
                        max_grow_seconds=max_grow_seconds,
                        preferred_crop_id=preferred_crop_id,
                        balance_override=snapshot["balance"],
                    )
                    if best:
                        seed_cost = float(best["seed_cost"])
                        max_afford = int(float(snapshot["balance"]) // seed_cost) if seed_cost > 0 else still_empty
                        buy_qty = min(still_empty, max_afford, 99)
                        if buy_qty >= 1:
                            current_action = "买种"
                            current_url = site_config.get_buy_seed_url()
                            _, res_data, err = self._skit_api_request(
                                "POST", current_url, {}, headers, site_config,
                                payload={"crop_id": best["id"], "quantity": buy_qty},
                                retryable=False,
                            )
                            if err or not isinstance(res_data, dict):
                                self._log("warning", f"{site_name} 买种 {best['name']} 失败：{err} (url={current_url})")
                                record(ActionResult(
                                    "buy_seed", best["name"], False,
                                    quantity=buy_qty, message=err or "买种失败",
                                ))
                            else:
                                if isinstance(res_data.get("farm"), dict):
                                    farm_data = res_data["farm"]
                                    snapshot = sync_snapshot(farm_data)
                                    crops = snapshot["crops"]
                                r_info = res_data.get("result") or {}
                                actual_qty = int(r_info.get("quantity") or buy_qty)
                                cost = round(float(r_info.get("cost") or seed_cost * actual_qty), 2)
                                record(ActionResult(
                                    "buy_seed", best["name"], True,
                                    profit=-cost, quantity=actual_qty,
                                    message=f"购买种子成功 成本 {cost}",
                                ))
                                seed_queue.extend([best["id"]] * actual_qty)
                                time.sleep(interval)

                for plot, crop_id in zip(empty_plots, seed_queue):
                    pos = plot["position"]
                    crop_name = crops.get(crop_id, {}).get("name", crop_id)
                    current_action = "种植"
                    current_url = site_config.get_plant_plot_url()
                    _, res_data, err = self._skit_api_request(
                        "POST", current_url, {}, headers, site_config,
                        payload={"position": pos, "crop_id": crop_id}, retryable=False,
                    )
                    if err or not isinstance(res_data, dict):
                        self._log("warning", f"{site_name} 种植 {crop_name} 坑位 {pos} 失败：{err} (url={current_url})")
                        record(ActionResult(
                            "plant", crop_name, False, plot_index=pos, message=err or "种植失败",
                        ))
                        continue
                    if isinstance(res_data.get("farm"), dict):
                        farm_data = res_data["farm"]
                        snapshot = sync_snapshot(farm_data)
                        crops = snapshot["crops"]
                    record(ActionResult(
                        "plant", crop_name, True,
                        profit=0, plot_index=pos, quantity=1,
                        message=f"种植成功（坑位 {pos}）",
                    ))
                    time.sleep(interval)

            failures = sum(
                not action.success and not getattr(action, "skipped", False)
                for action in report.actions
            )
            report.status = "partial" if failures else "completed"
            report.message = (
                f"完成 {report.trades_count} 个操作"
                if report.actions
                else "无可执行操作"
            )
            self._log(
                "info",
                f"{site_name} 完成：{report.trades_count} 笔交易，利润 "
                f"{report.total_profit} {site_config.currency}",
            )
        except AuthError as error:
            report.status = "failed"
            report.message = f"认证失败：{error}"
            self._log(
                "error",
                f"{site_name} {current_action} 异常：{self._error_context(error, current_url)}",
            )
        except Exception as error:
            report.status = "failed"
            report.message = str(error)
            self._log(
                "error",
                f"{site_name} {current_action} 异常：{self._error_context(error, current_url)}",
            )
        return report
