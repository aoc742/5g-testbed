package org.ocudu.takx.ntpf;

import com.google.gson.Gson;
import com.google.gson.GsonBuilder;
import com.google.gson.JsonSyntaxException;
import gov.takx.api.plugin.annotations.AppPlugin;
import gov.takx.api.plugin.annotations.PluginDescriptor;
import gov.takx.api.plugin.annotations.PluginSpecification;
import gov.takx.api.plugin.app.AAppPlugin;
import gov.takx.api.plugin.app.IAppPluginDelegate;
import gov.takx.api.ui.ComponentPosition;
import gov.takx.platform.ui.ComponentDescriptor;
import gov.takx.platform.ui.ComponentDescriptorBuilder;
import jakarta.annotation.Nullable;
import java.util.Arrays;
import java.util.LinkedHashSet;
import java.util.Optional;
import java.util.Set;
import java.util.concurrent.Executors;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.ScheduledFuture;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;
import org.ocudu.takx.ntpf.client.NtpfApiClient;
import org.ocudu.takx.ntpf.model.NtpfModels.ActionResponseData;
import org.ocudu.takx.ntpf.model.NtpfModels.PathTraceData;
import org.ocudu.takx.ntpf.model.NtpfModels.TopologyEventData;
import org.ocudu.takx.ntpf.model.NtpfModels.TopologySnapshotData;
import org.ocudu.takx.ntpf.overlay.NtpfGlobeOverlayManager;
import org.ocudu.takx.ntpf.ui.NtpfControlPanel;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

/**
 * TAKX 5.8.1 Application Plugin for the 5G Core Network Topology &amp; Position Function (NTPF).
 */
@AppPlugin
@PluginSpecification(family = "ntpf", type = "5g-topology", version = "1.0.0")
@PluginDescriptor(
        name = "5G NTPF Topology & Position",
        description = "Ingests and visualizes mobile 5G Core/RAN/IAB topology and kinematics from NTPF",
        vendor = "OCUDU-Duranta-5G")
public class NtpfTakxAppPlugin extends AAppPlugin implements NtpfControlPanel.PanelActions {

    private static final Logger LOG = LoggerFactory.getLogger(NtpfTakxAppPlugin.class);
    private static final Gson GSON = new GsonBuilder().create();
    public static final String COMPONENT_ID = "org.ocudu.takx.ntpf.control-panel";
    public static final String COMPONENT_TITLE = "5G NTPF Topology";

    /**
     * Persisted plugin configuration serialized by {@link #store()} and {@link #restore(String)}.
     */
    public static class PluginConfig {
        public String ntpfUrl = "http://localhost:8085";
        public String afId = "takx-plugin";
        public Set<String> enabledLayers = new LinkedHashSet<>(
                Arrays.asList("CORE", "CU", "DU", "RU", "UE"));
        public boolean showLinks = true;
        public boolean showCells = true;
        public boolean showGeofences = true;
        public boolean broadcastCot = true;
        public int pollIntervalSeconds = 2;
    }

    private final AtomicBoolean running = new AtomicBoolean(false);
    private PluginConfig config = new PluginConfig();
    private boolean autoConnectOnStart = true;

    private NtpfApiClient apiClient;
    private NtpfGlobeOverlayManager overlayManager;
    private NtpfControlPanel controlPanel;
    private ScheduledExecutorService scheduler;
    private ScheduledFuture<?> pollFuture;

    public NtpfTakxAppPlugin() {
        super();
    }

    public NtpfTakxAppPlugin(IAppPluginDelegate delegate) {
        super(delegate);
    }

    public void setAutoConnectOnStart(boolean autoConnectOnStart) {
        this.autoConnectOnStart = autoConnectOnStart;
    }

    public PluginConfig getConfig() {
        return config;
    }

    public NtpfGlobeOverlayManager getOverlayManager() {
        return overlayManager;
    }

    public NtpfControlPanel getControlPanel() {
        return controlPanel;
    }

    public boolean isRunning() {
        return running.get();
    }

    @Override
    public synchronized void start() {
        if (running.get()) {
            return;
        }
        LOG.info("Starting TAKX 5G NTPF Topology & Position plugin (url={}, afId={})",
                config.ntpfUrl, config.afId);

        if (delegate != null) {
            overlayManager = new NtpfGlobeOverlayManager(
                    delegate.getShapeService(),
                    delegate.getGlobeManager(),
                    delegate.getCotEventSender());
            applyConfigToOverlay();
        }

        if (controlPanel == null) {
            controlPanel = new NtpfControlPanel(this);
        }
        applyConfigToPanel();

        if (delegate != null && delegate.getUISpaceManager() != null) {
            ComponentDescriptor descriptor = buildComponentDescriptor();
            delegate.getUISpaceManager().addComponent(descriptor);
        }

        apiClient = new NtpfApiClient(config.ntpfUrl, config.afId);
        scheduler = Executors.newSingleThreadScheduledExecutor(r -> {
            Thread t = new Thread(r, "takx-ntpf-sync");
            t.setDaemon(true);
            return t;
        });

        running.set(true);
        if (autoConnectOnStart) {
            connect();
        }
    }

    @Override
    public synchronized void stop() {
        if (!running.getAndSet(false)) {
            return;
        }
        LOG.info("Stopping TAKX 5G NTPF Topology & Position plugin");
        disconnect();

        if (scheduler != null) {
            scheduler.shutdownNow();
            scheduler = null;
        }
        if (apiClient != null) {
            apiClient.close();
            apiClient = null;
        }
        if (overlayManager != null) {
            overlayManager.clearAll();
        }
        if (delegate != null && delegate.getUISpaceManager() != null) {
            delegate.getUISpaceManager().removeComponent(COMPONENT_ID);
        }
    }

    @Override
    @Nullable
    public synchronized String store() {
        if (controlPanel != null) {
            String url = controlPanel.getNtpfUrl();
            if (url != null && !url.isBlank()) {
                config.ntpfUrl = url;
            }
            String af = controlPanel.getAfId();
            if (af != null && !af.isBlank()) {
                config.afId = af;
            }
        }
        return GSON.toJson(config);
    }

    @Override
    public synchronized void restore(@Nullable String state) {
        if (state == null || state.isBlank()) {
            return;
        }
        try {
            PluginConfig loaded = GSON.fromJson(state, PluginConfig.class);
            if (loaded != null) {
                if (loaded.ntpfUrl == null || loaded.ntpfUrl.isBlank()) {
                    loaded.ntpfUrl = "http://localhost:8085";
                }
                if (loaded.afId == null || loaded.afId.isBlank()) {
                    loaded.afId = "takx-plugin";
                }
                if (loaded.enabledLayers == null) {
                    loaded.enabledLayers = new LinkedHashSet<>(Arrays.asList("CORE", "CU", "DU", "RU", "UE"));
                }
                if (loaded.pollIntervalSeconds <= 0) {
                    loaded.pollIntervalSeconds = 2;
                }
                this.config = loaded;
                applyConfigToOverlay();
                applyConfigToPanel();
                if (apiClient != null) {
                    apiClient.setBaseUrl(config.ntpfUrl);
                    apiClient.setAfId(config.afId);
                }
            }
        } catch (JsonSyntaxException ex) {
            LOG.warn("Failed to restore NTPF plugin state: {}", ex.getMessage());
        }
    }

    public ComponentDescriptor buildComponentDescriptor() {
        if (controlPanel == null) {
            controlPanel = new NtpfControlPanel(this);
            applyConfigToPanel();
        }
        return ComponentDescriptorBuilder.create()
                .withId(COMPONENT_ID)
                .withTitle(COMPONENT_TITLE)
                .withComponent(controlPanel)
                .withPosition(ComponentPosition.RIGHT)
                .withClosable(true)
                .withDockable(true)
                .build();
    }

    public synchronized void connect() {
        if (apiClient == null) {
            apiClient = new NtpfApiClient(config.ntpfUrl, config.afId);
        } else {
            apiClient.setBaseUrl(config.ntpfUrl);
            apiClient.setAfId(config.afId);
        }
        if (controlPanel != null) {
            controlPanel.setConnectionState(true, "Connecting...");
            controlPanel.appendLogLine("Connecting to NTPF at " + config.ntpfUrl + " (afId=" + config.afId + ")");
        }

        apiClient.connectWebSocket(this::handleWebSocketEvent, status -> {
            if (controlPanel != null) {
                controlPanel.appendLogLine("[WS] " + status);
            }
        });

        if (pollFuture != null) {
            pollFuture.cancel(false);
        }
        if (scheduler != null && !scheduler.isShutdown()) {
            pollFuture = scheduler.scheduleWithFixedDelay(
                    this::syncOnceSafe,
                    0,
                    Math.max(1, config.pollIntervalSeconds),
                    TimeUnit.SECONDS);
        }
    }

    public synchronized void disconnect() {
        if (pollFuture != null) {
            pollFuture.cancel(false);
            pollFuture = null;
        }
        if (apiClient != null) {
            apiClient.disconnectWebSocket();
        }
        if (controlPanel != null) {
            controlPanel.setConnectionState(false, "Disconnected");
        }
    }

    public void syncOnceSafe() {
        if (!running.get() || apiClient == null) {
            return;
        }
        try {
            Optional<TopologySnapshotData> maybeSnap = apiClient.fetchTopology();
            if (maybeSnap.isPresent()) {
                TopologySnapshotData snap = maybeSnap.get();
                if (overlayManager != null) {
                    overlayManager.applySnapshot(snap);
                }
                if (controlPanel != null) {
                    controlPanel.updateTopology(snap);
                }
            }
        } catch (Exception ex) {
            LOG.debug("NTPF periodic sync failed: {}", ex.getMessage());
            if (controlPanel != null) {
                controlPanel.updateStatus("Offline", 0);
            }
        }
    }

    private void handleWebSocketEvent(TopologyEventData event) {
        if (controlPanel != null) {
            controlPanel.appendEvent(event);
        }
        if (scheduler != null && !scheduler.isShutdown()) {
            scheduler.execute(this::syncOnceSafe);
        }
    }

    // ------------------------------------------------------------------
    // NtpfControlPanel.PanelActions callbacks
    // ------------------------------------------------------------------
    @Override
    public void onConnectToggle(String baseUrl, String afId, boolean connect) {
        if (baseUrl != null && !baseUrl.isBlank()) {
            config.ntpfUrl = baseUrl;
        }
        if (afId != null && !afId.isBlank()) {
            config.afId = afId;
        }
        if (connect) {
            connect();
        } else {
            disconnect();
        }
    }

    @Override
    public void onFilterChanged(
            Set<String> enabledLayers,
            boolean showLinks,
            boolean showCells,
            boolean showGeofences,
            boolean broadcastCot) {
        config.enabledLayers = new LinkedHashSet<>(enabledLayers);
        config.showLinks = showLinks;
        config.showCells = showCells;
        config.showGeofences = showGeofences;
        config.broadcastCot = broadcastCot;
        applyConfigToOverlay();
    }

    @Override
    public void onLoadScenario(String scenarioId) {
        runAsync("Load scenario " + scenarioId, () -> {
            if (apiClient == null) {
                return;
            }
            ActionResponseData res = apiClient.loadScenario(scenarioId);
            if (controlPanel != null) {
                controlPanel.appendLogLine("Loaded scenario '" + scenarioId + "' (rev=" + res.revision + ")");
            }
            syncOnceSafe();
        });
    }

    @Override
    public void onTriggerAction(String action) {
        runAsync("Action " + action, () -> {
            if (apiClient == null) {
                return;
            }
            ActionResponseData res = apiClient.triggerAction(action);
            if (controlPanel != null) {
                controlPanel.appendLogLine(
                        "Action '" + action + "': " + (res.message != null ? res.message : "OK"));
            }
            syncOnceSafe();
        });
    }

    @Override
    public void onFlyToNode(String nodeId) {
        if (overlayManager != null) {
            boolean moved = overlayManager.flyToNode(nodeId);
            if (controlPanel != null) {
                controlPanel.appendLogLine(
                        moved ? "Globe camera moved to " + nodeId : "No position available for " + nodeId);
            }
        }
    }

    @Override
    public void onTracePath(String nodeId) {
        runAsync("Trace path " + nodeId, () -> {
            if (apiClient == null) {
                return;
            }
            PathTraceData trace = apiClient.tracePath(nodeId);
            if (overlayManager != null) {
                overlayManager.highlightPath(trace);
            }
            if (controlPanel != null) {
                controlPanel.showPathTrace(trace);
                controlPanel.appendLogLine(
                        "Traced path from " + nodeId + " -> " + trace.targetNodeId
                                + " (reachable=" + trace.reachable + ", hops=" + trace.hopCount + ")");
            }
        });
    }

    @Override
    public void onClearPathTrace() {
        if (overlayManager != null) {
            overlayManager.clearPathHighlight();
        }
    }

    private void applyConfigToOverlay() {
        if (overlayManager == null) {
            return;
        }
        overlayManager.setShowLinks(config.showLinks);
        overlayManager.setShowCells(config.showCells);
        overlayManager.setShowGeofences(config.showGeofences);
        overlayManager.setBroadcastCot(config.broadcastCot);
        overlayManager.setEnabledLayers(config.enabledLayers);
    }

    private void applyConfigToPanel() {
        if (controlPanel == null) {
            return;
        }
        controlPanel.setNtpfUrl(config.ntpfUrl);
        controlPanel.setAfId(config.afId);
        controlPanel.applyFilterState(
                config.enabledLayers,
                config.showLinks,
                config.showCells,
                config.showGeofences,
                config.broadcastCot);
    }

    @FunctionalInterface
    private interface ThrowingRunnable {
        void run() throws Exception;
    }

    private void runAsync(String label, ThrowingRunnable task) {
        Runnable wrapped = () -> {
            try {
                task.run();
            } catch (Exception ex) {
                LOG.warn("{} failed: {}", label, ex.getMessage());
                if (controlPanel != null) {
                    controlPanel.appendLogLine("[ERROR] " + label + ": " + ex.getMessage());
                }
            }
        };
        if (scheduler != null && !scheduler.isShutdown()) {
            scheduler.execute(wrapped);
        } else {
            wrapped.run();
        }
    }
}
