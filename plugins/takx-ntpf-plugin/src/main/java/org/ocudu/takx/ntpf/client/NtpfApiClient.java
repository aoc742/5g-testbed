package org.ocudu.takx.ntpf.client;

import com.google.gson.Gson;
import com.google.gson.GsonBuilder;
import com.google.gson.JsonSyntaxException;
import java.io.Closeable;
import java.io.IOException;
import java.net.URI;
import java.net.URLEncoder;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.net.http.WebSocket;
import java.nio.charset.StandardCharsets;
import java.time.Duration;
import java.util.Map;
import java.util.Objects;
import java.util.Optional;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.CompletionStage;
import java.util.concurrent.Executors;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.ScheduledFuture;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicReference;
import java.util.function.Consumer;
import org.ocudu.takx.ntpf.model.NtpfModels.ActionResponseData;
import org.ocudu.takx.ntpf.model.NtpfModels.PathTraceData;
import org.ocudu.takx.ntpf.model.NtpfModels.ProblemDetailsData;
import org.ocudu.takx.ntpf.model.NtpfModels.TopologyEventData;
import org.ocudu.takx.ntpf.model.NtpfModels.TopologySnapshotData;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

/**
 * Java 17 HTTP/WebSocket client for the 5G Core Network Topology &amp; Position Function (NTPF).
 *
 * <p>Consumes:
 * <ul>
 *   <li>{@code GET /3gpp-topology-position/v1/{afId}/topology} (with ETag / If-None-Match 304)</li>
 *   <li>{@code GET /3gpp-topology-position/v1/{afId}/paths/{nodeId}}</li>
 *   <li>{@code POST /nntpf-ops/v1/scenarios/{id}/load}</li>
 *   <li>{@code POST /nntpf-ops/v1/simulation/action}</li>
 *   <li>{@code WS /nntpf-events/v1/stream} (with auto-reconnect)</li>
 * </ul>
 */
public class NtpfApiClient implements Closeable {

    private static final Logger LOG = LoggerFactory.getLogger(NtpfApiClient.class);
    private static final Gson GSON = new GsonBuilder().create();
    private static final Duration REQUEST_TIMEOUT = Duration.ofSeconds(10);

    private final HttpClient httpClient;
    private volatile String baseUrl;
    private volatile String afId;
    private volatile String lastETag;

    private final AtomicBoolean wsDesired = new AtomicBoolean(false);
    private final AtomicReference<WebSocket> activeWebSocket = new AtomicReference<>();
    private final AtomicReference<ScheduledFuture<?>> reconnectTask = new AtomicReference<>();
    private final AtomicReference<ScheduledFuture<?>> pingTask = new AtomicReference<>();
    private final ScheduledExecutorService wsExecutor;

    public NtpfApiClient(String baseUrl, String afId) {
        this(
                HttpClient.newBuilder()
                        .connectTimeout(Duration.ofSeconds(5))
                        .followRedirects(HttpClient.Redirect.NORMAL)
                        .build(),
                baseUrl,
                afId);
    }

    public NtpfApiClient(HttpClient httpClient, String baseUrl, String afId) {
        this.httpClient = Objects.requireNonNull(httpClient, "httpClient must not be null");
        this.baseUrl = normalizeBaseUrl(baseUrl);
        this.afId = normalizeAfId(afId);
        this.wsExecutor = Executors.newSingleThreadScheduledExecutor(r -> {
            Thread t = new Thread(r, "ntpf-ws-client");
            t.setDaemon(true);
            return t;
        });
    }

    public String getBaseUrl() {
        return baseUrl;
    }

    public void setBaseUrl(String baseUrl) {
        this.baseUrl = normalizeBaseUrl(baseUrl);
        this.lastETag = null;
    }

    public String getAfId() {
        return afId;
    }

    public void setAfId(String afId) {
        this.afId = normalizeAfId(afId);
        this.lastETag = null;
    }

    public String getLastETag() {
        return lastETag;
    }

    public void clearETag() {
        this.lastETag = null;
    }

    public static Gson gson() {
        return GSON;
    }

    public static TopologySnapshotData parseTopologySnapshot(String json) {
        return GSON.fromJson(json, TopologySnapshotData.class);
    }

    public static PathTraceData parsePathTrace(String json) {
        return GSON.fromJson(json, PathTraceData.class);
    }

    public static TopologyEventData parseEvent(String json) {
        return GSON.fromJson(json, TopologyEventData.class);
    }

    public static ProblemDetailsData parseProblemDetails(String json) {
        if (json == null || json.isBlank()) {
            return null;
        }
        try {
            ProblemDetailsData pd = GSON.fromJson(json, ProblemDetailsData.class);
            if (pd != null && (pd.title != null || pd.detail != null || pd.cause != null || pd.status != 0)) {
                return pd;
            }
        } catch (JsonSyntaxException ignored) {
            // Response body was not JSON ProblemDetails
        }
        return null;
    }

    /**
     * Fetches the 3GPP camelCase topology snapshot using conditional ETag caching.
     *
     * @return {@link Optional#empty()} when NTPF returns HTTP 304 Not Modified.
     */
    public Optional<TopologySnapshotData> fetchTopology() throws IOException, InterruptedException {
        return fetchTopology(false);
    }

    public Optional<TopologySnapshotData> fetchTopology(boolean forceRefresh)
            throws IOException, InterruptedException {
        URI uri = URI.create(baseUrl + "/3gpp-topology-position/v1/" + urlEncode(afId) + "/topology");
        HttpRequest.Builder reqBuilder = HttpRequest.newBuilder(uri)
                .timeout(REQUEST_TIMEOUT)
                .header("Accept", "application/json, application/problem+json")
                .GET();

        String etag = this.lastETag;
        if (!forceRefresh && etag != null && !etag.isBlank()) {
            reqBuilder.header("If-None-Match", etag);
        }

        HttpResponse<String> resp = httpClient.send(reqBuilder.build(), HttpResponse.BodyHandlers.ofString());
        if (resp.statusCode() == 304) {
            return Optional.empty();
        }
        ensureSuccess(resp);
        resp.headers().firstValue("ETag").ifPresent(val -> this.lastETag = val);
        TopologySnapshotData snap = parseTopologySnapshot(resp.body());
        return Optional.ofNullable(snap);
    }

    /**
     * Traces the 5G UE/RAN-to-Core (UPF) path for a given node ID.
     */
    public PathTraceData tracePath(String nodeId) throws IOException, InterruptedException {
        Objects.requireNonNull(nodeId, "nodeId must not be null");
        URI uri = URI.create(
                baseUrl + "/3gpp-topology-position/v1/" + urlEncode(afId) + "/paths/" + urlEncode(nodeId));
        HttpRequest req = HttpRequest.newBuilder(uri)
                .timeout(REQUEST_TIMEOUT)
                .header("Accept", "application/json, application/problem+json")
                .GET()
                .build();
        HttpResponse<String> resp = httpClient.send(req, HttpResponse.BodyHandlers.ofString());
        ensureSuccess(resp);
        return parsePathTrace(resp.body());
    }

    /**
     * Loads a built-in NTPF scenario ({@code POST /nntpf-ops/v1/scenarios/{id}/load}).
     */
    public ActionResponseData loadScenario(String scenarioId) throws IOException, InterruptedException {
        Objects.requireNonNull(scenarioId, "scenarioId must not be null");
        URI uri = URI.create(baseUrl + "/nntpf-ops/v1/scenarios/" + urlEncode(scenarioId) + "/load");
        HttpRequest req = HttpRequest.newBuilder(uri)
                .timeout(REQUEST_TIMEOUT)
                .header("Accept", "application/json, application/problem+json")
                .POST(HttpRequest.BodyPublishers.noBody())
                .build();
        HttpResponse<String> resp = httpClient.send(req, HttpResponse.BodyHandlers.ofString());
        ensureSuccess(resp);
        this.lastETag = null;
        return GSON.fromJson(resp.body(), ActionResponseData.class);
    }

    /**
     * Triggers an interactive NTPF simulation action (e.g. {@code trigger_handover},
     * {@code cut_bh_link}, {@code restore_bh_link}).
     */
    public ActionResponseData triggerAction(String action) throws IOException, InterruptedException {
        Objects.requireNonNull(action, "action must not be null");
        URI uri = URI.create(baseUrl + "/nntpf-ops/v1/simulation/action");
        String body = GSON.toJson(Map.of("action", action));
        HttpRequest req = HttpRequest.newBuilder(uri)
                .timeout(REQUEST_TIMEOUT)
                .header("Content-Type", "application/json")
                .header("Accept", "application/json, application/problem+json")
                .POST(HttpRequest.BodyPublishers.ofString(body, StandardCharsets.UTF_8))
                .build();
        HttpResponse<String> resp = httpClient.send(req, HttpResponse.BodyHandlers.ofString());
        ensureSuccess(resp);
        this.lastETag = null;
        return GSON.fromJson(resp.body(), ActionResponseData.class);
    }

    /**
     * Connects to the NTPF real-time {@code WS /nntpf-events/v1/stream} endpoint with automatic
     * reconnect and keepalive ping handling.
     */
    public void connectWebSocket(
            Consumer<TopologyEventData> onEvent,
            Consumer<String> onStatus) {
        disconnectWebSocket();
        wsDesired.set(true);
        openWebSocketInternal(onEvent, onStatus, 1);
    }

    public void disconnectWebSocket() {
        wsDesired.set(false);
        ScheduledFuture<?> pendingReconnect = reconnectTask.getAndSet(null);
        if (pendingReconnect != null) {
            pendingReconnect.cancel(false);
        }
        ScheduledFuture<?> pendingPing = pingTask.getAndSet(null);
        if (pendingPing != null) {
            pendingPing.cancel(false);
        }
        WebSocket ws = activeWebSocket.getAndSet(null);
        if (ws != null) {
            try {
                ws.sendClose(WebSocket.NORMAL_CLOSURE, "disconnect");
            } catch (Exception ignored) {
                ws.abort();
            }
        }
    }

    public boolean isWebSocketConnected() {
        WebSocket ws = activeWebSocket.get();
        return ws != null && !ws.isInputClosed() && !ws.isOutputClosed();
    }

    private void openWebSocketInternal(
            Consumer<TopologyEventData> onEvent,
            Consumer<String> onStatus,
            int attempt) {
        if (!wsDesired.get()) {
            return;
        }
        URI wsUri = buildWebSocketUri(baseUrl);
        notifyStatus(onStatus, "WS Connecting (" + wsUri + ")...");

        httpClient.newWebSocketBuilder()
                .connectTimeout(Duration.ofSeconds(5))
                .buildAsync(wsUri, new WebSocket.Listener() {
                    private final StringBuilder textBuffer = new StringBuilder();

                    @Override
                    public void onOpen(WebSocket webSocket) {
                        activeWebSocket.set(webSocket);
                        notifyStatus(onStatus, "WS Connected");
                        startPingLoop(webSocket);
                        webSocket.request(1);
                    }

                    @Override
                    public CompletionStage<?> onText(WebSocket webSocket, CharSequence data, boolean last) {
                        textBuffer.append(data);
                        if (last) {
                            String raw = textBuffer.toString();
                            textBuffer.setLength(0);
                            handleWebSocketMessage(raw, onEvent);
                        }
                        webSocket.request(1);
                        return CompletableFuture.completedFuture(null);
                    }

                    @Override
                    public CompletionStage<?> onClose(WebSocket webSocket, int statusCode, String reason) {
                        activeWebSocket.compareAndSet(webSocket, null);
                        stopPingLoop();
                        notifyStatus(onStatus, "WS Closed (" + statusCode + ")");
                        scheduleReconnect(onEvent, onStatus, 1);
                        return CompletableFuture.completedFuture(null);
                    }

                    @Override
                    public void onError(WebSocket webSocket, Throwable error) {
                        activeWebSocket.compareAndSet(webSocket, null);
                        stopPingLoop();
                        LOG.warn("NTPF WebSocket error: {}", error.getMessage());
                        notifyStatus(onStatus, "WS Error: " + error.getMessage());
                        scheduleReconnect(onEvent, onStatus, attempt + 1);
                    }
                })
                .whenComplete((ws, err) -> {
                    if (err != null) {
                        Throwable cause = err.getCause() != null ? err.getCause() : err;
                        LOG.warn("Failed to open NTPF WebSocket: {}", cause.getMessage());
                        notifyStatus(onStatus, "WS Offline: " + cause.getMessage());
                        scheduleReconnect(onEvent, onStatus, attempt + 1);
                    }
                });
    }

    private void handleWebSocketMessage(String raw, Consumer<TopologyEventData> onEvent) {
        if (raw == null || raw.isBlank()) {
            return;
        }
        try {
            TopologyEventData ev = parseEvent(raw);
            if (ev == null || "PONG".equalsIgnoreCase(ev.eventType)) {
                return;
            }
            if (onEvent != null) {
                onEvent.accept(ev);
            }
        } catch (Exception ex) {
            LOG.debug("Ignoring unparseable NTPF WS frame: {}", ex.getMessage());
        }
    }

    private void startPingLoop(WebSocket ws) {
        stopPingLoop();
        ScheduledFuture<?> future = wsExecutor.scheduleAtFixedRate(() -> {
            if (!wsDesired.get() || activeWebSocket.get() != ws) {
                return;
            }
            try {
                ws.sendText("ping", true);
            } catch (Exception ex) {
                LOG.debug("WS keepalive ping failed: {}", ex.getMessage());
            }
        }, 15, 15, TimeUnit.SECONDS);
        pingTask.set(future);
    }

    private void stopPingLoop() {
        ScheduledFuture<?> prev = pingTask.getAndSet(null);
        if (prev != null) {
            prev.cancel(false);
        }
    }

    private void scheduleReconnect(
            Consumer<TopologyEventData> onEvent,
            Consumer<String> onStatus,
            int nextAttempt) {
        if (!wsDesired.get() || wsExecutor.isShutdown()) {
            return;
        }
        long delaySec = Math.min(30L, 2L * Math.max(1, nextAttempt));
        ScheduledFuture<?> prev = reconnectTask.getAndSet(
                wsExecutor.schedule(
                        () -> openWebSocketInternal(onEvent, onStatus, nextAttempt),
                        delaySec,
                        TimeUnit.SECONDS));
        if (prev != null) {
            prev.cancel(false);
        }
    }

    private static void notifyStatus(Consumer<String> onStatus, String msg) {
        if (onStatus != null) {
            try {
                onStatus.accept(msg);
            } catch (Exception ex) {
                LOG.debug("Status listener error: {}", ex.getMessage());
            }
        }
    }

    private static void ensureSuccess(HttpResponse<String> resp) throws NtpfApiException {
        int code = resp.statusCode();
        if (code >= 200 && code < 300) {
            return;
        }
        ProblemDetailsData pd = parseProblemDetails(resp.body());
        throw new NtpfApiException(code, pd, resp.body());
    }

    static URI buildWebSocketUri(String httpBaseUrl) {
        String norm = normalizeBaseUrl(httpBaseUrl);
        String wsBase;
        if (norm.startsWith("https://")) {
            wsBase = "wss://" + norm.substring("https://".length());
        } else if (norm.startsWith("http://")) {
            wsBase = "ws://" + norm.substring("http://".length());
        } else if (norm.startsWith("ws://") || norm.startsWith("wss://")) {
            wsBase = norm;
        } else {
            wsBase = "ws://" + norm;
        }
        return URI.create(wsBase + "/nntpf-events/v1/stream");
    }

    private static String normalizeBaseUrl(String raw) {
        String url = (raw == null || raw.isBlank()) ? "http://localhost:8085" : raw.trim();
        while (url.endsWith("/")) {
            url = url.substring(0, url.length() - 1);
        }
        return url;
    }

    private static String normalizeAfId(String raw) {
        return (raw == null || raw.isBlank()) ? "takx-plugin" : raw.trim();
    }

    private static String urlEncode(String val) {
        return URLEncoder.encode(val, StandardCharsets.UTF_8);
    }

    @Override
    public void close() {
        disconnectWebSocket();
        wsExecutor.shutdownNow();
    }

    /**
     * Exception raised when NTPF returns a non-2xx HTTP status, carrying parsed 3GPP TS 29.571
     * {@link ProblemDetailsData} when available.
     */
    public static class NtpfApiException extends IOException {
        private final int statusCode;
        private final ProblemDetailsData problemDetails;
        private final String rawBody;

        public NtpfApiException(int statusCode, ProblemDetailsData problemDetails, String rawBody) {
            super(formatMessage(statusCode, problemDetails, rawBody));
            this.statusCode = statusCode;
            this.problemDetails = problemDetails;
            this.rawBody = rawBody;
        }

        public int getStatusCode() {
            return statusCode;
        }

        public ProblemDetailsData getProblemDetails() {
            return problemDetails;
        }

        public String getRawBody() {
            return rawBody;
        }

        private static String formatMessage(int statusCode, ProblemDetailsData pd, String rawBody) {
            if (pd != null) {
                StringBuilder sb = new StringBuilder("NTPF HTTP ").append(statusCode);
                if (pd.cause != null && !pd.cause.isBlank()) {
                    sb.append(" [").append(pd.cause).append("]");
                }
                if (pd.title != null && !pd.title.isBlank()) {
                    sb.append(" ").append(pd.title);
                }
                if (pd.detail != null && !pd.detail.isBlank()) {
                    sb.append(": ").append(pd.detail);
                }
                return sb.toString();
            }
            return "NTPF HTTP " + statusCode + (rawBody != null && !rawBody.isBlank() ? ": " + rawBody : "");
        }
    }
}
