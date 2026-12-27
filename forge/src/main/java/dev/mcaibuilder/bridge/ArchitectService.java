package dev.mcaibuilder.bridge;

import com.google.gson.JsonArray;
import com.google.gson.JsonElement;
import com.google.gson.JsonObject;
import com.google.gson.JsonParseException;
import com.google.gson.JsonParser;
import dev.mcaibuilder.bridge.contracts.BuildPhase;
import dev.mcaibuilder.bridge.contracts.ChatActionButton;
import dev.mcaibuilder.bridge.contracts.ChatActionEnvelope;
import dev.mcaibuilder.bridge.contracts.ChatActionKind;
import dev.mcaibuilder.bridge.contracts.ContractWire;
import dev.mcaibuilder.bridge.contracts.WorldDigest;
import net.minecraft.core.BlockPos;
import net.minecraft.core.Direction;
import net.minecraft.network.chat.ClickEvent;
import net.minecraft.network.chat.Component;
import net.minecraft.network.chat.HoverEvent;
import net.minecraft.network.chat.MutableComponent;
import net.minecraft.server.level.ServerLevel;
import net.minecraft.server.level.ServerPlayer;
import net.minecraft.world.level.ClipContext;
import net.minecraft.world.phys.BlockHitResult;
import net.minecraft.world.phys.HitResult;
import net.minecraftforge.common.util.FakePlayer;
import net.minecraftforge.fml.loading.FMLPaths;

import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.time.Duration;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.HexFormat;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Objects;
import java.util.Set;
import java.util.TreeMap;
import java.util.UUID;
import java.util.regex.Pattern;

/** All methods run on the Minecraft server thread. The model runtime only polls and stages. */
final class ArchitectService {
    private static final long REQUEST_LIFETIME = Duration.ofMinutes(3).toMillis();
    private static final long RUNTIME_HEARTBEAT = Duration.ofSeconds(6).toNanos();
    private static final Set<String> APPROVALS = Logic.APPROVALS;
    private static final Set<String> REJECTIONS = Logic.REJECTIONS;
    private static final Set<String> RELOCATIONS = Logic.RELOCATIONS;
    private static final Set<String> SILENT_PAUSE_REASONS = Logic.SILENT_PAUSE_REASONS;
    private static final Set<String> SUPPLY_SHORTAGE_REASONS = Logic.SUPPLY_SHORTAGE_REASONS;

    enum InFlightTurnKind {
        APPROVAL_ATTEMPT,
        SUPERSEDE_DESIGN,
        CANCEL_IN_FLIGHT,
        PROGRESS_CHECKIN,
        READ_ONLY_QUERY,
        ADDENDUM_OR_MUTATION
    }

    private record Draft(JsonObject plan, UUID base, boolean surveyed, String visualGoal, boolean autonomous,
                         String terrainHash, String manifestHash) {
        UUID id() { return BuildPlan.id(plan, "plan_id"); }
        boolean terrain() { return plan.has("terrain"); }
    }

    private record VisualWatch(String goal, boolean checkpoint, boolean failure, boolean finalReview) {
        VisualWatch(String goal, boolean checkpoint) {
            this(goal, checkpoint, false, false);
        }

        VisualWatch observed(String event) {
            return new VisualWatch(goal, checkpoint || event.equals("checkpoint"),
                    failure || event.equals("failure"), finalReview || event.equals("final"));
        }
    }

    private static final class Request {
        final UUID id = UUID.randomUUID();
        long expires;
        final long started = BuildPerformance.clock();
        final long createdMillis = System.currentTimeMillis();
        final JsonObject input;
        final UUID siteJob;
        final boolean explicitTerrainMode;
        final boolean readOnlySide;
        boolean pausedJobForDesign;
        boolean terrainSurveyed;
        int checkCount;
        JsonObject stagedReport;
        final List<String> pendingNotes = new ArrayList<>();

        Request(JsonObject input, UUID siteJob, boolean explicitTerrainMode, boolean readOnlySide) {
            this.input = input;
            this.siteJob = siteJob;
            this.explicitTerrainMode = explicitTerrainMode;
            this.readOnlySide = readOnlySide;
            // A terrain design can involve several independently bounded model and Blender
            // calls. It stays pending until completed, replaced or rejected by the player.
            expires = (!readOnlySide && input.has("terrain_design"))
                    ? Long.MAX_VALUE : System.currentTimeMillis() + REQUEST_LIFETIME;
            input.addProperty("request_id", id.toString());
            if (readOnlySide) {
                input.addProperty("read_only_side", true);
            }
        }

        boolean expired(long now) {
            return expires <= now;
        }
    }

    private static final class Session {
        UUID active;
        VisualWatch watch;
        Draft draft;
        boolean reviewing;
        long reviewStarted;
        String notifiedProblem;
        BlockPos warehouseCenter;
        Request request;
        Request sideRequest;
    }

    private record Pending(ServerPlayer player, Session session, Request request) {}

    private final ServerLevel level;
    private final BuildSite site;
    private final ConstructionService construction;
    private final JobJournal journal;
    private final Map<UUID, Session> sessions = new HashMap<>();
    private boolean writable = true;
    private long runtimePoll;
    private SiteSurvey survey;

    ArchitectService(ServerLevel level, BuildSite site, ConstructionService construction) throws IOException {
        this.level = level;
        this.site = site;
        this.construction = construction;
        journal = new JobJournal(level, site, "mcaibuilder-architect.json");
        restore(journal.read());
        restoreConstructionWarehouseCenters();
    }

    private void restoreConstructionWarehouseCenters() {
        try {
            JsonObject saved = new JobJournal(level, site).read();
            if (saved == null) {
                return;
            }
            if (saved.has("warehouse") && saved.get("warehouse").isJsonObject()) {
                Warehouse.Source legacy = Warehouse.Source.read(saved.getAsJsonObject("warehouse"), site);
                Session s = sessions.computeIfAbsent(legacy.owner(), ignored -> new Session());
                if (s.warehouseCenter == null) {
                    s.warehouseCenter = legacy.pos();
                }
            }
            if (saved.has("warehouses") && saved.get("warehouses").isJsonArray()) {
                for (JsonElement el : saved.getAsJsonArray("warehouses")) {
                    if (el.isJsonObject()) {
                        Warehouse.Source src = Warehouse.Source.read(el.getAsJsonObject(), site);
                        Session s = sessions.computeIfAbsent(src.owner(), ignored -> new Session());
                        if (s.warehouseCenter == null) {
                            s.warehouseCenter = src.pos();
                        }
                    }
                }
            }
        } catch (IOException | RuntimeException ignored) {
            // Optional cross-journal warehouse center hydration.
        }
    }

    void receive(ServerPlayer player, String message) {
        requirePlayer(player);
        Session session = sessions.computeIfAbsent(player.getUUID(), ignored -> new Session());
        String input = message.strip();
        String[] parts = input.split("\\s+", 2);
        String verb = parts[0];
        switch (verb) {
            case "preview" -> {
                if (parts.length == 2 && parts[1].equals("clear")) {
                    GhostPreview.clear(player);
                    tell(player, "已清除这次的施工投影。");
                    return;
                }
            }
            case "link" -> {
                tell(player, runtimeOnline() ? "Agent 已连接。" : "Agent 未连接。请查看启动器。");
                return;
            }
            case "supply" -> {
                if (input.equals("supply revoke")) {
                    construction.revokeWarehouse(player);
                    session.warehouseCenter = null;
                    persist();
                    tell(player, "已停止从附近容器取料。");
                    return;
                }
                shareMaterials(player, session, parts.length == 1 ? player.blockPosition() : supplyPosition(input));
                return;
            }
            case "plan" -> {
                if (!construction.offerPlanning(session.active) || parts.length != 2 || parts[1].isBlank()
                        || parts[1].length() > 160 || parts[1].codePoints().anyMatch(Character::isISOControl)) {
                    throw Wire.conflict("planning_hint_unavailable", "在自己的施工任务中，可发送最多 160 字的施工顺序建议。");
                }
                construction.planningHint(parts[1].strip(), taskBrain && runtimeOnline());
                tell(player, "施工顺序建议已记录。");
                return;
            }
            case "work" -> {
                if (parts.length != 2) {
                    throw Wire.invalid("请提供自主建设的建筑需求。");
                }
                if (parts[1].equals("retry")) {
                    retryWorksitePreview(player, session);
                } else {
                    request(player, parts[1], true, false, false, !reviewOnly(parts[1]));
                }
                return;
            }
            case "design" -> {
                if (parts.length != 2) {
                    throw Wire.invalid("请提供在地形上设计的建筑需求。");
                }
                if (parts[1].equals("retry")) {
                    if (session.draft == null || !session.draft.terrain() || session.draft.base != null) {
                        throw Wire.conflict("no_draft", "没有可重新审阅的初始地形候选。");
                    }
                    if (!runtimeOnline()) {
                        tell(player, "Agent 未连接。请查看启动器。");
                        return;
                    }
                    queue(player, session, "重新核对已保存的地形候选", false, false, null, "new");
                    session.request.input.addProperty("terrain_retry", true);
                    tell(player, "正在重新核对已保存的蓝图和现场。");
                    return;
                }
                boolean amend = (session.draft != null && session.draft.terrain())
                        || (session.active != null && session.active.equals(currentJob()) && construction.terrainJob());
                requestTerrain(player, session, parts[1].strip(), amend);
                return;
            }
            case "worksite" -> {
                var state = construction.worksiteStatus();
                tell(player, "自主建设 " + state.get("state").getAsString() + " · "
                        + state.get("mode").getAsString() + " · "
                        + state.getAsJsonArray("protected_areas").size() + " 处保护区。");
                JsonObject task = ownedJob(session);
                if (task != null && task.has("preparation")) {
                    JsonObject preparation = task.getAsJsonObject("preparation");
                    tell(player, "清障 " + preparation.get("cleared").getAsInt() + " / "
                            + preparation.get("total").getAsInt()
                            + (preparation.has("next") ? "。待处理 " + preparation.get("next") + " · "
                                    + preparation.get("tool").getAsString() : "。"));
                }
                return;
            }
            case "materials" -> {
                reportMaterials(player, session);
                return;
            }
            case "approve", "reject" -> {
                UUID id = parts.length == 2 ? parseUuid(parts[1]) : session.draft == null ? null : session.draft.id();
                decide(player, session, id, verb.equals("approve"), false);
                return;
            }
            case "pause", "resume", "cancel" -> {
                UUID id = parts.length == 2 ? parseUuid(parts[1]) : session.active;
                control(player, session, id, verb);
                return;
            }
            case "skip_shortage", "swap_material" -> {
                handleContractSubcommand(player, session, verb, parts.length == 2 ? parts[1] : "");
                return;
            }
            default -> { }
        }
        request(player, input);
    }

    private void retryWorksitePreview(ServerPlayer player, Session session) {
        if (!construction.autonomousAvailable()) {
            throw Wire.conflict("worksite_permission_inactive", "请先审阅同一工作区的有效自主许可。");
        }
        if (session.draft == null || !session.draft.autonomous) {
            throw Wire.conflict("no_draft", "当前工作区没有可重新预览的自主方案。");
        }
        if (!runtimeOnline()) {
            tell(player, "Agent 未连接。请查看启动器。");
            return;
        }
        queue(player, session, "重新预览并核对现有自主建设方案", false, false, null);
        session.request.input.addProperty("worksite", true);
        session.request.input.addProperty("retry_worksite", true);
        tell(player, "正在重新核对同一方案和现场。");
    }

    void request(ServerPlayer player, String message) {
        request(player, message, false, false, false);
    }

    void request(ServerPlayer player, String message, boolean surveyed, boolean watch, boolean inspect) {
        request(player, message, surveyed, watch, inspect, false);
    }

    private static boolean reviewOnly(String message) {
        return message.matches("(?is).*(?:只设计|只要设计|只看|先预览|不(?:要|用|需要)\\s*(?:动工|施工|建)"
                + "|别\\s*(?:动工|施工|建)|先别建|do not build|don.t build|preview only).*");
    }

    static boolean isPublicReply(String message) {
        String reply = chatReply(message);
        return APPROVALS.contains(reply) || REJECTIONS.contains(reply) || RELOCATIONS.contains(reply)
                || Logic.isInFlightCancel(message) || materialNotice(message);
    }

    boolean handlesPublicChat(ServerPlayer player, String message) {
        if (!permitted(player)) {
            return false;
        }
        Session session = sessions.get(player.getUUID());
        if (session == null) {
            return false;
        }
        String reply = chatReply(message);
        boolean activeInFlight = hasActiveDesignRequest(session, System.currentTimeMillis());
        if (activeInFlight && (APPROVALS.contains(reply) || REJECTIONS.contains(reply)
                || Logic.isInFlightCancel(message))) {
            return true;
        }
        return (session.reviewing && (APPROVALS.contains(reply)
                || REJECTIONS.contains(reply) || RELOCATIONS.contains(reply)))
                || (session.draft != null || session.active != null) && materialNotice(message);
    }

    private static String chatReply(String input) {
        return Logic.chatReply(input);
    }

    private static boolean materialNotice(String input) {
        return chatReply(input).matches("(?is)^(?:材料(?:都)?(?:备齐|准备好|齐|到齐|补齐|放(?:在|到)?箱子里)(?:了)?"
                + "|(?:我)?(?:把)?材料(?:都)?放(?:到|在)?(?:附近)?(?:箱子|木桶)里了"
                + "|补好了|materials (?:are )?ready|materials (?:are )?in the chests)$");
    }

    static InFlightTurnKind classifyInFlightTurn(String message) {
        return InFlightTurnKind.valueOf(Logic.classifyInFlightTurnName(message));
    }

    private boolean hasActiveDesignRequest(Session session, long now) {
        Request r = session.request;
        return r != null && !r.expired(now) && Objects.equals(r.siteJob, currentJob()) && !r.input.has("event");
    }

    private void request(ServerPlayer player, String message, boolean surveyed, boolean watch, boolean inspect,
                         boolean autonomous) {
        requirePlayer(player);
        if (autonomous && !construction.autonomousAvailable()) {
            throw Wire.conflict("worksite_permission_inactive", "请先用 /architect site autonomy 选择权限并审阅施工区。");
        }
        if ((surveyed || watch || inspect) && !site.worldCopy()) {
            throw Wire.conflict("survey_requires_copy", "主动观察需要使用获准的世界副本。");
        }
        String input = message.strip();
        if (input.isEmpty() || input.length() > 600 || input.codePoints().anyMatch(Character::isISOControl)) {
            throw Wire.invalid("请输入 1–600 个字符的建筑需求。");
        }
        Session session = sessions.computeIfAbsent(player.getUUID(), ignored -> new Session());
        String reply = chatReply(input);
        long now = System.currentTimeMillis();

        if (!surveyed && !watch && !inspect && materialNotice(input)) {
            shareMaterials(player, session, player.blockPosition());
            return;
        }

        if (!surveyed && !watch && !inspect && hasActiveDesignRequest(session, now)) {
            handleInFlightNaturalTurn(player, session, session.request, input, now);
            return;
        }

        if (!surveyed && !watch && !inspect && session.reviewing && session.draft != null
                && (APPROVALS.contains(reply) || REJECTIONS.contains(reply))) {
            decide(player, session, session.draft.id(), APPROVALS.contains(reply), false);
            return;
        }
        if (!surveyed && !watch && !inspect && session.reviewing && RELOCATIONS.contains(reply)) {
            decide(player, session, session.draft.id(), false, false);
            tell(player, "请看向新的工地，再告诉我你想在那里建什么。");
            return;
        }

        UUID job = currentJob();
        boolean owned = session.active != null && session.active.equals(job);
        if (inspect && (!owned || session.watch == null)) {
            throw Wire.conflict("visual_job_required", "请先用 /architect supervise 批准一个视觉监管任务。");
        }
        if (inspect) {
            JsonObject current = ownedJob(session);
            if (current != null && current.get("state").getAsString().equals("running")) {
                construction.control("pause", job);
                tell(player, "施工已暂停。");
            }
        }
        if (!runtimeOnline()) {
            tell(player, "Agent 未连接。这条需求没有进入模型队列，请查看启动器。");
            return;
        }
        String feedback = inspect ? "requested" : null;
        if (owned) {
            construction.invalidatePlanning("new_player_request");
        }
        queue(player, session, input, surveyed, watch, feedback);
        if (autonomous) {
            session.request.input.addProperty("worksite", true);
        }
        tell(player, "收到，正在处理。");
    }

    private void handleInFlightNaturalTurn(ServerPlayer player, Session session, Request activeReq,
                                           String input, long now) {
        InFlightTurnKind kind = classifyInFlightTurn(input);
        switch (kind) {
            case APPROVAL_ATTEMPT -> throw Wire.conflict(
                    "stale_approval", "正在生成并审阅新方案，请等最终预览出来后再批准。"
            );
            case CANCEL_IN_FLIGHT -> cancelInFlightRequest(player, session, activeReq);
            case PROGRESS_CHECKIN -> tell(player, composeInFlightStatusReply(ownedJob(session), activeReq, now));
            case READ_ONLY_QUERY -> {
                if (!runtimeOnline()) {
                    tell(player, composeInFlightStatusReply(ownedJob(session), activeReq, now));
                    return;
                }
                queueSideRequest(player, session, input);
            }
            case SUPERSEDE_DESIGN -> {
                if (!runtimeOnline()) {
                    tell(player, "Agent 未连接。这条需求没有进入模型队列，请查看启动器。");
                    return;
                }
                String effectiveInput = input;
                if (chatReply(input).equals("取消重做") && activeReq.input.has("message")) {
                    String baseGoal = activeReq.input.get("message").getAsString();
                    effectiveInput = activeReq.pendingNotes.isEmpty()
                            ? baseGoal
                            : baseGoal + "；补充修改：" + String.join("；", activeReq.pendingNotes);
                    if (effectiveInput.length() > 600) {
                        effectiveInput = effectiveInput.substring(0, 600);
                    }
                }
                boolean carryPausedFlag = activeReq.pausedJobForDesign;
                stopSurvey();
                session.request = null;
                if (session.active != null && session.active.equals(currentJob())) {
                    construction.invalidatePlanning("new_player_request");
                }
                queue(player, session, effectiveInput, false, false, null);
                session.request.pausedJobForDesign = carryPausedFlag;
                tell(player, "已中止上一版生成，按新需求重新设计。");
            }
            case ADDENDUM_OR_MUTATION -> {
                String snippet = input.length() > 48 ? input.substring(0, 48) + "…" : input;
                if (activeReq.pendingNotes.size() < 4) {
                    activeReq.pendingNotes.add(snippet);
                }
                long elapsedSec = Math.max(1L, (now - activeReq.createdMillis) / 1000L);
                tell(player, "当前方案仍在" + describeInFlightStage(activeReq)
                        + "（已用时 " + elapsedSec + " 秒），已先记下「" + snippet
                        + "」；等预览出来后可直接在此基础上局部改图，或说「取消重做」立即重来。");
            }
        }
    }

    static String describeInFlightStage(Request activeReq) {
        if (activeReq == null) {
            return "处理中";
        }
        if (activeReq.stagedReport != null) {
            return "打包最终预览与候选清单";
        }
        if (activeReq.checkCount > 0) {
            return "进行第 " + activeReq.checkCount + " 轮场地结构核对与 Blender 视觉审阅";
        }
        if (activeReq.terrainSurveyed) {
            return "根据场地高差生成蓝图并执行空间自检";
        }
        if (activeReq.input.has("terrain_design")) {
            return "revise".equals(activeReq.input.get("terrain_design").getAsString())
                    ? "读取既有结构准备局部改图" : "勘察地形高差与附近箱子库存";
        }
        if (activeReq.input.has("survey")) {
            return "采集现场勘察观测";
        }
        if (activeReq.input.has("feedback")) {
            return "复查施工现场画面";
        }
        return "生成建筑蓝图与场地自检";
    }

    static String composeInFlightStatusReply(JsonObject job, Request activeReq, long nowMillis) {
        long elapsedSec = activeReq == null ? 0L : Math.max(1L, (nowMillis - activeReq.createdMillis) / 1000L);
        String stage = describeInFlightStage(activeReq);
        String jobNote = "";
        if (job != null && job.has("processed") && job.has("total")) {
            int ver = job.has("building_version") ? job.get("building_version").getAsInt() : 1;
            int placed = job.has("placed") ? job.get("placed").getAsInt() : job.get("processed").getAsInt();
            int targetCount = job.has("target_count") ? job.get("target_count").getAsInt() : job.get("total").getAsInt();
            jobNote = "（在建 V" + ver + " 已落位 " + placed + "/" + targetCount + " 格）";
        }
        return "正在" + stage + jobNote + "，已进行 " + elapsedSec + " 秒；完成后会立即展示预览，如需中止可说「取消方案」。";
    }

    private void cancelInFlightRequest(ServerPlayer player, Session session, Request activeReq) {
        boolean hadExplicitTerrain = activeReq.explicitTerrainMode || activeReq.stagedReport != null;
        session.request = null;
        stopSurvey();
        if (hadExplicitTerrain && session.draft != null) {
            discardRevision(session.draft);
            session.draft = null;
            session.reviewing = false;
            GhostPreview.clear(player);
        }
        boolean resumedJob = restorePausedForDesignJob(player, session, activeReq);
        persist();
        tell(player, resumedJob ? "已取消这份设计，原施工任务已恢复。" : "已取消这份设计。");
    }

    private void pauseOwnedRunningJobForDesign(ServerPlayer player, Session session, Request request, boolean revise) {
        if (!revise) {
            return;
        }
        JsonObject job = ownedJob(session);
        if (job != null && "running".equals(job.get("state").getAsString())) {
            construction.control("pause", session.active, player.getUUID());
            if (request != null) {
                request.pausedJobForDesign = true;
            }
        }
    }

    private boolean restorePausedForDesignJob(ServerPlayer player, Session session, Request request) {
        if (request == null || !request.pausedJobForDesign || session.draft != null || session.active == null) {
            return false;
        }
        request.pausedJobForDesign = false;
        JsonObject job = ownedJob(session);
        if (job == null || !"paused".equals(job.get("state").getAsString())) {
            return false;
        }
        String reason = job.has("reason") ? job.get("reason").getAsString() : "";
        if (!reason.equals("paused_by_request") && !reason.equals("change_rejected")) {
            return false;
        }
        try {
            construction.control("resume", session.active, player.getUUID());
            if (taskBrain && runtimeOnline() && construction.terrainJob()) {
                construction.requestBrain("resumed");
            }
            return true;
        } catch (Wire.Problem ignored) {
            return false;
        }
    }

    private void requestTerrain(ServerPlayer player, Session session, String message, boolean revise) {
        if (!site.worldCopy()) {
            throw Wire.conflict("survey_requires_copy", "地形设计需要使用获准的世界副本。");
        }
        if (message.isBlank() || message.length() > 600) {
            throw Wire.invalid("请输入 1–600 个字符的建筑需求。");
        }
        if (!runtimeOnline()) {
            tell(player, "Agent 未连接。请查看启动器。");
            return;
        }
        boolean pausedForDesign = false;
        if (revise && session.draft == null) {
            JsonObject job = ownedJob(session);
            if (job != null && job.get("state").getAsString().equals("running")) {
                construction.control("pause", session.active, player.getUUID());
                pausedForDesign = true;
            } else if (session.request != null && session.request.pausedJobForDesign) {
                pausedForDesign = true;
            }
        }
        session.reviewing = false;
        GhostPreview.clear(player);
        persist();
        stopSurvey();
        queue(player, session, message, false, false, null, revise ? "revise" : "new");
        session.request.pausedJobForDesign = pausedForDesign;
        tell(player, revise ? "正在按这份候选修改并重新检查。" : "正在勘察地形、设计并进行 Blender 审阅。");
    }

    private void discardTerrainRequest(ServerPlayer player, Session session) {
        Request prev = session.request;
        if (session.draft != null) discardRevision(session.draft);
        session.draft = null;
        session.request = null;
        session.reviewing = false;
        stopSurvey();
        GhostPreview.clear(player);
        restorePausedForDesignJob(player, session, prev);
        persist();
        tell(player, "已取消这份设计。");
    }

    private void queue(ServerPlayer player, Session session, String input,
                       boolean surveyed, boolean watch, String feedback) {
        queue(player, session, input, surveyed, watch, feedback, null);
    }

    private void queue(ServerPlayer player, Session session, String input,
                       boolean surveyed, boolean watch, String feedback, String terrainMode) {
        JsonObject context = buildRequestContext(player, session, input, surveyed, watch, feedback, terrainMode);
        session.request = new Request(context, currentJob(), terrainMode != null, false);
    }

    private void queueSideRequest(ServerPlayer player, Session session, String input) {
        JsonObject context = buildRequestContext(player, session, input, false, false, null, null);
        session.sideRequest = new Request(context, currentJob(), false, true);
    }

    private JsonObject buildRequestContext(ServerPlayer player, Session session, String input,
                                           boolean surveyed, boolean watch, String feedback, String terrainMode) {
        JsonObject context = worldContext(player, surveyed || terrainMode != null);
        if (terrainMode != null) {
            context.addProperty("terrain_design", terrainMode);
        }
        context.addProperty("player_id", player.getUUID().toString());
        context.addProperty("message", input);
        context.addProperty("phase", phase(session, true));
        context.add("available_mod_blocks", construction.moddedMaterials());
        if (site.survival()) {
            context.add("supply", supplyContext(session, player.getUUID()));
        }
        JsonObject owned = ownedJob(session);
        if (owned != null) {
            context.add("job", owned);
            context.add("task", construction.taskContext());
        }
        if (session.draft != null) {
            context.add("draft", serializeDraftContext(session.draft, session.reviewing));
        }
        if (surveyed) {
            context.addProperty("survey", true);
        }
        if (watch) {
            context.addProperty("watch_build", true);
        }
        if (feedback != null) {
            context.addProperty("feedback", feedback);
            context.addProperty("visual_goal", session.watch.goal);
            if (feedback.equals("final")) {
                context.addProperty("final_verified", construction.verifiedFinishedSite(session.active));
            }
        }
        WorldDigest digest = currentWorldDigest(player, session);
        if (digest != null) {
            context.add("world_digest", digest.toJson());
        }
        return context;
    }

    private static JsonObject serializeDraftContext(Draft draft, boolean reviewing) {
        JsonObject out = new JsonObject();
        for (String field : new String[]{"plan_id", "building_id", "building_version", "model_sha256", "origin", "rotation"}) {
            if (draft.plan.has(field)) {
                out.add(field, draft.plan.get(field));
            }
        }
        out.addProperty("revision", draft.base != null);
        out.addProperty("terrain", draft.terrain());
        out.addProperty("reviewing", reviewing);
        if (draft.plan.has("source_project") && !draft.plan.get("source_project").isJsonNull()) {
            out.add("source_project", draft.plan.get("source_project"));
        }
        return out;
    }

    static boolean isDeferrableFurnishing(String itemId) {
        return Logic.isDeferrableFurnishing(itemId);
    }

    private WorldDigest currentWorldDigest(ServerPlayer player, Session session) {
        try {
            WorldDigest.ElevationDigest elevation = buildElevationDigest(player);
            WorldDigest.CursorProgress progress = buildCursorProgress(session);
            WorldDigest.InventoryDigest inventory = buildInventoryDigest(player, session);
            return new WorldDigest(elevation, progress, inventory);
        } catch (RuntimeException ex) {
            ForgeBridge.LOGGER.warn("Could not assemble WorldDigest: {}", ex.getMessage());
            return null;
        }
    }

    private WorldDigest.ElevationDigest buildElevationDigest(ServerPlayer player) {
        if (site.worldCopy()) {
            JsonObject field = TerrainDesign.survey(level, site);
            BlockPos min = Wire.position(field.get("min"), "terrain.min");
            BlockPos max = Wire.position(field.get("max"), "terrain.max");
            int sx = Math.max(1, max.getX() - min.getX() + 1);
            int sy = Math.max(1, max.getY() - min.getY() + 1);
            int sz = Math.max(1, max.getZ() - min.getZ() + 1);
            int unknown = field.has("unknown_columns") ? Math.max(0, field.get("unknown_columns").getAsInt()) : 0;
            int minY = field.has("min_surface_y") ? field.get("min_surface_y").getAsInt() : 0;
            int maxY = field.has("max_surface_y") ? field.get("max_surface_y").getAsInt() : minY;
            int relief = Math.max(0, maxY - minY);
            int standableCount = 0;
            if (field.has("standable") && field.get("standable").isJsonArray()) {
                for (JsonElement rowEl : field.getAsJsonArray("standable")) {
                    String row = rowEl.getAsString();
                    for (int i = 0; i < row.length(); i++) {
                        if (row.charAt(i) == '+') {
                            standableCount++;
                        }
                    }
                }
            }
            double ratio = Math.min(1.0, Math.max(0.0, (double) standableCount / Math.max(1, sx * sz)));
            Map<String, Integer> features = new TreeMap<>();
            if (field.has("feature_counts") && field.get("feature_counts").isJsonObject()) {
                for (var entry : field.getAsJsonObject("feature_counts").entrySet()) {
                    if (ContractWire.SAFE_TOKEN.matcher(entry.getKey()).matches()) {
                        int count = entry.getValue().getAsInt();
                        if (count >= 0) {
                            features.put(entry.getKey(), count);
                        }
                    }
                }
            }
            return new WorldDigest.ElevationDigest(List.of(sx, sy, sz), minY, maxY, relief, ratio, unknown, features);
        }
        BlockPos anchor = player.blockPosition();
        BuildSite.Box area = site.area();
        int minX = Math.max(area.min().getX(), anchor.getX() - 16);
        int maxX = Math.min(area.max().getX(), anchor.getX() + 16);
        int minZ = Math.max(area.min().getZ(), anchor.getZ() - 16);
        int maxZ = Math.min(area.max().getZ(), anchor.getZ() + 16);
        int sx = Math.max(1, maxX - minX + 1);
        int sy = Math.max(1, area.max().getY() - area.min().getY() + 1);
        int sz = Math.max(1, maxZ - minZ + 1);
        int lowY = Integer.MAX_VALUE;
        int highY = Integer.MIN_VALUE;
        int unknown = 0;
        int standable = 0;
        for (int z = minZ; z <= maxZ; z++) {
            for (int x = minX; x <= maxX; x++) {
                BlockPos probe = new BlockPos(x, area.min().getY(), z);
                if (!level.hasChunkAt(probe)) {
                    unknown++;
                    continue;
                }
                Integer surfaceY = null;
                for (int y = area.max().getY(); y >= area.min().getY(); y--) {
                    BlockPos pos = new BlockPos(x, y, z);
                    var state = level.getBlockState(pos);
                    if (state.getFluidState().isEmpty() && state.isFaceSturdy(level, pos, Direction.UP)) {
                        surfaceY = y;
                        if (BuildTerrain.canStand(level, pos.above())) {
                            standable++;
                        }
                        break;
                    }
                }
                if (surfaceY == null) {
                    unknown++;
                } else {
                    lowY = Math.min(lowY, surfaceY - anchor.getY());
                    highY = Math.max(highY, surfaceY - anchor.getY());
                }
            }
        }
        int minSurf = highY >= lowY ? lowY : 0;
        int maxSurf = highY >= lowY ? highY : 0;
        double ratio = Math.min(1.0, Math.max(0.0, (double) standable / Math.max(1, sx * sz)));
        return new WorldDigest.ElevationDigest(List.of(sx, sy, sz), minSurf, maxSurf, maxSurf - minSurf, ratio, unknown, Map.of());
    }

    private WorldDigest.CursorProgress buildCursorProgress(Session session) {
        JsonObject job = ownedJob(session);
        if (job == null) {
            return null;
        }
        String jobId = job.has("job_id") ? job.get("job_id").getAsString() : null;
        String state = job.get("state").getAsString();
        int total = Math.max(0, job.get("total").getAsInt());
        int processed = Math.max(0, Math.min(total, job.get("processed").getAsInt()));
        int placed = job.has("placed") ? Math.max(0, job.get("placed").getAsInt()) : 0;
        int removed = job.has("removed") ? Math.max(0, job.get("removed").getAsInt()) : 0;
        int deferred = job.has("deferred_shortage_count") ? Math.max(0, job.get("deferred_shortage_count").getAsInt()) : 0;
        BuildPhase currentPhase = job.has("current_phase") && !job.get("current_phase").isJsonNull()
                ? BuildPhase.parse(job.get("current_phase").getAsString()) : null;
        String clusterId = job.has("current_cluster_id") && !job.get("current_cluster_id").isJsonNull()
                ? job.get("current_cluster_id").getAsString() : null;
        return new WorldDigest.CursorProgress(jobId, state, processed, total, placed, removed, deferred, currentPhase, clusterId);
    }

    private WorldDigest.InventoryDigest buildInventoryDigest(ServerPlayer player, Session session) {
        if (!site.survival()) {
            return new WorldDigest.InventoryDigest(
                    16, 0, true, Map.of(), Map.of(), List.of(), "preset", false, true, null
            );
        }
        JsonObject supply = supplyContext(session, player.getUUID());
        boolean approved = supply.has("warehouse_approved") && supply.get("warehouse_approved").getAsBoolean();
        int containers = supply.has("containers") ? Math.max(0, supply.get("containers").getAsInt()) : 0;
        Map<String, Integer> stocked = new TreeMap<>();
        if (approved) {
            if (supply.has("warehouse_items") && supply.get("warehouse_items").isJsonObject()) {
                copySafeIntMap(supply.getAsJsonObject("warehouse_items"), stocked);
            }
            Map<String, Integer> missing = computeDigestMissing(supply, true, stocked);
            List<String> deferrable = collectDeferrableShortages(missing);
            List<Integer> centerList = resolveWarehouseCenter(session, supply);
            return new WorldDigest.InventoryDigest(
                    16, containers, true, stocked, missing, deferrable,
                    "authorized_supply_and_site", true, true, centerList
            );
        }
        BlockPos p = player.blockPosition();
        var previewStocks = Warehouse.scan(level, site, new Warehouse.Source(player.getUUID(), p), false);
        containers = previewStocks.size();
        copySafeIntMap(Warehouse.jsonTotals(Warehouse.stocked(previewStocks)), stocked);
        Map<String, Integer> missing = computeDigestMissing(supply, false, stocked);
        List<String> deferrable = collectDeferrableShortages(missing);
        return new WorldDigest.InventoryDigest(
                16, containers, false, stocked, missing, deferrable,
                "nearby_radius", false, true, List.of(p.getX(), p.getY(), p.getZ())
        );
    }

    static boolean withinScanScopeCoords(int x, int y, int z, int cx, int cy, int cz,
                                         int minX, int minY, int minZ, int maxX, int maxY, int maxZ,
                                         boolean includeSiteArea) {
        return Logic.withinScanScopeCoords(x, y, z, cx, cy, cz, minX, minY, minZ, maxX, maxY, maxZ, includeSiteArea);
    }

    private static List<Integer> resolveWarehouseCenter(Session session, JsonObject supply) {
        if (supply != null && supply.has("scan_center") && supply.get("scan_center").isJsonArray()) {
            JsonArray arr = supply.getAsJsonArray("scan_center");
            if (arr.size() == 3) {
                return List.of(arr.get(0).getAsInt(), arr.get(1).getAsInt(), arr.get(2).getAsInt());
            }
        }
        if (session != null && session.warehouseCenter != null) {
            BlockPos c = session.warehouseCenter;
            return List.of(c.getX(), c.getY(), c.getZ());
        }
        return null;
    }

    static Map<String, Integer> computeDigestMissing(JsonObject supply, boolean approved, Map<String, Integer> stocked) {
        return Logic.computeDigestMissing(supply, approved, stocked);
    }

    private static List<String> collectDeferrableShortages(Map<String, Integer> missing) {
        List<String> deferrable = new ArrayList<>();
        for (String itemId : missing.keySet()) {
            if (isDeferrableFurnishing(itemId)) {
                deferrable.add(itemId);
            }
        }
        return deferrable;
    }

    private static void copySafeIntMap(JsonObject source, Map<String, Integer> target) {
        for (var entry : source.entrySet()) {
            if (ContractWire.SAFE_TOKEN.matcher(entry.getKey()).matches() && entry.getValue().isJsonPrimitive()) {
                int count = entry.getValue().getAsInt();
                if (count >= 0) {
                    target.put(entry.getKey(), count);
                }
            }
        }
    }

    private void handleContractSubcommand(ServerPlayer player, Session session, String verb, String args) {
        String trimmed = args == null ? "" : args.strip();
        ForgeBridge.LOGGER.info("architect_contract_subcommand player={} verb={} args={}",
                player.getUUID(), verb, trimmed);
        if (verb.equals("skip_shortage")) {
            UUID target = trimmed.isEmpty()
                    ? (session.draft != null ? session.draft.id() : session.active)
                    : parseUuid(trimmed);
            if (session.draft != null && session.reviewing && session.draft.id().equals(target)) {
                decide(player, session, target, true, false);
                return;
            }
            JsonObject job = ownedJob(session);
            if (job != null && session.active != null && session.active.equals(target)) {
                session.notifiedProblem = null;
                construction.skipShortageFurnishings(player.getUUID());
                if (construction.offerPlanning(session.active)) {
                    construction.planningHint("后置紧缺软装，优先完成已备齐的主体与封顶结构", taskBrain && runtimeOnline());
                }
                JsonObject refreshed = ownedJob(session);
                if (refreshed != null && refreshed.get("state").getAsString().equals("paused")) {
                    construction.control("resume", session.active, player.getUUID());
                }
                tell(player, "已将紧缺软装设为后置，先推进主体与封顶施工；补齐材料后再补装。");
                return;
            }
            tell(player, "已记录跳过紧缺软装偏好。");
            return;
        }
        if (verb.equals("swap_material")) {
            String[] tokens = trimmed.isEmpty() ? new String[0] : trimmed.split("\\s+");
            if (tokens.length < 1) {
                throw Wire.invalid("需要指定目标方案编号。");
            }
            parseUuid(tokens[0]);
            String swapPrompt;
            if (tokens.length >= 3) {
                try {
                    String fromItem = ContractWire.requireSafeToken(tokens[1], "from");
                    String toItem = ContractWire.requireSafeToken(tokens[2], "to");
                    swapPrompt = "请将方案中的 " + fromItem + " 局部替换为 " + toItem;
                } catch (IllegalArgumentException badToken) {
                    throw Wire.invalid("替换材料标识格式无效。");
                }
            } else {
                swapPrompt = "请将方案中的紧缺材料替换为附近箱子已备齐的同类材料";
            }
            boolean terrainTarget = (session.draft != null && session.draft.terrain())
                    || (session.active != null && session.active.equals(currentJob()) && construction.terrainJob());
            if (terrainTarget) {
                requestTerrain(player, session, swapPrompt, true);
            } else {
                request(player, swapPrompt);
            }
        }
    }

    private JsonObject supplyContext(Session session, UUID owner) {
        if (site.survival() && session.draft != null) {
            try {
                JsonObject supply = inspect(session.draft, false, owner).getAsJsonObject("supply");
                if (supply != null) {
                    return supply;
                }
            } catch (Wire.Problem error) {
                JsonObject unavailable = construction.materials(owner);
                unavailable.addProperty("reason", error.code);
                return unavailable;
            }
        }
        return construction.materials(owner);
    }

    private String phase(Session session, boolean handling) {
        if (session.draft != null && session.reviewing) {
            return "REVIEWING";
        }
        JsonObject job = ownedJob(session);
        if (job != null) {
            String reason = job.has("reason") ? job.get("reason").getAsString() : "";
            if (SUPPLY_SHORTAGE_REASONS.contains(reason)) {
                return "SUPPLY_CHECK";
            }
            String state = job.get("state").getAsString();
            if (state.equals("running") || state.equals("paused")) {
                return "BUILDING";
            }
            if (state.equals("completed")) {
                return "DONE";
            }
        }
        return handling ? "DESIGNING" : "IDLE";
    }

    private void shareMaterials(ServerPlayer player, Session session, BlockPos center) {
        construction.authorizeWarehouse(player, center);
        session.warehouseCenter = center.immutable();
        JsonObject job = ownedJob(session);
        if (job != null && "paused".equals(job.get("state").getAsString()) && job.has("reason")) {
            session.notifiedProblem = currentBlockerProblemKey(session, job);
        } else {
            session.notifiedProblem = null;
        }
        persist();
        reportMaterials(player, session);
    }

    private void reportMaterials(ServerPlayer player, Session session) {
        JsonObject stock = supplyContext(session, player.getUUID());
        if (!site.survival()) {
            tell(player, "我有练习世界提供的材料。");
        } else if (runtimeOnline() && session.request == null) {
            queue(player, session, "请根据附近库存告诉我还缺什么材料。", false, false, null);
            session.request.input.addProperty("event", "supply_update");
            session.request.input.addProperty("phase", "SUPPLY_CHECK");
        } else {
            JsonObject job = ownedJob(session);
            JsonObject task = job != null ? construction.taskContext() : null;
            String reason = job != null && job.has("reason") ? job.get("reason").getAsString() : "awaiting_materials";
            tell(player, formatSupplyFallbackMessage(job, task, stock, reason));
            List<ChatActionButton> buttons = fallbackSupplyButtons(session.active, stock);
            if (!buttons.isEmpty()) {
                renderActionButtons(player, buttons);
            }
        }
    }

    private static BlockPos supplyPosition(String input) {
        String[] parts = input.split("\\s+");
        if (parts.length == 4) {
            try {
                return new BlockPos(Integer.parseInt(parts[1]), Integer.parseInt(parts[2]), Integer.parseInt(parts[3]));
            } catch (NumberFormatException ignored) {
                // The optional coordinates supply a scan center.
            }
        }
        throw Wire.invalid("说「材料齐了」或使用 /architect supply，Builder 会盘点附近的箱子。");
    }

    boolean runtimeOnline() {
        return writable && runtimePoll != 0 && System.nanoTime() - runtimePoll < RUNTIME_HEARTBEAT;
    }

    boolean playerOnline() {
        return site.architect().players().stream()
                .anyMatch(id -> level.getServer().getPlayerList().getPlayer(id) != null);
    }

    private boolean taskBrain;

    JsonObject inbox(boolean taskBrain) {
        runtimePoll = System.nanoTime();
        this.taskBrain = taskBrain;
        JsonArray requests = new JsonArray();
        long now = System.currentTimeMillis();
        UUID active = currentJob();
        for (var entry : sessions.entrySet()) {
            Session session = entry.getValue();
            ServerPlayer player = level.getServer().getPlayerList().getPlayer(entry.getKey());
            Request request = session.request;
            if (request != null) {
                if (request.expired(now)) {
                    restorePausedForDesignJob(player, session, request);
                    session.request = null;
                    if (permitted(player)) {
                        tell(player, "这一条处理已超时，请再试一次。");
                    }
                } else if (!Objects.equals(request.siteJob, active)) {
                    session.request = null;
                    if (permitted(player)) {
                        tell(player, "当前施工已切换，请对当前版本重新提出需求。");
                    }
                } else if (permitted(player)) {
                    if (request.started != 0) {
                        request.input.addProperty("bridge_queue_ms", (System.nanoTime() - request.started) / 1_000_000.0);
                    }
                    requests.add(request.input);
                }
            }
            Request side = session.sideRequest;
            if (side != null) {
                if (side.expired(now) || !Objects.equals(side.siteJob, active)) {
                    session.sideRequest = null;
                } else if (permitted(player)) {
                    if (side.started != 0) {
                        side.input.addProperty("bridge_queue_ms", (System.nanoTime() - side.started) / 1_000_000.0);
                    }
                    requests.add(side.input);
                }
            }
        }
        JsonObject result = new JsonObject();
        result.add("requests", requests);
        return result;
    }

    boolean awaitingApproval() {
        return sessions.values().stream().anyMatch(session -> session.reviewing);
    }

    JsonObject planning(JsonObject body, NpcObservations observations) {
        String operation = Wire.string(body.get("operation"), "operation");
        UUID job = currentJob();
        if (body.has("request_id")) {
            Pending pending = requireRequest(body);
            if (job == null || !job.equals(pending.session.active)) {
                throw Wire.conflict("no_job", "当前会话没有施工任务。");
            }
            if (pending.session.reviewing && !Set.of("inspect", "finish").contains(operation)) {
                throw Wire.conflict("change_pending", "请先处理待审阅方案。");
            }
            if (pending.request.readOnlySide && !Set.of("claim", "inspect", "thinking", "finish").contains(operation)) {
                throw Wire.conflict("read_only_request", "旁路咨询不能修改当前施工计划。");
            }
            JsonObject result = construction.planning(operation, pending.player, body, observations);
            maybeRenderPlanningButtons(pending.player, operation, body);
            if (operation.equals("finish")) {
                recordHandledStallFromPlanning(pending.session);
            }
            return result;
        }
        if (writable && runtimeOnline() && job != null) {
            if (operation.equals("claim") && body.has("brain") && !taskBrain) {
                return new JsonObject();
            }
            for (var entry : sessions.entrySet()) {
                Session session = entry.getValue();
                if (!job.equals(session.active) || session.request != null || session.reviewing) {
                    continue;
                }
                ServerPlayer player = level.getServer().getPlayerList().getPlayer(entry.getKey());
                if (permitted(player)) {
                    JsonObject result = construction.planning(operation, player, body, observations);
                    maybeRenderPlanningButtons(player, operation, body);
                    if (operation.equals("finish")) {
                        recordHandledStallFromPlanning(session);
                    }
                    return result;
                }
            }
        }
        if (operation.equals("claim")) {
            return new JsonObject();
        }
        throw Wire.conflict("stale_planning", "施工、玩家授权或连接状态已改变。");
    }

    private void recordHandledStallFromPlanning(Session session) {
        JsonObject latestJob = ownedJob(session);
        if (latestJob != null && "paused".equals(latestJob.get("state").getAsString()) && latestJob.has("reason")) {
            session.notifiedProblem = currentBlockerProblemKey(session, latestJob);
        }
    }

    private static void maybeRenderPlanningButtons(ServerPlayer player, String operation, JsonObject body) {
        if (!operation.equals("finish") || !body.has("notify") || !body.get("notify").getAsBoolean()
                || !body.has("chat_actions") || !body.get("chat_actions").isJsonArray()) {
            return;
        }
        var rows = body.getAsJsonArray("chat_actions");
        if (rows.isEmpty() || rows.size() > 8) {
            return;
        }
        List<ChatActionButton> buttons = new ArrayList<>();
        for (var row : rows) {
            try {
                buttons.add(ChatActionButton.fromJson(Wire.object(row, "chat_action")));
            } catch (RuntimeException ignored) {
                return;
            }
        }
        if (!buttons.isEmpty()) {
            renderActionButtons(player, buttons);
        }
    }

    JsonObject survey(JsonObject body, NpcObservations observations) {
        Pending pending = requireRequest(body);
        Request request = pending.request;
        if (request.readOnlySide) {
            throw Wire.conflict("read_only_request", "当前正在生成主方案，旁路咨询仅支持只读答复。");
        }
        String action = body.has("action") ? body.get("action").getAsString() : null;
        if ("terrain_map".equals(action)) {
            if (!site.worldCopy()) {
                throw Wire.conflict("survey_requires_copy", "地形设计需要使用获准的世界副本。");
            }
            if (request.stagedReport != null) {
                throw Wire.conflict("request_already_staged", "本条需求已有已审阅的最终候选。");
            }
            if (!request.input.has("terrain_design")) {
                boolean revise = (pending.session.draft != null && pending.session.draft.terrain())
                        || (ownedJob(pending.session) != null && construction.terrainJob());
                pauseOwnedRunningJobForDesign(pending.player, pending.session, request, revise);
                request.input.addProperty("terrain_design", revise ? "revise" : "new");
                request.expires = Long.MAX_VALUE;
            }
            request.terrainSurveyed = true;
            return construction.surveyTerrain();
        }
        boolean terrain = request.input.has("terrain_design");
        boolean passive = request.input.has("feedback");
        if (observations == null || !(request.input.has("survey") || passive || terrain) || request.stagedReport != null
                || passive && !construction.observationCheckpoint(request.siteJob)) {
            throw Wire.conflict("survey_not_requested", "这条游戏内需求没有请求主动观察。");
        }
        UUID owner = pending.player.getUUID();
        if (survey == null || !survey.matches(request.id, owner)) {
            stopSurvey();
            survey = new SiteSurvey(construction, request.id, owner, passive, request.input.has("worksite"));
        }
        return survey.handle(body, pending.player);
    }

    void tick(NpcObservations observations) {
        tickSurvey(observations);
        if (!writable || currentJob() == null) {
            return;
        }
        for (var entry : sessions.entrySet()) {
            Session session = entry.getValue();
            if (!currentJob().equals(session.active)) {
                continue;
            }
            ServerPlayer player = level.getServer().getPlayerList().getPlayer(entry.getKey());
            if (!permitted(player)) {
                continue;
            }
            notifyJob(player, session);
            if (session.watch == null || observations == null || !runtimeOnline()
                    || session.request != null || session.draft != null) {
                continue;
            }
            try {
                VisualWatch watch = session.watch;
                String event = construction.visualEvent(session.active, watch.checkpoint, watch.failure, watch.finalReview);
                if (event != null) {
                    session.watch = watch.observed(event);
                    persist();
                    queue(player, session, "", false, false, event);
                    tell(player, event.equals("checkpoint") ? "已暂停在施工检查点。正在获取 NPC 观测。"
                            : "正在复查施工现场。");
                }
            } catch (Wire.Problem problem) {
                ForgeBridge.LOGGER.warn("Could not record the visual checkpoint: {}", problem.code);
            }
            return;
        }
    }

    private void notifyJob(ServerPlayer player, Session session) {
        JsonObject job = ownedJob(session);
        if (job == null) {
            return;
        }
        String state = job.get("state").getAsString();
        if (!state.equals("paused") || !job.has("reason")) {
            session.notifiedProblem = null;
            return;
        }
        if (taskBrain && runtimeOnline() && construction.brainControlling()) {
            return;
        }
        String reason = job.get("reason").getAsString();
        if (SILENT_PAUSE_REASONS.contains(reason)) {
            return;
        }
        JsonObject task = construction.taskContext();
        String category = blockerCategory(job, task);
        String notice = blockerProblemKey(session.active, job, task);
        if (notice.equals(session.notifiedProblem)) {
            return;
        }
        if ("supply_shortage".equals(category)) {
            if (site.survival() && runtimeOnline() && session.request == null) {
                reportMaterials(player, session);
            } else {
                JsonObject stock = site.survival() ? supplyContext(session, player.getUUID()) : null;
                tell(player, formatSupplyFallbackMessage(job, task, stock, reason));
                List<ChatActionButton> buttons = fallbackBlockerButtons(session.active, category, hasDeferrableShortage(stock));
                if (!buttons.isEmpty()) {
                    renderActionButtons(player, buttons);
                }
            }
        } else {
            tell(player, formatBlockerFallbackMessage(job, task, reason, category));
            List<ChatActionButton> buttons = fallbackBlockerButtons(session.active, category, false);
            if (!buttons.isEmpty()) {
                renderActionButtons(player, buttons);
            }
        }
        session.notifiedProblem = notice;
    }

    private String currentBlockerProblemKey(Session session, JsonObject job) {
        JsonObject task = job != null ? construction.taskContext() : null;
        return blockerProblemKey(session.active, job, task);
    }

    static String blockerProblemKey(UUID activeId, JsonObject job) {
        return Logic.blockerProblemKey(activeId, job, null);
    }

    static String blockerProblemKey(UUID activeId, JsonObject job, JsonObject task) {
        return Logic.blockerProblemKey(activeId, job, task);
    }

    static String stepAnchor(JsonObject job, JsonObject task) {
        return Logic.stepAnchor(job, task);
    }

    static String blockerCategory(String reason) {
        return Logic.blockerCategory(reason);
    }

    static String blockerCategory(JsonObject job, JsonObject task) {
        return Logic.blockerCategory(job, task);
    }

    static String formatBlockerFallbackMessage(JsonObject job, JsonObject task, String reason, String category) {
        return Logic.formatBlockerFallbackMessage(job, task, reason, category);
    }

    static String formatSupplyFallbackMessage(JsonObject job, JsonObject task, JsonObject stock, String reason) {
        String prefix = Logic.formatJobProgressPrefix(job, task);
        String shortages = stock != null && stock.has("requirements") ? Warehouse.shortages(stock) : "";
        boolean hasShortage = !shortages.isEmpty() && !shortages.equals("附近材料够用。");
        return switch (reason == null ? "" : reason) {
            case "warehouse_unreachable" -> prefix + "通往供料箱的路线受阻。"
                    + (hasShortage ? shortages : "请清理供料箱周边通道或将材料移至近处箱子后重扫。");
            case "workstation_unreachable", "workshop_inventory" -> prefix + "附近合成/烧炼工位暂不可达或背包已满。"
                    + (hasShortage ? shortages : "请留出工位周边站位空间后继续。");
            case "out_of_tool" -> prefix + (hasShortage ? shortages : "当前拆改或清障工序缺少可用工具，补充工具入箱后即可继续。");
            case "scaffold_material" -> prefix + (hasShortage ? shortages : "高处施工缺少临时脚手架泥土，补入供料箱后即可继续。");
            case "material_preparation_timeout" -> prefix + "备料超时暂停。" + (hasShortage ? shortages : "请检查供料箱库存后点击继续。");
            default -> prefix + (hasShortage ? shortages : "当前工序材料已就绪或无需额外补料。");
        };
    }

    private static boolean hasDeferrableShortage(JsonObject stock) {
        return Logic.hasDeferrableShortage(stock);
    }

    private static List<ChatActionButton> fallbackSupplyButtons(UUID activeId, JsonObject stock) {
        if (stock == null || !stock.has("requirements") || !Warehouse.missing(stock)) {
            return List.of();
        }
        List<ChatActionButton> buttons = new ArrayList<>();
        String target = activeId == null ? null : activeId.toString();
        if (hasDeferrableShortage(stock) && target != null) {
            buttons.add(new ChatActionButton(
                    ChatActionKind.SKIP_SHORTAGE_FURNISHING, "跳过缺料软装继续", target,
                    Map.of(), "primary", "先推进主体与封顶，缺料软装后置"
            ));
        }
        buttons.add(new ChatActionButton(
                ChatActionKind.RESCAN_SUPPLY, "补料后重扫箱子", null,
                Map.of(), buttons.isEmpty() ? "primary" : "secondary", "补齐材料后重新盘点供料箱"
        ));
        return buttons;
    }

    static List<ChatActionButton> fallbackBlockerButtons(UUID activeId, String category, boolean deferrableShortage) {
        return Logic.fallbackBlockerButtons(activeId, category, deferrableShortage);
    }

    private void tickSurvey(NpcObservations observations) {
        if (survey == null) {
            return;
        }
        long now = System.currentTimeMillis();
        for (var entry : sessions.entrySet()) {
            Request request = entry.getValue().request;
            if (request != null && survey.matches(request.id, entry.getKey()) && request.stagedReport == null
                    && !request.expired(now) && Objects.equals(request.siteJob, currentJob())) {
                ServerPlayer player = level.getServer().getPlayerList().getPlayer(entry.getKey());
                if (permitted(player) && runtimeOnline()) {
                    survey.tick(player, observations);
                    return;
                }
            }
        }
        stopSurvey();
    }

    void stopSurvey() {
        if (survey != null) {
            survey.stop();
            survey = null;
        }
    }

    void closePreviews() {
        for (UUID owner : sessions.keySet()) {
            ServerPlayer player = level.getServer().getPlayerList().getPlayer(owner);
            if (player != null && player.serverLevel() == level) {
                GhostPreview.clear(player);
            }
        }
    }

    JsonObject stage(JsonObject body, NpcObservations observations) {
        Pending pending = requireRequest(body);
        Session session = pending.session;
        Request request = pending.request;
        String mode = Wire.string(body.get("mode"), "mode");
        if (request.readOnlySide && !mode.equals("review")) {
            throw Wire.conflict("read_only_request", "当前正在生成主方案，请等预览完成后再提交修改。");
        }
        if (request.input.has("feedback") && (!mode.equals("revise")
                || request.input.get("feedback").getAsString().equals("final"))) {
            throw Wire.conflict("visual_revision_only", "施工观测只能提出当前版本的修改。");
        }
        if (mode.equals("review")) {
            if (session.draft == null || (session.draft.terrain() && session.draft.terrainHash == null)) {
                throw Wire.conflict("no_draft", "没有待审阅的设计。");
            }
            if (session.draft.terrain() && !site.worldCopy()) {
                throw Wire.conflict("terrain_review_required", "地形蓝图需要使用已完成 Blender 自检的候选流程。");
            }
            JsonObject report = inspect(session.draft, true, pending.player.getUUID());
            if (session.draft.terrain()
                    && (!Objects.equals(session.draft.terrainHash, report.get("terrain_sha256").getAsString())
                            || !Objects.equals(session.draft.manifestHash, previewManifest(session.draft.id())))) {
                throw Wire.conflict("terrain_review_stale", "现场或最终蓝图已变化，请重新生成预览并核对。");
            }
            request.stagedReport = report;
            return report;
        }
        JsonObject planObj = body.has("plan") && body.get("plan").isJsonObject() ? body.getAsJsonObject("plan") : null;
        boolean terrainPayload = request.input.has("terrain_design")
                || mode.equals("check")
                || body.has("design_review")
                || (planObj != null && planObj.has("terrain"));
        if (terrainPayload) {
            if (!site.worldCopy()) {
                throw Wire.conflict("terrain_review_required", "地形蓝图需要使用已完成 Blender 自检的候选流程。");
            }
            if (!request.input.has("terrain_design")) {
                String inferred = mode.equals("revise")
                        || (session.draft != null && session.draft.terrain())
                        || (ownedJob(session) != null && construction.terrainJob())
                        ? "revise" : "new";
                pauseOwnedRunningJobForDesign(pending.player, session, request, inferred.equals("revise"));
                request.input.addProperty("terrain_design", inferred);
                request.expires = Long.MAX_VALUE;
            }
            return stageTerrain(body, pending, mode);
        }
        if (!mode.equals("new") && !mode.equals("revise")) {
            throw Wire.invalid("Only new, revise and review may stage a design");
        }
        JsonObject plan = Wire.object(body.get("plan"), "plan");
        if (plan.has("terrain")) {
            throw Wire.conflict("terrain_review_required", "地形蓝图需要使用已完成 Blender 自检的候选流程。");
        }
        if (request.stagedReport != null) {
            if (session.draft == null || !session.draft.plan.equals(plan)) {
                throw Wire.conflict("request_already_staged", "本条需求已有候选。");
            }
            return request.stagedReport;
        }

        UUID base = null;
        if (mode.equals("revise")) {
            if (session.draft != null) {
                JsonObject previous = session.draft.plan;
                if (!previous.get("building_id").equals(plan.get("building_id"))
                        || Wire.integer(plan.get("building_version"), "building_version")
                        <= previous.get("building_version").getAsInt()) {
                    throw Wire.conflict("stale_version", "修改必须推进同一建筑的版本。");
                }
                if (session.draft.surveyed && (!previous.get("origin").equals(plan.get("origin"))
                        || !previous.get("rotation").equals(plan.get("rotation")))) {
                    throw Wire.conflict("placement_scope", "修改候选时须沿用已审阅的原点和朝向。");
                }
                base = session.draft.base;
            } else if (request.input.has("job")) {
                base = session.active;
            } else {
                throw Wire.conflict("no_draft", "没有可修改的设计。");
            }
        }
        boolean surveyed = request.input.has("survey")
                || mode.equals("revise") && session.draft != null && session.draft.surveyed;
        if (request.input.has("survey") || request.input.has("feedback")) {
            if (survey == null || !survey.matches(request.id, pending.player.getUUID())) {
                throw Wire.conflict("survey_frame_stale", "没有此需求的新鲜配对观察。");
            }
            survey.requireFresh(observations, this);
        }
        String visualGoal = base != null && session.watch != null ? session.watch.goal : null;
        if (mode.equals("revise") && session.draft != null) {
            visualGoal = session.draft.visualGoal;
        }
        if (request.input.has("watch_build")) {
            visualGoal = request.input.get("message").getAsString();
        }
        boolean autonomous = base == null && request.input.has("worksite");
        Draft next = new Draft(plan.deepCopy(), base, surveyed, visualGoal, autonomous, null, null);
        if (base == null) {
            construction.inspectInitial(plan, pending.player.getUUID(), surveyed, autonomous);
        } else {
            construction.validateRevision(base, plan);
        }

        if (session.draft != null && session.draft.base != null) {
            discardRevision(session.draft);
        }
        GhostPreview.clear(pending.player);
        session.draft = next;
        session.reviewing = false;
        persist();
        JsonObject report = inspect(next, true, pending.player.getUUID());
        request.stagedReport = report;
        return report;
    }

    private JsonObject stageTerrain(JsonObject body, Pending pending, String mode) {
        Session session = pending.session;
        Request request = pending.request;
        if (!Set.of("check", "new", "revise").contains(mode)) {
            throw Wire.invalid("Terrain candidate operation does not match the player request");
        }
        boolean check = mode.equals("check");
        JsonObject plan = Wire.object(body.get("plan"), "plan");
        if (!plan.has("terrain")) {
            throw Wire.invalid("A terrain candidate needs explicit terrain data");
        }
        String operation = request.input.get("terrain_design").getAsString();
        if (request.explicitTerrainMode) {
            if (!check && !mode.equals(operation)) {
                throw Wire.invalid("Terrain candidate operation does not match the player request");
            }
        } else {
            if (check && "revise".equals(operation) && session.draft != null && session.draft.base == null
                    && ownedJob(session) == null && plan.has("building_id")
                    && !session.draft.plan.get("building_id").equals(plan.get("building_id"))) {
                operation = "new";
                request.input.addProperty("terrain_design", "new");
            } else if (!check && !mode.equals(operation)) {
                operation = mode;
                request.input.addProperty("terrain_design", mode);
                pauseOwnedRunningJobForDesign(pending.player, session, request, "revise".equals(mode));
            }
        }
        if (request.stagedReport != null) {
            if (!check && session.draft != null && session.draft.plan.equals(plan)) {
                return request.stagedReport;
            }
            throw Wire.conflict("request_already_staged", "本条需求已有已审阅的最终候选。");
        }
        UUID base = null;
        if (operation.equals("revise")) {
            JsonObject prior;
            if (session.draft != null && session.draft.terrain()) {
                prior = session.draft.plan;
                base = session.draft.base;
            } else if (session.active != null && session.active.equals(currentJob()) && construction.terrainJob()
                    && request.input.has("job")) {
                base = session.active;
                prior = request.input.getAsJsonObject("job");
            } else {
                throw Wire.conflict("no_draft", "没有可修改的地形候选。");
            }
            for (String key : List.of("building_id", "origin", "rotation")) {
                if (!prior.get(key).equals(plan.get(key))) {
                    throw Wire.conflict("placement_scope", "局部改图须沿用已有建筑的原点和朝向。");
                }
            }
            if (Wire.integer(plan.get("building_version"), "building_version") <= prior.get("building_version").getAsInt()) {
                throw Wire.conflict("stale_version", "改图必须推进当前版本。");
            }
        }
        boolean autonomous = construction.autonomousAvailable();
        UUID owner = pending.player.getUUID();
        JsonObject report = base == null ? construction.inspectInitial(plan, owner, true, autonomous)
                : construction.inspectTerrainRevision(base, plan, owner);
        if (check) {
            request.checkCount++;
            return report;
        }
        JsonObject proof = Wire.object(body.get("design_review"), "design_review");
        String terrainHash = report.get("terrain_sha256").getAsString();
        String manifestHash = Wire.string(proof.get("manifest_sha256"), "design_review.manifest_sha256");
        if (!Wire.sha256(plan).equals(Wire.string(proof.get("plan_sha256"), "design_review.plan_sha256"))
                || !terrainHash.equals(Wire.string(proof.get("terrain_sha256"), "design_review.terrain_sha256"))
                || !manifestHash.matches("[a-f0-9]{64}")
                || !manifestHash.equals(previewManifest(BuildPlan.id(plan, "plan_id")))
                || report.getAsJsonObject("counts").get("conflict").getAsInt() != 0) {
            throw Wire.conflict("terrain_review_stale", "现场或最终蓝图已变化，请重新生成预览并核对。");
        }
        if (session.draft != null) discardRevision(session.draft);
        GhostPreview.clear(pending.player);
        if (base != null) report = construction.propose(base, plan, owner);
        session.draft = new Draft(plan.deepCopy(), base, true, null, autonomous, terrainHash, manifestHash);
        session.reviewing = false;
        request.stagedReport = report;
        stopSurvey();
        persist();
        return report;
    }

    JsonObject pauseRequest(JsonObject body) {
        Pending pending = requireRequest(body);
        if (pending.request.readOnlySide) {
            throw Wire.conflict("read_only_request", "请使用暂停命令或等待主方案生成完成。");
        }
        JsonObject job = ownedJob(pending.session);
        if (job == null) {
            throw Wire.conflict("no_job", "当前没有你的施工任务。");
        }
        String state = job.get("state").getAsString();
        if (state.equals("running") || state.equals("paused")) {
            construction.control("pause", pending.session.active);
        } else {
            throw Wire.conflict("job_finished", "这项施工已经结束。");
        }
        return ok();
    }

    JsonObject answer(JsonObject body, NpcObservations observations) {
        Pending pending = requireRequest(body);
        Session session = pending.session;
        Request request = pending.request;
        ServerPlayer player = pending.player;
        ChatActionEnvelope envelope = null;
        if (body.has("envelope") && !body.get("envelope").isJsonNull()) {
            try {
                envelope = ChatActionEnvelope.fromJson(Wire.object(body.get("envelope"), "envelope"));
            } catch (IllegalArgumentException badEnvelope) {
                throw Wire.invalid(badEnvelope.getMessage());
            }
        }
        String message = body.has("message") && !body.get("message").isJsonNull()
                ? Wire.string(body.get("message"), "message").strip()
                : envelope != null ? envelope.replyText() : "";
        if (message.isEmpty() || message.length() > 600 || message.chars().anyMatch(Character::isISOControl)) {
            throw Wire.invalid("Reply must be 1–600 printable characters");
        }
        List<String> materialLines = new ArrayList<>();
        if (body.has("material_lines")) {
            var rows = Wire.array(body.get("material_lines"), "material_lines");
            if (rows.size() > 16) {
                throw Wire.invalid("Too many material lines");
            }
            for (var row : rows) {
                String line = Wire.string(row, "material_line");
                if (line.isBlank() || line.length() > 300 || line.chars().anyMatch(Character::isISOControl)) {
                    throw Wire.invalid("Invalid material line");
                }
                materialLines.add(line);
            }
        } else if (envelope != null) {
            materialLines.addAll(envelope.materialLines());
        }
        List<ChatActionButton> customButtons = new ArrayList<>();
        if (body.has("chat_actions") && !body.get("chat_actions").isJsonNull()) {
            var rows = Wire.array(body.get("chat_actions"), "chat_actions");
            if (rows.size() > 8) {
                throw Wire.invalid("Too many chat actions");
            }
            for (var row : rows) {
                try {
                    customButtons.add(ChatActionButton.fromJson(Wire.object(row, "chat_action")));
                } catch (IllegalArgumentException badButton) {
                    throw Wire.invalid(badButton.getMessage());
                }
            }
        } else if (envelope != null) {
            customButtons.addAll(envelope.buttons());
        }
        if (body.has("visual_answer")) {
            if (request.readOnlySide || !request.input.has("feedback")
                    || survey == null || !survey.matches(request.id, player.getUUID())) {
                throw Wire.conflict("survey_frame_stale", "本次视觉回复需要新鲜的配对观测。");
            }
            survey.requireFresh(observations, this);
            if (request.input.get("feedback").getAsString().equals("final")) {
                boolean passed = Boolean.TRUE.equals(construction.verifiedFinishedSite(request.siteJob));
                message = "完工复查。" + (passed ? "Forge 逐格核验已通过。 " : "Forge 未确认逐格一致。 ") + message;
            }
        }
        boolean isReview = body.has("review") && body.get("review").getAsBoolean();
        if (isReview) {
            if (request.stagedReport == null || session.draft == null
                    || !session.draft.id().equals(BuildPlan.id(request.stagedReport.getAsJsonObject("new_version"), "plan_id"))
                    || session.draft.terrain() && (session.draft.terrainHash == null || session.draft.manifestHash == null)) {
                throw Wire.conflict("no_draft", "这条请求没有已暂存的设计。");
            }
            session.reviewing = true;
            session.reviewStarted = BuildPerformance.clock();
            persist();
            tell(player, message);
            for (String line : materialLines) {
                tell(player, line);
            }
            if (session.draft.autonomous && request.input.has("worksite")) {
                stopSurvey();
                try {
                    decide(player, session, session.draft.id(), true, true);
                    return ok();
                } catch (Wire.Problem problem) {
                    tell(player, problem.getMessage());
                }
            }
            GhostPreview.show(player, request.stagedReport);
            if (!customButtons.isEmpty()) {
                renderActionButtons(player, customButtons);
            } else {
                UUID id = session.draft.id();
                tell(player, Component.literal("回复「建吧」或 ")
                        .append(button("批准", "approve " + id)).append("  ").append(button("拒绝", "reject " + id)));
            }
            if (!request.pendingNotes.isEmpty()) {
                tell(player, "刚才记下了你的补充想法：「" + String.join("；", request.pendingNotes)
                        + "」；如需继续调整可直接告诉我。");
            }
        } else {
            tell(player, message);
            for (String line : materialLines) {
                tell(player, line);
            }
            if (body.has("control")) {
                String control = Wire.string(body.get("control"), "control");
                if (ownedJob(session) != null && (control.equals("resume") || control.equals("cancel"))) {
                    tell(player, button(control.equals("resume") ? "继续当前施工" : "取消当前施工",
                            control + " " + session.active));
                }
            } else if (!request.readOnlySide) {
                restorePausedForDesignJob(player, session, request);
            }
            if (!customButtons.isEmpty()) {
                renderActionButtons(player, customButtons);
            }
        }
        clearCompletedRequest(session, request);
        return ok();
    }

    private static void clearCompletedRequest(Session session, Request completed) {
        if (session.sideRequest != null && session.sideRequest.id.equals(completed.id)) {
            session.sideRequest = null;
        } else if (session.request != null && session.request.id.equals(completed.id)) {
            session.request = null;
        }
    }

    private static void renderActionButtons(ServerPlayer player, List<ChatActionButton> buttons) {
        MutableComponent row = Component.empty();
        for (int i = 0; i < buttons.size(); i++) {
            if (i > 0) {
                row.append("  ");
            }
            ChatActionButton spec = buttons.get(i);
            var color = switch (spec.style()) {
                case "danger" -> net.minecraft.ChatFormatting.RED;
                case "muted" -> net.minecraft.ChatFormatting.GRAY;
                case "secondary" -> net.minecraft.ChatFormatting.AQUA;
                default -> net.minecraft.ChatFormatting.GREEN;
            };
            MutableComponent btn = Component.literal("[" + spec.label() + "]")
                    .withStyle(style -> {
                        var updated = style.withColor(color).withUnderlined(true)
                                .withClickEvent(new ClickEvent(ClickEvent.Action.RUN_COMMAND, spec.toArchitectCommand()));
                        if (spec.hoverText() != null) {
                            updated = updated.withHoverEvent(
                                    new HoverEvent(HoverEvent.Action.SHOW_TEXT, Component.literal(spec.hoverText())));
                        }
                        return updated;
                    });
            row.append(btn);
        }
        tell(player, row);
    }

    JsonObject preview(JsonObject body) {
        UUID owner = BuildPlan.id(body, "player_id");
        UUID id = BuildPlan.id(body, "plan_id");
        Session session = sessions.get(owner);
        ServerPlayer player = level.getServer().getPlayerList().getPlayer(owner);
        if (session != null && permitted(player)
                && (id.equals(session.active) || session.draft != null && id.equals(session.draft.id())
                        && (!session.draft.terrain() || session.reviewing))) {
            if (body.has("project")) {
                JsonObject project = Wire.object(body.get("project"), "project");
                var links = new GhostPreview.ProjectLinks(Wire.string(project.get("name"), "project.name"),
                        Wire.string(project.get("image"), "project.image"), Wire.string(project.get("scene"), "project.scene"));
                if (!GhostPreview.sendLinks(player, links)) {
                    tell(player, "Blender 工程已归档 previews/" + links.name() + "/");
                }
            } else if (session.draft != null && session.draft.terrain() && id.equals(session.draft.id())) {
                Path folder = previewFolder(id);
                if (Files.isRegularFile(folder.resolve("proposed.png"))) {
                    var links = Component.literal("Blender 最终预览  ").append(fileLink(folder.resolve("proposed.png"), "正面"))
                            .append("  ").append(fileLink(folder.resolve("proposed-rear.png"), "背面"));
                    if (Files.isRegularFile(folder.resolve("proposed-interior.png"))) {
                        links.append("  ").append(fileLink(folder.resolve("proposed-interior.png"), "剖面"));
                    }
                    tell(player, links.append("  ").append(fileLink(folder.resolve("revision-review.blend"), "Blender 工程")));
                }
            } else {
                Path proposed = previewFolder(id).resolve("proposed.png");
                if (Files.isRegularFile(proposed)) {
                    tell(player, Component.literal("预览图已生成 ").append(fileLink(proposed, "打开图片")));
                }
            }
        }
        return ok();
    }

    private static Path previewFolder(UUID id) {
        return FMLPaths.GAMEDIR.get().resolve("architect-previews").resolve(id.toString()).toAbsolutePath();
    }

    private static MutableComponent fileLink(Path file, String label) {
        return Component.literal("[" + label + "]").withStyle(style -> style.withUnderlined(true)
                .withClickEvent(new ClickEvent(ClickEvent.Action.OPEN_FILE, file.toString())));
    }

    private static String previewManifest(UUID id) {
        Path folder = previewFolder(id);
        Path manifest = folder.resolve("preview-manifest.json");
        try {
            if (!Files.isRegularFile(manifest) || Files.size(manifest) > 8192) return "";
            byte[] bytes = Files.readAllBytes(manifest);
            JsonObject proof = Wire.object(JsonParser.parseString(new String(bytes, StandardCharsets.UTF_8)), "preview manifest");
            JsonObject checksums = Wire.object(proof.get("files"), "preview manifest files");
            String manifestMode = proof.has("render_mode") && proof.get("render_mode").isJsonPrimitive()
                    ? proof.get("render_mode").getAsString() : "";
            boolean jvmSkip = "skip".equalsIgnoreCase(System.getenv("MC_AI_BUILDER_RENDER_MODE"))
                    || "skip".equalsIgnoreCase(System.getProperty("mc_ai_builder.render_mode"));
            boolean renderSkipped = jvmSkip && !"blender".equalsIgnoreCase(manifestMode);
            var names = new ArrayList<>(List.of("materials.json", "reflection.json"));
            if (!renderSkipped) {
                names.addAll(List.of("proposed.png", "proposed-rear.png", "revision-review.blend"));
            }
            for (String existingKey : checksums.keySet()) {
                if (!names.contains(existingKey)) {
                    names.add(existingKey);
                }
            }
            for (String name : names) {
                if (name.contains("/") || name.contains("\\") || name.contains("..")) return "";
                String expected = Wire.string(checksums.get(name), "preview checksum");
                if (!expected.equals(previewDigest(folder.resolve(name)))) return "";
            }
            if (!Wire.string(proof.get("building_sha256"), "building checksum")
                    .equals(previewDigest(folder.resolve("building.json")))) return "";
            return HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(bytes));
        } catch (IOException | NoSuchAlgorithmException | JsonParseException | Wire.Problem unavailable) {
            return "";
        }
    }

    private static String previewDigest(Path path) throws IOException, NoSuchAlgorithmException {
        if (!Files.isRegularFile(path) || Files.size(path) > 32L * 1024 * 1024) return "";
        var hash = MessageDigest.getInstance("SHA-256");
        byte[] buffer = new byte[16384];
        try (var stream = Files.newInputStream(path)) {
            for (int n; (n = stream.read(buffer)) != -1;) hash.update(buffer, 0, n);
        }
        return HexFormat.of().formatHex(hash.digest());
    }

    private void decide(ServerPlayer player, Session session, UUID id, boolean approve, boolean delegated) {
        if (!approve && session.draft != null && session.draft.terrain() && session.draft.id().equals(id)) {
            discardTerrainRequest(player, session);
            return;
        }
        if (!session.reviewing || session.draft == null || !session.draft.id().equals(id)) {
            throw Wire.conflict("stale_approval", "请先审阅当前方案，再回复「建吧」或点击批准。");
        }
        Draft draft = session.draft;
        Request prevRequest = session.request;
        if (approve) {
            JsonObject live = inspect(draft, false, player.getUUID());
            if (draft.terrain() && (!Objects.equals(draft.terrainHash, live.get("terrain_sha256").getAsString())
                    || !Objects.equals(draft.manifestHash, previewManifest(draft.id())))) {
                session.reviewing = false;
                persist();
                GhostPreview.clear(player);
                throw Wire.conflict("terrain_review_stale", "现场已经变化。请对当前候选重新提出修改，再审阅新预览。");
            }
            if (live.getAsJsonObject("counts").get("conflict").getAsInt() != 0) {
                throw Wire.conflict("change_conflicts", "方案会碰到保护资产。请让我换个位置或调整布局。");
            }
            if (draft.base == null) {
                construction.submit(draft.plan, player.getUUID(), draft.surveyed, draft.autonomous);
            } else {
                construction.approve(draft.id(), player.getUUID());
            }
            construction.recordApprovalWait(session.reviewStarted);
            session.watch = draft.visualGoal == null ? null : new VisualWatch(draft.visualGoal,
                    draft.base != null && session.watch != null && session.watch.checkpoint);
            session.active = draft.id();
            if (taskBrain && runtimeOnline()) {
                construction.requestBrain(draft.base == null ? "approved" : "revision_approved");
            }
            session.notifiedProblem = null;
        } else {
            discardRevision(draft);
        }
        stopSurvey();
        GhostPreview.clear(player);
        session.reviewing = false;
        session.draft = null;
        session.request = null;
        if (!approve) {
            restorePausedForDesignJob(player, session, prevRequest);
        }
        persist();
        ForgeBridge.LOGGER.info("architect_decision player={} candidate={} approved={}", player.getUUID(), draft.id(), approve);
        if (delegated) {
            ForgeBridge.LOGGER.info("worksite_delegated scope={} candidate={}", site.scope(), draft.id());
        }
        tell(player, approve ? (delegated ? "已按工作区许可接下 V" : "已批准 V")
                + draft.plan.get("building_version").getAsInt()
                + (phase(session, false).equals("SUPPLY_CHECK") ? "。我先核对材料。" : "。我来开工。")
                : "已放下这份方案。你可以让我重新设计，或继续之前的项目。");
    }

    private void control(ServerPlayer player, Session session, UUID id, String action) {
        if (id == null || !id.equals(session.active) || !id.equals(currentJob())) {
            throw Wire.conflict("architect_job_scope", "这个任务不属于你的当前会话。");
        }
        if (action.equals("resume") && session.draft != null) {
            throw Wire.conflict("change_pending", "请先批准或拒绝待审阅设计。");
        }
        stopSurvey();
        if (action.equals("resume")) {
            session.notifiedProblem = null;
        }
        construction.control(action, id, player.getUUID());
        session.request = null;
        session.sideRequest = null;
        if (action.equals("resume") && taskBrain && runtimeOnline() && construction.terrainJob()) {
            construction.requestBrain("resumed");
        }
        if (action.equals("cancel")) {
            GhostPreview.clear(player);
            session.draft = null;
            session.reviewing = false;
            session.notifiedProblem = null;
            persist();
        }
        tell(player, switch (action) {
            case "pause" -> "已暂停当前施工。";
            case "resume" -> "已继续施工。";
            default -> "已取消当前施工。";
        });
    }

    private JsonObject inspect(Draft draft, boolean stageIfMissing, UUID owner) {
        if (draft.base == null) {
            return construction.inspectInitial(draft.plan, owner, draft.surveyed, draft.autonomous);
        }
        if (!draft.base.equals(currentJob())) {
            throw Wire.conflict("architect_job_scope", "基础施工任务已经变化。");
        }
        JsonObject change = construction.change();
        if (!change.get("pending").getAsBoolean() && stageIfMissing) {
            return construction.propose(draft.base, draft.plan, owner);
        }
        if (!change.get("pending").getAsBoolean() || !draft.id().equals(BuildPlan.id(change, "change_id"))) {
            throw Wire.conflict("change_not_found", "此候选已被替换或结束。");
        }
        return change;
    }

    private void discardRevision(Draft draft) {
        if (draft.base != null) {
            JsonObject change = construction.change();
            if (change.get("pending").getAsBoolean() && draft.id().equals(BuildPlan.id(change, "change_id"))) {
                construction.reject(draft.id());
            }
        }
    }

    private Pending requireRequest(JsonObject body) {
        UUID id = BuildPlan.id(body, "request_id");
        long now = System.currentTimeMillis();
        for (var entry : sessions.entrySet()) {
            Session session = entry.getValue();
            Request matched = null;
            if (session.request != null && id.equals(session.request.id) && !session.request.expired(now)) {
                matched = session.request;
            } else if (session.sideRequest != null && id.equals(session.sideRequest.id) && !session.sideRequest.expired(now)) {
                matched = session.sideRequest;
            }
            if (matched == null) {
                continue;
            }
            ServerPlayer player = level.getServer().getPlayerList().getPlayer(entry.getKey());
            requirePlayer(player);
            if (!Objects.equals(matched.siteJob, currentJob())) {
                throw Wire.conflict("architect_job_scope", "施工任务已变化，请重新提出需求。");
            }
            return new Pending(player, session, matched);
        }
        throw Wire.conflict("stale_request", "该需求已完成、过期或被后续需求取代。");
    }

    boolean permitted(ServerPlayer player) {
        return player != null && !(player instanceof FakePlayer)
                && site.architect().players().contains(player.getUUID())
                && player.serverLevel() == level && site.area().contains(player.blockPosition());
    }

    void requirePlayer(ServerPlayer player) {
        if (!permitted(player)) {
            throw new Wire.Problem(403, "architect_forbidden", "需要由授权玩家在批准施工区内操作。");
        }
        if (!writable) {
            throw new Wire.Problem(503, "architect_journal_unavailable", "建筑师记录暂不可用。");
        }
    }

    private JsonObject worldContext(ServerPlayer player, boolean surveyed) {
        BlockPos position = player.blockPosition();
        Direction facing = player.getDirection();
        BlockHitResult hit = level.clip(new ClipContext(player.getEyePosition(),
                player.getEyePosition().add(player.getLookAngle().scale(8)), ClipContext.Block.OUTLINE,
                ClipContext.Fluid.NONE, player));
        BlockPos suggested = hit.getBlockPos().above();
        if (hit.getType() != HitResult.Type.BLOCK || hit.getDirection() != Direction.UP || !site.canBuildAt(suggested)) {
            suggested = position.relative(facing, 4);
        }
        if (site.worldCopy() && (surveyed || !site.canBuildAt(suggested))) {
            suggested = site.origin();
            if (surveyed) {
                facing = site.rotation().rotate(Direction.NORTH);
            }
        }
        if (!site.canBuildAt(suggested)) {
            suggested = site.canBuildAt(position) ? position : site.spawn().relative(facing, 2);
        }
        JsonObject out = new JsonObject();
        out.addProperty("dimension", level.dimension().location().toString());
        out.addProperty("facing", facing.getName());
        if (site.worldCopy()) {
            out.addProperty("site_authorization", site.scope().toString());
            out.addProperty("site_rotation", site.rotation().ordinal() * 90);
            out.add("site_origin", Wire.position(site.origin()));
        }
        out.add("position", Wire.position(position));
        if (hit.getType() == HitResult.Type.BLOCK && site.area().contains(hit.getBlockPos())) {
            JsonObject gaze = new JsonObject();
            gaze.add("position", Wire.position(hit.getBlockPos()));
            gaze.addProperty("face", hit.getDirection().getName());
            out.add("gaze", gaze);
        }
        out.add("suggested_origin", Wire.position(site.canBuildAt(suggested) ? suggested : position));
        out.add("approved_area", site.area().json());
        Map<String, Integer> terrain = new TreeMap<>();
        for (int dx = -2; dx <= 2; dx++) {
            for (int dz = -2; dz <= 2; dz++) {
                BlockPos foot = suggested.offset(dx, 0, dz);
                if (site.area().contains(foot) && level.hasChunkAt(foot)) {
                    String surface = Wire.state(level.getBlockState(foot.below())).get("id").getAsString();
                    terrain.merge(surface, 1, Integer::sum);
                }
            }
        }
        JsonObject layout = new JsonObject();
        terrain.forEach(layout::addProperty);
        out.add("ground_near_anchor", layout);
        out.add("sites", construction.scoutSites(suggested, position));
        return out;
    }

    private JsonObject currentJobState() {
        return construction.jobStatus();
    }

    private UUID currentJob() {
        return construction.currentJobId();
    }

    private JsonObject ownedJob(Session session) {
        JsonObject job = currentJobState();
        return job != null && BuildPlan.id(job, "job_id").equals(session.active) ? job : null;
    }

    private void restore(JsonObject saved) {
        if (saved == null) {
            return;
        }
        for (var entry : Wire.object(saved.get("players"), "players").entrySet()) {
            UUID owner = parseUuid(entry.getKey());
            if (!site.architect().players().contains(owner)) {
                continue;
            }
            Session session = new Session();
            JsonObject data = Wire.object(entry.getValue(), "session");
            if (data.has("active")) {
                session.active = BuildPlan.id(data, "active");
            }
            if (data.has("warehouse_center")) {
                session.warehouseCenter = Wire.position(data.get("warehouse_center"), "warehouse_center");
            }
            if (data.has("visual_watch") && session.active != null) {
                JsonObject watch = Wire.object(data.get("visual_watch"), "visual_watch");
                session.watch = new VisualWatch(Wire.string(watch.get("goal"), "visual goal"),
                        watch.get("checkpoint").getAsBoolean(), watch.get("failure").getAsBoolean(),
                        watch.get("final").getAsBoolean());
            }
            if (data.has("plan")) {
                JsonObject plan = Wire.object(data.get("plan"), "plan");
                boolean surveyed = data.has("surveyed") && data.get("surveyed").getAsBoolean();
                BuildPlan.read(plan, site, BuildPlan.palette(), surveyed || data.has("base"));
                String goal = data.has("visual_goal") ? Wire.string(data.get("visual_goal"), "visual goal") : null;
                boolean autonomous = data.has("autonomous") && data.get("autonomous").getAsBoolean();
                session.draft = new Draft(plan, data.has("base") ? BuildPlan.id(data, "base") : null,
                        surveyed, goal, autonomous, null, null);
                session.reviewing = data.has("reviewing") ? data.get("reviewing").getAsBoolean() : data.has("code");
                if (session.draft.terrain()) session.reviewing = false;
                if (session.draft.id().equals(currentJob())) {
                    session.active = session.draft.id();
                    session.draft = null;
                    session.reviewing = false;
                }
            }
            sessions.put(owner, session);
        }
    }

    private void persist() {
        JsonObject data = new JsonObject();
        JsonObject players = new JsonObject();
        for (var entry : sessions.entrySet()) {
            Session session = entry.getValue();
            JsonObject row = new JsonObject();
            if (session.active != null) {
                row.addProperty("active", session.active.toString());
            }
            if (session.warehouseCenter != null) {
                row.add("warehouse_center", Wire.position(session.warehouseCenter));
            }
            if (session.watch != null) {
                JsonObject watch = new JsonObject();
                watch.addProperty("goal", session.watch.goal);
                watch.addProperty("checkpoint", session.watch.checkpoint);
                watch.addProperty("failure", session.watch.failure);
                watch.addProperty("final", session.watch.finalReview);
                row.add("visual_watch", watch);
            }
            if (session.draft != null) {
                row.add("plan", session.draft.plan);
                if (session.draft.visualGoal != null) {
                    row.addProperty("visual_goal", session.draft.visualGoal);
                }
                if (session.draft.surveyed) {
                    row.addProperty("surveyed", true);
                }
                if (session.draft.autonomous) {
                    row.addProperty("autonomous", true);
                }
                if (session.draft.base != null) {
                    row.addProperty("base", session.draft.base.toString());
                }
            }
            if (session.reviewing) {
                row.addProperty("reviewing", true);
            }
            players.add(entry.getKey().toString(), row);
        }
        data.add("players", players);
        try {
            journal.write(data);
        } catch (IOException error) {
            writable = false;
            ForgeBridge.LOGGER.error("Could not save architect state", error);
            throw new Wire.Problem(503, "architect_journal_unavailable", "无法保存建筑师记录。");
        }
    }

    private static UUID parseUuid(String text) {
        try {
            UUID parsed = UUID.fromString(text);
            if (parsed.toString().equals(text)) {
                return parsed;
            }
        } catch (IllegalArgumentException ignored) {
            // The exact lowercase confirmation code is required.
        }
        throw Wire.invalid("需要聊天中给出的完整编号。");
    }

    private static MutableComponent button(String label, String command) {
        return Component.literal("[" + label + "]").withStyle(style -> style.withUnderlined(true)
                .withClickEvent(new ClickEvent(ClickEvent.Action.RUN_COMMAND, "/architect " + command)));
    }

    static void tell(ServerPlayer player, String message) {
        tell(player, Component.literal(message));
    }

    private static void tell(ServerPlayer player, Component message) {
        player.sendSystemMessage(Component.literal("[Architect] ")
                .append(Component.literal("MC Builder ").withStyle(net.minecraft.ChatFormatting.AQUA))
                .append(message));
    }

    private static JsonObject ok() {
        JsonObject result = new JsonObject();
        result.addProperty("ok", true);
        return result;
    }

    /** Pure zero-Minecraft helper class loadable by sub-5s offline Java tests without Brigadier/MC boot. */
    static final class Logic {
        static final Set<String> APPROVALS = Set.of("批准", "可以", "建吧", "同意", "开工", "approve", "go ahead");
        static final Set<String> REJECTIONS = Set.of("拒绝", "先别建", "不批准", "取消", "取消方案", "reject", "cancel");
        static final Set<String> RELOCATIONS = Set.of("换个地方", "换个位置", "换个施工点", "move it");
        static final Set<String> SILENT_PAUSE_REASONS = Set.of(
                "paused_by_request", "paused_for_design", "visual_checkpoint", "change_pending",
                "change_rejected", "restart_verification", "server_stopping"
        );
        static final Set<String> SUPPLY_SHORTAGE_REASONS = Set.of(
                "awaiting_materials", "warehouse_unreachable", "out_of_material", "out_of_tool",
                "scaffold_material", "workstation_unreachable", "workshop_inventory", "material_preparation_timeout"
        );
        static final Set<String> SITE_PROTECTION_REASONS = Set.of(
                "protected_facility", "protected_area", "outside_effect", "outside_worksite",
                "outside_approved_area", "terrain_effect_outside_scope", "hazardous_terrain",
                "unsafe_interaction", "terrain_clearance_changed"
        );
        static final Set<String> REACH_OR_STANCE_REASONS = Set.of(
                "no_reachable_placement_stance", "no_reachable_break_stance", "placement_stalled",
                "navigation_timeout", "planning_blocked", "planning_group_no_stance",
                "planning_stance_changed", "survey_unreachable", "waiting_for_space"
        );
        static final List<String> FURNISHING_HINTS = List.of(
                "bookshelf", "chair", "table", "bench", "stool", "desk", "shelf", "shelves", "counter",
                "cupboard", "drawer", "cabinet", "couch", "sofa", "bed", "carpet", "rug", "banner",
                "painting", "item_frame", "flower_pot", "potted_", "candle", "chandelier", "cushion",
                "curtain", "trophy", "statue", "lectern", "enchanting_table", "jukebox", "note_block",
                "bell", "armor_stand", "hanging_sign", "lantern", "torch"
        );
        static final Pattern IN_FLIGHT_CANCEL_RE = Pattern.compile(
                "(?is)^(?:算了|算了吧|别建了|别盖了|别弄了|先别弄了|不用了|不要了|停|停下|停一下|停止|中止|放弃"
                        + "|取消吧|取消设计|取消改图|stop|abort|never\\s*mind)[!！。？?\\s]*$"
        );
        static final Pattern IN_FLIGHT_SUPERSEDE_RE = Pattern.compile(
                "(?is).*(?:重来|重新(?:设计|规划|建|盖|造|做|生成)|推倒重来|取消重做"
                        + "|换(?:一)?(?:个|套|种)(?:方案|设计|建筑)"
                        + "|不要.+(?:改(?:成|建|盖|做)|换(?:成|建)|建|盖|造)"
                        + "|别建.+(?:改|换|建|盖)"
                        + "|start\\s*over|redesign|scrap.*(?:and\\s+)?build|instead\\s+build).*"
        );
        static final Pattern IN_FLIGHT_PROGRESS_EXACT_RE = Pattern.compile(
                "(?is)^(?:好了吗|快好了吗|好没|做好了吗|做完了吗|弄好了吗|搞定了吗|出图了吗|预览好了吗"
                        + "|在干嘛|你在干嘛|在干什么|你在干什么|在做什么|什么情况|进度|什么进度|施工进度|施工状态"
                        + "|现在什么状态|状态|建到哪了|建到哪里了|盖到哪了|完成多少步了?|还要多久|要多久|还得多久"
                        + "|在吗|还在吗|卡住了吗|status|progress|are\\s+you\\s+there|almost\\s+done|is\\s+it\\s+ready|how\\s+long)[!！。？?\\s]*$"
        );
        static final Pattern IN_FLIGHT_PROGRESS_SUB_RE = Pattern.compile(
                "(?is).*(?:好了吗|快好了吗|还要多久|要多久|建到哪|什么进度|施工进度|施工状态|在干嘛|在干什么|卡住了吗|almost\\s+done|how\\s+long).*"
        );
        static final Pattern IN_FLIGHT_MUTATION_RE = Pattern.compile(
                "(?is).*(?:顺便|另外|再(?:加|添|补|改|换)|加(?:个|一|上|高|宽|大|层)|改(?:成|为|用|一下|大|小|高|低|宽)"
                        + "|换(?:成|为|用)|替换|去掉|删掉|拆掉|移开|拓宽|缩小|拉高|压低|做大|做小|抬高|降低"
                        + "|(?:窗户|玻璃|屋顶|外墙|墙面|地板|台阶|楼梯|大门|圆塔|塔楼|阳台|栏杆|烟囱).*(?:做|改|换|用|加|设)"
                        + "|add\\s+|make\\s+the\\s+|change\\s+the\\s+|replace\\s+|swap\\s+|widen|raise|lower|remove).*"
        );
        static final Pattern IN_FLIGHT_READ_ONLY_RE = Pattern.compile(
                "(?is).*(?:还差|还缺|缺什么|缺多少|差多少|材料|库存|箱子|木桶|够不够|够用吗"
                        + "|能做什么|会做什么|介绍一下|有哪些|项目库|多高|多大|多宽|多深|多少格|多少块|几层|什么风格|用了什么|怎么操作|什么意思|为什么"
                        + "|[?？]$|(?:吗|呢)[!！。？?\\s]*$"
                        + "|what\\s+|how\\s+many|how\\s+tall|materials?|shortage|capabilities|projects?).*"
        );
        static final Pattern GREETING_RE = Pattern.compile(
                "(?is)^(?:你好|您好|哈喽|嗨|hi|hello)[!！。？?\\s]*$"
        );

        private Logic() {}

        static String chatReply(String input) {
            return input == null ? "" : input.strip().toLowerCase(Locale.ROOT).replaceFirst("[。.!！?？]+$", "").strip();
        }

        static boolean isInFlightCancel(String message) {
            return message != null && IN_FLIGHT_CANCEL_RE.matcher(message.strip()).matches();
        }

        static String classifyInFlightTurnName(String message) {
            String trimmed = message == null ? "" : message.strip();
            String reply = chatReply(trimmed);
            if (APPROVALS.contains(reply)) {
                return "APPROVAL_ATTEMPT";
            }
            if (IN_FLIGHT_SUPERSEDE_RE.matcher(trimmed).matches()) {
                return "SUPERSEDE_DESIGN";
            }
            if (REJECTIONS.contains(reply) || IN_FLIGHT_CANCEL_RE.matcher(trimmed).matches()) {
                return "CANCEL_IN_FLIGHT";
            }
            boolean hasMutation = IN_FLIGHT_MUTATION_RE.matcher(trimmed).matches();
            if (IN_FLIGHT_PROGRESS_EXACT_RE.matcher(trimmed).matches()
                    || (!hasMutation && IN_FLIGHT_PROGRESS_SUB_RE.matcher(trimmed).matches())) {
                return "PROGRESS_CHECKIN";
            }
            if (!hasMutation && (GREETING_RE.matcher(trimmed).matches() || IN_FLIGHT_READ_ONLY_RE.matcher(trimmed).matches())) {
                return "READ_ONLY_QUERY";
            }
            return "ADDENDUM_OR_MUTATION";
        }

        static boolean isDeferrableFurnishing(String itemId) {
            if (itemId == null || itemId.isEmpty()) {
                return false;
            }
            int colon = itemId.indexOf(':');
            String path = (colon >= 0 ? itemId.substring(colon + 1) : itemId).toLowerCase(Locale.ROOT);
            if (path.equals("glass") || path.equals("iron_bars") || path.equals("crafting_table")
                    || path.equals("furnace") || path.equals("barrel") || path.equals("chest")
                    || path.endsWith("_door") || path.endsWith("_trapdoor") || path.endsWith("_fence")
                    || path.endsWith("_wall") || path.endsWith("_gate") || path.endsWith("_stained_glass")
                    || path.endsWith("_pane") || path.endsWith("_bars")) {
                return false;
            }
            for (String hint : FURNISHING_HINTS) {
                if (path.contains(hint)) {
                    return true;
                }
            }
            return false;
        }

        static boolean withinScanScopeCoords(int x, int y, int z, int cx, int cy, int cz,
                                             int minX, int minY, int minZ, int maxX, int maxY, int maxZ,
                                             boolean includeSiteArea) {
            long dx = (long) x - cx;
            long dy = (long) y - cy;
            long dz = (long) z - cz;
            if (dx * dx + dy * dy + dz * dz <= 16L * 16L) {
                return true;
            }
            return includeSiteArea
                    && x >= minX && x <= maxX
                    && y >= minY && y <= maxY
                    && z >= minZ && z <= maxZ;
        }

        static Map<String, Integer> computeDigestMissing(JsonObject supply, boolean approved, Map<String, Integer> stocked) {
            Map<String, Integer> missing = new TreeMap<>();
            if (supply == null || !supply.has("requirements") || !supply.get("requirements").isJsonObject()) {
                return missing;
            }
            for (var entry : supply.getAsJsonObject("requirements").entrySet()) {
                String itemId = entry.getKey();
                if (!ContractWire.SAFE_TOKEN.matcher(itemId).matches() || !entry.getValue().isJsonObject()) {
                    continue;
                }
                JsonObject row = entry.getValue().getAsJsonObject();
                int rawMiss = row.has("missing") ? Math.max(0, row.get("missing").getAsInt()) : 0;
                int netMiss = rawMiss;
                if (!approved) {
                    int inPreviewChests = stocked == null ? 0 : Math.max(0, stocked.getOrDefault(itemId, 0));
                    String eq = row.has("equivalent") && row.get("equivalent").isJsonPrimitive()
                            ? row.get("equivalent").getAsString() : null;
                    int eqInPreviewChests = (eq != null && stocked != null) ? Math.max(0, stocked.getOrDefault(eq, 0)) : 0;
                    if (row.has("required") && row.get("required").isJsonPrimitive()) {
                        int required = Math.max(0, row.get("required").getAsInt());
                        int carried = row.has("npc") ? Math.max(0, row.get("npc").getAsInt()) : 0;
                        int craftable = row.has("craftable") ? Math.max(0, row.get("craftable").getAsInt()) : 0;
                        int eqCarried = row.has("alternate_owned") ? Math.max(0, row.get("alternate_owned").getAsInt()) : 0;
                        long covered = (long) carried + craftable + inPreviewChests + eqCarried + eqInPreviewChests;
                        int remainingDeficit = (int) Math.max(0L, required - covered);
                        netMiss = row.has("missing") ? Math.min(rawMiss, remainingDeficit) : remainingDeficit;
                    } else {
                        netMiss = Math.max(0, rawMiss - inPreviewChests - eqInPreviewChests);
                    }
                }
                if (netMiss > 0) {
                    missing.put(itemId, netMiss);
                }
            }
            return missing;
        }

        static String blockerProblemKey(UUID activeId, JsonObject job, JsonObject task) {
            int cursor = 0;
            if (job != null && job.has("processed") && job.get("processed").isJsonPrimitive()) {
                cursor = job.get("processed").getAsInt();
            } else if (task != null && task.has("processed") && task.get("processed").isJsonPrimitive()) {
                cursor = task.get("processed").getAsInt();
            }
            String anchor = stepAnchor(job, task);
            String category = blockerCategory(job, task);
            return (activeId == null ? "none" : activeId.toString()) + "/" + cursor + "/" + anchor + "/" + category;
        }

        static String stepAnchor(JsonObject job, JsonObject task) {
            JsonObject failure = extractObject(task, "last_failure");
            if (failure == null) {
                failure = extractObject(job, "last_failure");
            }
            if (failure != null && "remove_scaffold".equals(optString(failure, "operation"))) {
                String pos = formatAnchorPos(failure.has("local") ? failure.get("local") : failure.get("pos"));
                return pos.isEmpty() ? "remove_scaffold" : "remove_scaffold@" + pos;
            }
            JsonObject nextStep = extractObject(task, "next_step");
            if (nextStep == null) {
                nextStep = extractObject(job, "next_step");
            }
            if (nextStep != null) {
                String pos = formatAnchorPos(nextStep.has("local") ? nextStep.get("local") : nextStep.get("pos"));
                String op = optString(nextStep, "operation");
                String block = optString(nextStep, "block");
                StringBuilder sb = new StringBuilder();
                if (!pos.isEmpty()) sb.append(pos);
                if (!op.isEmpty()) sb.append(sb.length() > 0 ? ":" : "").append(op);
                if (!block.isEmpty()) sb.append(sb.length() > 0 ? ":" : "").append(block);
                if (sb.length() > 0) {
                    return sb.toString();
                }
            }
            if (job != null && job.has("next")) {
                String pos = formatAnchorPos(job.get("next"));
                if (!pos.isEmpty()) {
                    return pos;
                }
            }
            JsonObject prep = extractObject(job, "preparation");
            if (prep == null) {
                prep = extractObject(task, "preparation");
            }
            if (prep != null && prep.has("next")) {
                String pos = formatAnchorPos(prep.get("next"));
                if (!pos.isEmpty()) {
                    return "clear@" + pos;
                }
            }
            if (failure != null) {
                String pos = formatAnchorPos(failure.has("pos") ? failure.get("pos") : failure.get("local"));
                if (!pos.isEmpty()) {
                    return pos;
                }
            }
            return "";
        }

        static String blockerCategory(String reason) {
            if (reason == null || reason.isBlank()) {
                return "unknown";
            }
            String r = reason.strip();
            if (SUPPLY_SHORTAGE_REASONS.contains(r)) {
                return "supply_shortage";
            }
            if (r.startsWith("scaffold_") || r.equals("remove_scaffold")) {
                return "scaffold_blocker";
            }
            if (SITE_PROTECTION_REASONS.contains(r)) {
                return "site_protection";
            }
            if (REACH_OR_STANCE_REASONS.contains(r)) {
                return "reach_or_stance";
            }
            return r;
        }

        static String blockerCategory(JsonObject job, JsonObject task) {
            String reason = optString(job, "reason");
            if (reason.isEmpty()) {
                reason = optString(task, "reason");
            }
            JsonObject failure = extractObject(task, "last_failure");
            if (failure == null) {
                failure = extractObject(job, "last_failure");
            }
            String failureOp = optString(failure, "operation");
            String failureReason = optString(failure, "reason");
            String blockerReason = optString(failure, "blocker_reason");
            if (reason.isEmpty()) {
                reason = !failureReason.isEmpty() ? failureReason : blockerReason;
            }
            for (String candidate : List.of(reason, failureReason, blockerReason)) {
                if (!candidate.isEmpty() && SUPPLY_SHORTAGE_REASONS.contains(candidate)) {
                    return "supply_shortage";
                }
            }
            if ("remove_scaffold".equals(failureOp)) {
                return "scaffold_blocker";
            }
            for (String candidate : List.of(reason, failureReason, blockerReason)) {
                if (!candidate.isEmpty() && candidate.startsWith("scaffold_")) {
                    return "scaffold_blocker";
                }
            }
            for (String candidate : List.of(reason, failureReason, blockerReason)) {
                if (!candidate.isEmpty() && SITE_PROTECTION_REASONS.contains(candidate)) {
                    return "site_protection";
                }
            }
            for (String candidate : List.of(reason, failureReason, blockerReason)) {
                if (!candidate.isEmpty() && REACH_OR_STANCE_REASONS.contains(candidate)) {
                    return "reach_or_stance";
                }
            }
            return reason.isEmpty() ? "unknown" : reason;
        }

        static String formatBlockerFallbackMessage(JsonObject job, JsonObject task, String reason, String category) {
            String prefix = formatJobProgressPrefix(job, task);
            String coord = extractDisplayCoord(job, task);
            String coordNote = coord.isEmpty() ? "" : "（局部坐标 " + coord + "）";
            return switch (category) {
                case "scaffold_blocker" -> prefix + "临时脚手架回收路线受阻" + coordNote
                        + "，我已在安全位停稳；清理阻挡后点击继续即可。";
                case "site_protection" -> prefix + "目标位" + coordNote
                        + "紧邻受保护设施、危险地形或选区边界，已停工避让；请现场确认或局部改图后再继续。";
                case "reach_or_stance" -> prefix + "当前构件" + coordNote
                        + "暂无可达落脚点，已在当前工序停稳；可清理周边障碍或调整方案后继续。";
                default -> switch (reason == null ? "" : reason) {
                    case "site_not_loaded", "checkpoint_npc_unavailable" -> prefix
                            + "施工区块或工人尚未加载，走近工地加载区块后点击继续即可。";
                    default -> prefix + "在当前节点" + coordNote + "暂停等待确认，请查看现场后选择继续或取消。";
                };
            };
        }

        static String formatJobProgressPrefix(JsonObject job, JsonObject task) {
            if (job == null && task == null) {
                return "";
            }
            int ver = job != null && job.has("building_version") ? job.get("building_version").getAsInt()
                    : (task != null && task.has("building_version") ? task.get("building_version").getAsInt() : 1);
            int processed = job != null && job.has("processed") ? job.get("processed").getAsInt()
                    : (task != null && task.has("processed") ? task.get("processed").getAsInt() : 0);
            int total = job != null && job.has("total") ? job.get("total").getAsInt()
                    : (task != null && task.has("total") ? task.get("total").getAsInt() : 0);
            int placed = job != null && job.has("placed") ? job.get("placed").getAsInt()
                    : (task != null && task.has("placed") ? task.get("placed").getAsInt() : -1);
            int targetCount = job != null && job.has("target_count") ? job.get("target_count").getAsInt()
                    : (task != null && task.has("target_count") ? task.get("target_count").getAsInt() : total);
            String phaseRaw = optString(job, "current_phase");
            String phaseLabel = switch (phaseRaw) {
                case "FOUNDATION_STAIRS" -> "基础与踏步";
                case "STRUCTURE" -> "主体结构";
                case "ROOF" -> "屋檐封顶";
                case "FURNISHING" -> "门窗软装";
                default -> "";
            };
            StringBuilder sb = new StringBuilder("V").append(ver);
            if (!phaseLabel.isEmpty()) {
                sb.append(' ').append(phaseLabel);
            }
            if (placed >= 0 && targetCount > 0) {
                sb.append("（已落位 ").append(placed).append('/').append(targetCount).append(" 格）");
            } else if (total > 0) {
                sb.append("（进度 ").append(processed).append('/').append(total).append("）");
            }
            sb.append("：");
            return sb.toString();
        }

        static String extractDisplayCoord(JsonObject job, JsonObject task) {
            JsonObject failure = extractObject(task, "last_failure");
            if (failure != null && "remove_scaffold".equals(optString(failure, "operation")) && failure.has("local")) {
                return formatAnchorPos(failure.get("local"));
            }
            JsonObject next = extractObject(task, "next_step");
            if (next == null) {
                next = extractObject(job, "next_step");
            }
            if (next != null && next.has("local")) {
                return formatAnchorPos(next.get("local"));
            }
            if (failure != null && failure.has("local")) {
                return formatAnchorPos(failure.get("local"));
            }
            return "";
        }

        static boolean hasDeferrableShortage(JsonObject stock) {
            if (stock == null || !stock.has("requirements") || !stock.get("requirements").isJsonObject()) {
                return false;
            }
            for (var entry : stock.getAsJsonObject("requirements").entrySet()) {
                if (entry.getValue().isJsonObject()
                        && entry.getValue().getAsJsonObject().has("missing")
                        && entry.getValue().getAsJsonObject().get("missing").getAsInt() > 0
                        && isDeferrableFurnishing(entry.getKey())) {
                    return true;
                }
            }
            return false;
        }

        static List<ChatActionButton> fallbackBlockerButtons(UUID activeId, String category, boolean deferrableShortage) {
            String target = activeId == null ? null : activeId.toString();
            List<ChatActionButton> buttons = new ArrayList<>();
            if ("supply_shortage".equals(category) || deferrableShortage) {
                if (target != null) {
                    buttons.add(new ChatActionButton(
                            ChatActionKind.SKIP_SHORTAGE_FURNISHING, "跳过缺料软装继续", target,
                            Map.of(), "primary", "暂缓紧缺软装，继续推进主体工程"
                    ));
                }
                buttons.add(new ChatActionButton(
                        ChatActionKind.RESCAN_SUPPLY, "重扫供料箱", null,
                        Map.of(), buttons.isEmpty() ? "primary" : "secondary", "重新盘点已授权供料区或附近 16 格箱子"
                ));
            }
            if (target != null) {
                buttons.add(new ChatActionButton(
                        ChatActionKind.RESUME_JOB, "继续施工", target,
                        Map.of(), buttons.isEmpty() ? "primary" : "secondary", "现场已处理妥当，恢复当前工程"
                ));
                buttons.add(new ChatActionButton(
                        ChatActionKind.CANCEL_JOB, "取消施工", target,
                        Map.of(), "danger", "终止本次施工任务并回收临时方块"
                ));
            }
            return buttons;
        }

        private static JsonObject extractObject(JsonObject parent, String key) {
            if (parent != null && parent.has(key) && parent.get(key).isJsonObject()) {
                return parent.getAsJsonObject(key);
            }
            return null;
        }

        private static String optString(JsonObject obj, String key) {
            if (obj != null && obj.has(key) && obj.get(key).isJsonPrimitive()) {
                return obj.get(key).getAsString().strip();
            }
            return "";
        }

        private static String formatAnchorPos(JsonElement el) {
            if (el == null || el.isJsonNull()) {
                return "";
            }
            if (el.isJsonArray()) {
                JsonArray arr = el.getAsJsonArray();
                if (arr.size() == 3) {
                    return arr.get(0).getAsInt() + "," + arr.get(1).getAsInt() + "," + arr.get(2).getAsInt();
                }
            }
            if (el.isJsonObject()) {
                JsonObject obj = el.getAsJsonObject();
                if (obj.has("x") && obj.has("y") && obj.has("z")) {
                    return obj.get("x").getAsInt() + "," + obj.get("y").getAsInt() + "," + obj.get("z").getAsInt();
                }
            }
            if (el.isJsonPrimitive()) {
                return el.getAsString().strip();
            }
            return "";
        }
    }
}
