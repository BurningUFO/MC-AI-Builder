"""Dispatch the model's bounded decisions through the Architect Bridge."""

from contextlib import suppress
import json
from time import monotonic, sleep

from src.architect import construction_intel, obstacle_advisor
from src.architect.observations import observation_image
from src.architect.providers import (SKILL_CALLS, TASK_ACTIONS, InvalidOutput, ModelBudgetExhausted, ModelError,
                                     ModelRateLimited, ModelTimeout, parse_intent)
from src.architect.scene import scene_context_message, world_context
from src.construction.client import BridgeError


MAX_TURNS = 5


def alignment(metadata):
    frame = metadata.get("planning_frame", {})
    point, rotation = frame.get("origin_from_scene"), frame.get("clockwise_degrees")
    if (type(point) is not list or len(point) != 3
            or any(type(value) is not int or abs(value) > 128 for value in point)
            or type(rotation) is not int or rotation not in (0, 90, 180, 270)):
        raise ValueError("planning_frame_unregistered")
    return {"building_origin_relative_to_scene": point, "building_clockwise_degrees": rotation}


def capture(runtime, send, offer):
    requested = send("capture")["observation_id"]
    cache = runtime.observation_cache
    deadline = monotonic() + 3.8
    while monotonic() < deadline:
        metadata = runtime.client.observation()
        if metadata.get("observation_id") == requested and metadata.get("capture_status") != "pending":
            job = metadata.get("world", {}).get("job", {})
            if (job.get("job_id") != offer["job_id"] or job.get("building_version") != offer["building_version"]
                    or job.get("state") != offer["task"]["state"]):
                raise ValueError(metadata.get("world_error", metadata.get("capture_error", "visual_checkpoint_changed")))
            world = world_context(metadata, moving=True)
            if world["unknown_unloaded"]:
                raise ValueError("site_not_loaded")
            image = observation_image(cache, metadata)
            scene = json.loads(scene_context_message(world, max_bytes=4800))
            scene["scene_to_building"] = alignment(metadata)
            runtime.trace.emit("planner_observation", observation_id=requested,
                               sample_span_ticks=metadata["world"]["sample_span_ticks"],
                               paired_tick_delta=metadata["world"]["frame_tick_delta"],
                               capture_ms=metadata.get("capture_ms"), fps=metadata.get("fps"),
                               processed=job["processed"], pose="route_first_person")
            return requested, image, scene
        sleep(.12)
    raise TimeoutError("camera_timeout")


def error_code(error):
    if isinstance(error, BridgeError):
        return error.body.get("error", "bridge_unavailable")
    if isinstance(error, OSError):
        return "bridge_unavailable"
    return {ModelTimeout: "model_timeout", ModelBudgetExhausted: "model_budget_exhausted",
            ModelRateLimited: "model_rate_limited", InvalidOutput: "invalid_model_output"}.get(type(error), "model_unavailable")


def decide(runtime, context, *, request=None, offer=None):
    """Feed tool receipts to another model turn, including the receipt for an accepted strategy."""
    context = dict(context, tool_results=[])
    request_binding = {"request_id": request["request_id"]} if request else {}
    attempted = set()
    applied = False
    observed = False
    repaired = False
    image = observation_id = None
    ending = ""

    def send(operation, **data):
        binding = {key: offer[key] for key in ("job_id", "building_version", "lease")} if offer else {}
        return runtime.client.planning(operation, **request_binding, **binding, **data)

    def expose_work():
        context["work"] = {key: offer[key] for key in ("event", "groups", "strategies", "user_hint",
                                                      "brain", "can_move", "can_prepare") if key in offer}
        if "user_hint" in context["work"]:
            context["work"]["user_hint"] = runtime.clean(context["work"]["user_hint"])[:160]
        context["work"]["can_observe"] = (
            bool(offer.get("can_observe")) and runtime.share_observations
            and callable(getattr(runtime.provider, "decide_with_view", None))
        )
        if offer.get("groups"):
            context["work"]["group_intelligence"] = construction_intel.score_planning_offer_groups(offer)
        if offer.get("task"):
            context["task"] = runtime.task_context(offer, offer["task"])
        if str(offer.get("event") or "").startswith("failure:"):
            plan_for_offer = None
            if hasattr(runtime, "resolve_active_spec"):
                with suppress(AttributeError, KeyError, TypeError):
                    _, active_spec = runtime.resolve_active_spec(
                        {"job": offer.get("task") if isinstance(offer.get("task"), dict) else {"job_id": offer.get("job_id")}}
                    )
                    if isinstance(active_spec, dict):
                        plan_for_offer = active_spec.get("plan")
            obs_advice = obstacle_advisor.advise_construction_obstacle(offer, plan=plan_for_offer)
            if obs_advice.has_obstacle:
                context["work"]["obstacle_advice"] = obs_advice.to_dict()
        send("thinking")

    def try_reflex_continuation():
        nonlocal applied
        if not (
            offer
            and offer.get("brain")
            and request is None
            and str(offer.get("event") or "").startswith("action_completed")
            and not str(offer.get("user_hint") or "").strip()
            and isinstance(offer.get("supply"), dict)
            and getattr(runtime, "reflex_continuation", True)
        ):
            return None
        intel = (context.get("work") or {}).get("group_intelligence") or {}
        ranked = intel.get("ranked_groups") or []
        if not ranked:
            return None

        ready_group = next(
            (g for g in ranked if float(g.get("in_hand_coverage", 0.0)) >= 1.0 - 1e-6),
            None,
        )
        if ready_group is not None:
            gid = ready_group["group"]
            intent_cand = {"action": "execute_group", "group": gid}
            with suppress(BridgeError, OSError, KeyError, ValueError):
                res = send(
                    "act",
                    action="execute_group",
                    group=gid,
                    reason=f"延续子目标零折返执行现货工作组 {gid}（{ready_group['steps']} 步）",
                )
                if res.get("result") in {"accepted", "completed"}:
                    applied = True
                    runtime.remember_work(offer, intent_cand, res)
                    runtime.trace.emit("brain_dispatch", action="execute_group", reflex=True, group=gid)
                    return intent_cand

        if offer.get("can_prepare") is False:
            next_rec = next((g for g in ranked if g.get("group") == "next"), None)
            if next_rec is not None:
                intent_cand = {"action": "execute_group", "group": "next"}
                with suppress(BridgeError, OSError, KeyError, ValueError):
                    res = send(
                        "act",
                        action="execute_group",
                        group="next",
                        reason=f"供料已就绪，直接执行下一工作组 next（{next_rec['steps']} 步）",
                    )
                    if res.get("result") in {"accepted", "completed"}:
                        applied = True
                        runtime.remember_work(offer, intent_cand, res)
                        runtime.trace.emit("brain_dispatch", action="execute_group", reflex=True, group="next")
                        return intent_cand
            return None

        stocked_group = next(
            (g for g in ranked if float(g.get("total_stock_coverage", 0.0)) >= 1.0 - 1e-6),
            None,
        )
        if stocked_group is not None:
            gid = stocked_group["group"]
            next_rec = next((g for g in ranked if g.get("group") == "next"), None)
            if gid != "next" and next_rec is not None and float(next_rec.get("total_stock_coverage", 0.0)) < 1.0 - 1e-6:
                with suppress(BridgeError, OSError, KeyError, ValueError):
                    res = send(
                        "act",
                        action="reorder_work",
                        group=gid,
                        reason=f"优先排入供料箱有现货的工作组 {gid}",
                    )
                    if res.get("result") in {"accepted", "completed"}:
                        applied = True
                        intent_cand = {"action": "reorder_work", "group": gid}
                        runtime.remember_work(offer, intent_cand, res)
                        runtime.trace.emit("brain_dispatch", action="reorder_work", reflex=True, group=gid)
                        return intent_cand
                return None
            if offer.get("can_prepare") is not False:
                with suppress(BridgeError, OSError, KeyError, ValueError):
                    res = send(
                        "act",
                        action="prepare_materials",
                        strategy="collect",
                        reason=f"自动往返供料箱补齐 {gid} 所需库存物料",
                    )
                    if res.get("result") in {"accepted", "completed"}:
                        applied = True
                        intent_cand = {"action": "prepare_materials", "strategy": "collect"}
                        runtime.remember_work(offer, intent_cand, res)
                        runtime.trace.emit("brain_dispatch", action="prepare_materials", reflex=True, strategy="collect")
                        return intent_cand
        return None

    try:
        if offer:
            expose_work()
            reflex_intent = try_reflex_continuation()
            if reflex_intent is not None:
                return reflex_intent
        for remaining in range(MAX_TURNS - 1, -1, -1):
            context["work"] = {**context.get("work", {}), "remaining_calls": remaining}
            brain = bool(offer and offer.get("brain") and request is None)
            try:
                if image is not None:
                    decision = runtime.provider.decide_with_view(context, image, observation_id=observation_id,
                                                                allow_upload=True)
                else:
                    decision = runtime.provider.decide(context)
                intent = parse_intent(decision)
            except InvalidOutput as error:
                if not brain or repaired or not remaining:
                    raise
                repaired = True
                reason = runtime.clean(str(error))[:120]
                context["tool_results"].append({"result": "blocked", "code": "invalid_model_output", "reason": reason})
                runtime.trace.emit("brain_output_rejected", reason=reason)
                continue
            finally:
                image = None
            action = intent["action"]
            if action not in SKILL_CALLS:
                ending = runtime.clean(intent.get("message", ""))[:240]
                if request is None and action not in {"chat", "clarify", "get_material_status", "pause_construction"}:
                    raise InvalidOutput("A background turn can use work skills and reply")
                return intent
            if not remaining and not (brain and action in TASK_ACTIONS | {"choose_work"}):
                raise InvalidOutput("The Builder reached its skill-call limit")
            result = {"result": "blocked", "code": "work_unavailable"}
            try:
                if action == "inspect_task":
                    if intent["topic"] == "work":
                        if offer is None:
                            offer = runtime.client.planning("claim", **request_binding)
                            if offer:
                                expose_work()
                        if offer:
                            if brain and "current_subgoal" in intent:
                                send("thinking")
                            result = {"result": "completed", "work": context["work"]}
                    else:
                        query = {key: intent[key] for key in ("topic", "group") if key in intent}
                        result = send("inspect", **query)
                elif action == "observe_task":
                    if offer and not observed and context["work"].get("can_observe") and not applied:
                        observed = True
                        observation_id, image, scene = capture(runtime, send, offer)
                        send("thinking", observation_id=observation_id)
                        result = {"result": "completed", "scene": scene}
                elif brain and action == "set_subgoals":
                    send("thinking")  # Recheck the lease before saving any model-authored state.
                    result = {"result": "completed", "task": offer["task"]}
                elif brain and action == "check_result":
                    result = send("inspect", topic="status")
                    if outcome := result["task"].get("last_action"):
                        result["execution"] = outcome
                elif brain:
                    arguments = {key: intent[key] for key in ("strategy", "group", "stance") if key in intent}
                    signature = json.dumps([action, arguments], sort_keys=True)
                    if signature in attempted:
                        result = {"result": "blocked", "code": "action_already_attempted"}
                    else:
                        attempted.add(signature)
                        result = send("act", action=action, **arguments,
                                      reason=runtime.clean(intent.get("message", ""))[:140])
                        applied = result["result"] in {"accepted", "completed"}
                elif offer and action == "choose_work":
                    signature = (intent["strategy"], intent.get("group"))
                    if applied or signature in attempted:
                        result = {"result": "blocked", "code": "strategy_already_attempted"}
                    else:
                        attempted.add(signature)
                        arguments = {"group": intent["group"]} if "group" in intent else {}
                        result = send("apply", strategy=intent["strategy"], **arguments,
                                      reason=runtime.clean(intent.get("message", ""))[:140])
                        applied = result["result"] in {"running", "completed"}
                        if applied:
                            context["work"]["strategies"] = []
            except (BridgeError, OSError, ValueError, KeyError) as error:
                image = None
                code = error_code(error) if isinstance(error, (BridgeError, OSError)) else "observation_unavailable"
                if code == "stale_request" or brain and code in {"stale_planning", "job_not_found"}:
                    raise
                result = {"result": "blocked", "code": code}
            if (action == "choose_work" and offer or brain and (action in TASK_ACTIONS or "current_subgoal" in intent)) and (
                    result.get("code") not in {"strategy_already_attempted", "action_already_attempted"}):
                runtime.remember_work(offer, intent, result)
            if action == "observe_task" and result["result"] == "completed":
                runtime.remember_observation(offer, result["scene"])
            if "task" in result:
                context["task"] = runtime.task_context(offer or request, result.pop("task"))
            context["tool_results"].append({"call": intent, **result})
            runtime.trace.emit("brain_skill", action=action, result=result["result"], code=result.get("code"),
                               topic=intent.get("topic"), group=intent.get("group"),
                               sampled_cells=len(result.get("cells", ())), candidate_stances=len(result.get("stances", ())))
            if brain and applied:
                runtime.trace.emit("brain_dispatch", action=action, execution=result.get("execution"))
                return intent
    except (ModelError, OSError, BridgeError) as error:
        if offer:
            ending = runtime.record_diagnostic(error_code(error)).recovery
        raise
    finally:
        if offer and not (offer.get("brain") and applied):
            should_notify = request is None
            finish_kwargs = {}
            if should_notify and not applied and hasattr(runtime, "coalesce_blocker_alert"):
                should_notify, ending, finish_kwargs = runtime.coalesce_blocker_alert(
                    offer, context.get("task"), ending
                )
            with suppress(BridgeError, OSError):
                send("finish", reason=ending, notify=should_notify, **finish_kwargs)


def run_once(runtime):
    offer = runtime.client.planning("claim", brain=True)
    if not offer:
        return
    with runtime.trace.bind(job_id=offer["job_id"], building_version=offer["building_version"],
                            planning_id=offer["lease"]):
        runtime.trace.emit("planning_claim", trigger=offer["event"])
        if offer.get("brain"):
            runtime.remember_outcome(offer)
        context = {"message": "根据这次施工事件决定下一步。", "event": "construction",
                   "task": runtime.task_context(offer, offer["task"])}
        try:
            decide(runtime, context, offer=offer)
        except (ModelError, OSError, BridgeError) as error:
            runtime.record_diagnostic(error_code(error))
