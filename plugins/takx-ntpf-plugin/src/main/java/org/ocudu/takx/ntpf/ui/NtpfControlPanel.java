package org.ocudu.takx.ntpf.ui;

import java.awt.BorderLayout;
import java.awt.Color;
import java.awt.Dimension;
import java.awt.FlowLayout;
import java.awt.Font;
import java.awt.GridLayout;
import java.time.Instant;
import java.time.ZoneOffset;
import java.time.format.DateTimeFormatter;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import javax.swing.BorderFactory;
import javax.swing.BoxLayout;
import javax.swing.JButton;
import javax.swing.JCheckBox;
import javax.swing.JComboBox;
import javax.swing.JLabel;
import javax.swing.JPanel;
import javax.swing.JScrollPane;
import javax.swing.JSplitPane;
import javax.swing.JTable;
import javax.swing.JTextArea;
import javax.swing.JTextField;
import javax.swing.ListSelectionModel;
import javax.swing.SwingUtilities;
import javax.swing.table.DefaultTableModel;
import org.ocudu.takx.ntpf.model.NtpfModels.NodeData;
import org.ocudu.takx.ntpf.model.NtpfModels.PathTraceData;
import org.ocudu.takx.ntpf.model.NtpfModels.TopologyEventData;
import org.ocudu.takx.ntpf.model.NtpfModels.TopologySnapshotData;

/**
 * Dark-styled Swing dockable control panel for the TAKX 5G NTPF Topology &amp; Position plugin.
 */
public class NtpfControlPanel extends JPanel {

    public static final String[] SCENARIOS = {
            "iab-2hop-convoy",
            "miab-interdonor",
            "nrdc-dual-parent",
            "baseline-sa",
            "live-stack"
    };

    public static final String[] LAYERS = {"CORE", "CU", "DU", "RU", "UE"};

    private static final Color BG_DARK = new Color(0x0F, 0x17, 0x2A);
    private static final Color BG_PANEL = new Color(0x1E, 0x29, 0x3B);
    private static final Color BG_INPUT = new Color(0x0B, 0x12, 0x20);
    private static final Color FG_TEXT = new Color(0xE2, 0xE8, 0xF0);
    private static final Color FG_MUTED = new Color(0x94, 0xA3, 0xB8);
    private static final Color ACCENT_CYAN = new Color(0x22, 0xD3, 0xEE);
    private static final Color ACCENT_GREEN = new Color(0x10, 0xB9, 0x81);
    private static final Color ACCENT_AMBER = new Color(0xF5, 0x9E, 0x0B);
    private static final Color ACCENT_RED = new Color(0xF4, 0x3F, 0x5E);
    private static final Color BORDER_COLOR = new Color(0x33, 0x41, 0x55);

    private static final DateTimeFormatter TIME_FMT =
            DateTimeFormatter.ofPattern("HH:mm:ss").withZone(ZoneOffset.UTC);

    public interface PanelActions {
        void onConnectToggle(String baseUrl, String afId, boolean connect);

        void onFilterChanged(
                Set<String> enabledLayers,
                boolean showLinks,
                boolean showCells,
                boolean showGeofences,
                boolean broadcastCot);

        void onLoadScenario(String scenarioId);

        void onTriggerAction(String action);

        void onFlyToNode(String nodeId);

        void onTracePath(String nodeId);

        void onClearPathTrace();
    }

    private final PanelActions actions;

    private final JTextField urlField;
    private final JTextField afIdField;
    private final JButton connectButton;
    private final JLabel statusLabel;

    private final Map<String, JCheckBox> layerCheckboxes = new LinkedHashMap<>();
    private final JCheckBox linksCheckbox;
    private final JCheckBox cellsCheckbox;
    private final JCheckBox geofencesCheckbox;
    private final JCheckBox cotBroadcastCheckbox;

    private final JComboBox<String> scenarioCombo;
    private final JButton loadScenarioButton;
    private final JButton handoverButton;
    private final JButton cutBhButton;
    private final JButton restoreBhButton;

    private final DefaultTableModel nodeTableModel;
    private final JTable nodeTable;
    private final List<String> rowNodeIds = new ArrayList<>();
    private final JButton flyToButton;
    private final JButton tracePathButton;
    private final JButton clearTraceButton;
    private final JLabel pathBannerLabel;

    private final JTextArea eventLogArea;
    private boolean connected = false;
    private long currentRevision = 0;

    public NtpfControlPanel(PanelActions actions) {
        this.actions = actions;

        setLayout(new BorderLayout(6, 6));
        setBackground(BG_DARK);
        setBorder(BorderFactory.createEmptyBorder(8, 8, 8, 8));
        setPreferredSize(new Dimension(560, 680));

        // ------------------------------------------------------------------
        // Top stack: Connection bar + Filter bar + Controls bar
        // ------------------------------------------------------------------
        JPanel topStack = new JPanel();
        topStack.setLayout(new BoxLayout(topStack, BoxLayout.Y_AXIS));
        topStack.setBackground(BG_DARK);

        // 1. Connection Bar
        JPanel connBar = createStyledPanel(new FlowLayout(FlowLayout.LEFT, 6, 4));
        connBar.add(createLabel("NTPF URL:"));
        urlField = createTextField("http://localhost:8085", 18);
        connBar.add(urlField);

        connBar.add(createLabel("AF ID:"));
        afIdField = createTextField("takx-plugin", 10);
        connBar.add(afIdField);

        connectButton = createButton("Connect", ACCENT_CYAN);
        connectButton.addActionListener(e -> {
            if (this.actions != null) {
                this.actions.onConnectToggle(urlField.getText().trim(), afIdField.getText().trim(), !connected);
            }
        });
        connBar.add(connectButton);

        statusLabel = new JLabel("Disconnected | rev 0");
        statusLabel.setForeground(FG_MUTED);
        statusLabel.setFont(new Font(Font.SANS_SERIF, Font.BOLD, 11));
        connBar.add(statusLabel);
        topStack.add(connBar);

        // 2. Filter Bar (Layers + Overlays)
        JPanel filterPanel = createStyledPanel(new GridLayout(2, 1, 2, 2));
        JPanel layerRow = new JPanel(new FlowLayout(FlowLayout.LEFT, 6, 2));
        layerRow.setOpaque(false);
        layerRow.add(createLabel("Layers:"));
        for (String layer : LAYERS) {
            JCheckBox cb = createCheckBox(layer, true);
            cb.addActionListener(e -> notifyFiltersChanged());
            layerCheckboxes.put(layer, cb);
            layerRow.add(cb);
        }
        filterPanel.add(layerRow);

        JPanel overlayRow = new JPanel(new FlowLayout(FlowLayout.LEFT, 6, 2));
        overlayRow.setOpaque(false);
        overlayRow.add(createLabel("Overlays:"));
        linksCheckbox = createCheckBox("Links", true);
        cellsCheckbox = createCheckBox("RF Cells", true);
        geofencesCheckbox = createCheckBox("Geofences", true);
        cotBroadcastCheckbox = createCheckBox("CoT Broadcast", true);
        linksCheckbox.addActionListener(e -> notifyFiltersChanged());
        cellsCheckbox.addActionListener(e -> notifyFiltersChanged());
        geofencesCheckbox.addActionListener(e -> notifyFiltersChanged());
        cotBroadcastCheckbox.addActionListener(e -> notifyFiltersChanged());
        overlayRow.add(linksCheckbox);
        overlayRow.add(cellsCheckbox);
        overlayRow.add(geofencesCheckbox);
        overlayRow.add(cotBroadcastCheckbox);
        filterPanel.add(overlayRow);
        topStack.add(filterPanel);

        // 3. Controls Bar (Scenario + Actions)
        JPanel controlsBar = createStyledPanel(new FlowLayout(FlowLayout.LEFT, 6, 4));
        controlsBar.add(createLabel("Scenario:"));
        scenarioCombo = new JComboBox<>(SCENARIOS);
        scenarioCombo.setBackground(BG_INPUT);
        scenarioCombo.setForeground(FG_TEXT);
        controlsBar.add(scenarioCombo);

        loadScenarioButton = createButton("Load", ACCENT_CYAN);
        loadScenarioButton.addActionListener(e -> {
            if (this.actions != null && scenarioCombo.getSelectedItem() != null) {
                this.actions.onLoadScenario(scenarioCombo.getSelectedItem().toString());
            }
        });
        controlsBar.add(loadScenarioButton);

        handoverButton = createButton("Handover", ACCENT_AMBER);
        handoverButton.addActionListener(e -> {
            if (this.actions != null) {
                this.actions.onTriggerAction("trigger_handover");
            }
        });
        controlsBar.add(handoverButton);

        cutBhButton = createButton("Cut BH", ACCENT_RED);
        cutBhButton.addActionListener(e -> {
            if (this.actions != null) {
                this.actions.onTriggerAction("cut_bh_link");
            }
        });
        controlsBar.add(cutBhButton);

        restoreBhButton = createButton("Restore BH", ACCENT_GREEN);
        restoreBhButton.addActionListener(e -> {
            if (this.actions != null) {
                this.actions.onTriggerAction("restore_bh_link");
            }
        });
        controlsBar.add(restoreBhButton);
        topStack.add(controlsBar);

        add(topStack, BorderLayout.NORTH);

        // ------------------------------------------------------------------
        // Center: Live 5G Nodes Table + Fly-To / Trace Path + Path Banner
        // ------------------------------------------------------------------
        JPanel centerPanel = new JPanel(new BorderLayout(4, 4));
        centerPanel.setBackground(BG_DARK);

        String[] columns = {"Name", "Layer", "Type", "BAP", "Alt (m)", "Speed", "Fix Source"};
        nodeTableModel = new DefaultTableModel(columns, 0) {
            @Override
            public boolean isCellEditable(int row, int column) {
                return false;
            }
        };
        nodeTable = new JTable(nodeTableModel);
        nodeTable.setSelectionMode(ListSelectionModel.SINGLE_SELECTION);
        nodeTable.setBackground(BG_INPUT);
        nodeTable.setForeground(FG_TEXT);
        nodeTable.setGridColor(BORDER_COLOR);
        nodeTable.setSelectionBackground(new Color(0x1D, 0x4E, 0xD8));
        nodeTable.setSelectionForeground(Color.WHITE);
        nodeTable.setRowHeight(22);
        nodeTable.getTableHeader().setBackground(BG_PANEL);
        nodeTable.getTableHeader().setForeground(ACCENT_CYAN);

        JScrollPane tableScroll = new JScrollPane(nodeTable);
        tableScroll.getViewport().setBackground(BG_INPUT);
        tableScroll.setBorder(BorderFactory.createLineBorder(BORDER_COLOR));
        centerPanel.add(tableScroll, BorderLayout.CENTER);

        JPanel tableActionPanel = new JPanel(new BorderLayout(4, 4));
        tableActionPanel.setBackground(BG_PANEL);
        tableActionPanel.setBorder(BorderFactory.createCompoundBorder(
                BorderFactory.createLineBorder(BORDER_COLOR),
                BorderFactory.createEmptyBorder(4, 6, 4, 6)));

        JPanel btnStrip = new JPanel(new FlowLayout(FlowLayout.LEFT, 6, 0));
        btnStrip.setOpaque(false);

        flyToButton = createButton("Fly To", ACCENT_CYAN);
        flyToButton.addActionListener(e -> {
            String nodeId = getSelectedNodeId();
            if (nodeId != null && this.actions != null) {
                this.actions.onFlyToNode(nodeId);
            }
        });
        btnStrip.add(flyToButton);

        tracePathButton = createButton("Trace Path to UPF", ACCENT_GREEN);
        tracePathButton.addActionListener(e -> {
            String nodeId = getSelectedNodeId();
            if (nodeId != null && this.actions != null) {
                this.actions.onTracePath(nodeId);
            }
        });
        btnStrip.add(tracePathButton);

        clearTraceButton = createButton("Clear Trace", FG_MUTED);
        clearTraceButton.addActionListener(e -> {
            setPathTraceBanner("No active path trace.");
            if (this.actions != null) {
                this.actions.onClearPathTrace();
            }
        });
        btnStrip.add(clearTraceButton);
        tableActionPanel.add(btnStrip, BorderLayout.NORTH);

        pathBannerLabel = new JLabel("No active path trace.");
        pathBannerLabel.setForeground(ACCENT_AMBER);
        pathBannerLabel.setFont(new Font(Font.MONOSPACED, Font.PLAIN, 11));
        tableActionPanel.add(pathBannerLabel, BorderLayout.SOUTH);

        centerPanel.add(tableActionPanel, BorderLayout.SOUTH);

        // ------------------------------------------------------------------
        // Bottom: Scrolling Live Nntpf_EventExposure Log
        // ------------------------------------------------------------------
        JPanel logPanel = new JPanel(new BorderLayout(2, 2));
        logPanel.setBackground(BG_DARK);
        JLabel logHeader = new JLabel(" Nntpf_EventExposure Live Stream");
        logHeader.setForeground(ACCENT_CYAN);
        logHeader.setFont(new Font(Font.SANS_SERIF, Font.BOLD, 11));
        logPanel.add(logHeader, BorderLayout.NORTH);

        eventLogArea = new JTextArea(7, 40);
        eventLogArea.setEditable(false);
        eventLogArea.setBackground(BG_INPUT);
        eventLogArea.setForeground(FG_TEXT);
        eventLogArea.setFont(new Font(Font.MONOSPACED, Font.PLAIN, 11));
        eventLogArea.setLineWrap(true);
        eventLogArea.setWrapStyleWord(true);
        JScrollPane logScroll = new JScrollPane(eventLogArea);
        logScroll.setBorder(BorderFactory.createLineBorder(BORDER_COLOR));
        logPanel.add(logScroll, BorderLayout.CENTER);

        JSplitPane splitPane = new JSplitPane(JSplitPane.VERTICAL_SPLIT, centerPanel, logPanel);
        splitPane.setResizeWeight(0.72);
        splitPane.setDividerSize(5);
        splitPane.setBackground(BG_DARK);
        splitPane.setBorder(null);
        add(splitPane, BorderLayout.CENTER);
    }

    public String getNtpfUrl() {
        return urlField.getText().trim();
    }

    public void setNtpfUrl(String url) {
        runOnUi(() -> urlField.setText(url != null ? url : "http://localhost:8085"));
    }

    public String getAfId() {
        return afIdField.getText().trim();
    }

    public void setAfId(String afId) {
        runOnUi(() -> afIdField.setText(afId != null ? afId : "takx-plugin"));
    }

    public Set<String> getSelectedLayers() {
        Set<String> result = new LinkedHashSet<>();
        for (Map.Entry<String, JCheckBox> entry : layerCheckboxes.entrySet()) {
            if (entry.getValue().isSelected()) {
                result.add(entry.getKey());
            }
        }
        return result;
    }

    public void applyFilterState(
            Set<String> enabledLayers,
            boolean showLinks,
            boolean showCells,
            boolean showGeofences,
            boolean broadcastCot) {
        runOnUi(() -> {
            if (enabledLayers != null) {
                for (Map.Entry<String, JCheckBox> entry : layerCheckboxes.entrySet()) {
                    entry.getValue().setSelected(enabledLayers.contains(entry.getKey()));
                }
            }
            linksCheckbox.setSelected(showLinks);
            cellsCheckbox.setSelected(showCells);
            geofencesCheckbox.setSelected(showGeofences);
            cotBroadcastCheckbox.setSelected(broadcastCot);
        });
    }

    public void setConnectionState(boolean isConnected, String statusText) {
        runOnUi(() -> {
            this.connected = isConnected;
            connectButton.setText(isConnected ? "Disconnect" : "Connect");
            connectButton.setForeground(isConnected ? ACCENT_RED : ACCENT_CYAN);
            updateStatusLabel(statusText);
        });
    }

    public void updateStatus(String statusText, long revision) {
        runOnUi(() -> {
            this.currentRevision = revision;
            updateStatusLabel(statusText);
        });
    }

    public void updateTopology(TopologySnapshotData snapshot) {
        if (snapshot == null) {
            return;
        }
        runOnUi(() -> {
            this.currentRevision = snapshot.revision;
            String selectedId = getSelectedNodeId();
            if (snapshot.scenario != null) {
                scenarioCombo.setSelectedItem(snapshot.scenario);
            }
            nodeTableModel.setRowCount(0);
            rowNodeIds.clear();
            int restoreRow = -1;
            int idx = 0;
            for (NodeData node : snapshot.safeNodes()) {
                if (node == null) {
                    continue;
                }
                rowNodeIds.add(node.nodeId);
                nodeTableModel.addRow(new Object[]{
                        node.getDisplayName(),
                        node.layer != null ? node.layer : "",
                        node.nodeType != null ? node.nodeType : "",
                        node.bapAddress != null ? node.bapAddress : "-",
                        node.hasPosition() ? String.format(Locale.US, "%.1f", node.getAltitude()) : "-",
                        node.hasPosition() ? String.format(Locale.US, "%.1f m/s", node.getSpeedMps()) : "-",
                        node.getFixSource()
                });
                if (selectedId != null && selectedId.equals(node.nodeId)) {
                    restoreRow = idx;
                }
                idx++;
            }
            if (restoreRow >= 0 && restoreRow < nodeTable.getRowCount()) {
                nodeTable.setRowSelectionInterval(restoreRow, restoreRow);
            }
            updateStatusLabel(connected ? "Live" : "Synced");
        });
    }

    public void showPathTrace(PathTraceData trace) {
        if (trace == null) {
            setPathTraceBanner("Path trace unavailable.");
            return;
        }
        if (!trace.reachable) {
            setPathTraceBanner("UNREACHABLE: " + trace.startNodeId + " -> UPF (no active path)");
            return;
        }
        String chain = String.join(" -> ", trace.safeNodeIds());
        String banner = String.format(
                Locale.US,
                "Path (%d hops, %.0fm, %.1fms): %s",
                trace.hopCount,
                trace.totalDistanceM,
                trace.estimatedLatencyMs,
                chain);
        setPathTraceBanner(banner);
    }

    public void setPathTraceBanner(String text) {
        runOnUi(() -> pathBannerLabel.setText(text != null ? text : ""));
    }

    public void appendEvent(TopologyEventData event) {
        if (event == null) {
            return;
        }
        String line = String.format(
                "[%s] rev=%d %s%s: %s",
                TIME_FMT.format(Instant.now()),
                event.revision,
                event.eventType != null ? event.eventType : "EVENT",
                event.entityId != null ? " (" + event.entityId + ")" : "",
                event.summary != null ? event.summary : "");
        appendLogLine(line);
    }

    public void appendLogLine(String message) {
        if (message == null || message.isBlank()) {
            return;
        }
        runOnUi(() -> {
            eventLogArea.append(message + "\n");
            // Keep log bounded to last ~250 lines
            if (eventLogArea.getLineCount() > 250) {
                try {
                    int end = eventLogArea.getLineEndOffset(eventLogArea.getLineCount() - 200);
                    eventLogArea.replaceRange("", 0, end);
                } catch (Exception ignored) {
                    // Best-effort trim
                }
            }
            eventLogArea.setCaretPosition(eventLogArea.getDocument().getLength());
        });
    }

    public String getSelectedNodeId() {
        int row = nodeTable.getSelectedRow();
        if (row >= 0 && row < rowNodeIds.size()) {
            return rowNodeIds.get(row);
        }
        return null;
    }

    public int getDisplayedNodeCount() {
        return nodeTableModel.getRowCount();
    }

    private void notifyFiltersChanged() {
        if (actions != null) {
            actions.onFilterChanged(
                    getSelectedLayers(),
                    linksCheckbox.isSelected(),
                    cellsCheckbox.isSelected(),
                    geofencesCheckbox.isSelected(),
                    cotBroadcastCheckbox.isSelected());
        }
    }

    private void updateStatusLabel(String statusText) {
        String text = (statusText != null ? statusText : (connected ? "Live" : "Idle"))
                + " | rev " + currentRevision;
        statusLabel.setText(text);
        statusLabel.setForeground(connected ? ACCENT_GREEN : FG_MUTED);
    }

    private void runOnUi(Runnable task) {
        if (SwingUtilities.isEventDispatchThread() || !isDisplayable()) {
            task.run();
        } else {
            SwingUtilities.invokeLater(task);
        }
    }

    private static JPanel createStyledPanel(java.awt.LayoutManager layout) {
        JPanel p = new JPanel(layout);
        p.setBackground(BG_PANEL);
        p.setBorder(BorderFactory.createCompoundBorder(
                BorderFactory.createLineBorder(BORDER_COLOR),
                BorderFactory.createEmptyBorder(2, 4, 2, 4)));
        return p;
    }

    private static JLabel createLabel(String text) {
        JLabel l = new JLabel(text);
        l.setForeground(FG_TEXT);
        l.setFont(new Font(Font.SANS_SERIF, Font.PLAIN, 11));
        return l;
    }

    private static JTextField createTextField(String initial, int cols) {
        JTextField tf = new JTextField(initial, cols);
        tf.setBackground(BG_INPUT);
        tf.setForeground(FG_TEXT);
        tf.setCaretColor(ACCENT_CYAN);
        tf.setBorder(BorderFactory.createCompoundBorder(
                BorderFactory.createLineBorder(BORDER_COLOR),
                BorderFactory.createEmptyBorder(2, 4, 2, 4)));
        return tf;
    }

    private static JCheckBox createCheckBox(String text, boolean selected) {
        JCheckBox cb = new JCheckBox(text, selected);
        cb.setOpaque(false);
        cb.setForeground(FG_TEXT);
        cb.setFont(new Font(Font.SANS_SERIF, Font.PLAIN, 11));
        return cb;
    }

    private static JButton createButton(String text, Color accent) {
        JButton btn = new JButton(text);
        btn.setBackground(BG_INPUT);
        btn.setForeground(accent);
        btn.setFocusPainted(false);
        btn.setFont(new Font(Font.SANS_SERIF, Font.BOLD, 11));
        btn.setBorder(BorderFactory.createCompoundBorder(
                BorderFactory.createLineBorder(BORDER_COLOR),
                BorderFactory.createEmptyBorder(4, 8, 4, 8)));
        return btn;
    }
}
