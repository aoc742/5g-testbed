package org.ocudu.takx.ntpf;

import gov.takx.api.plugin.annotations.AppSwingUIProvider;
import gov.takx.api.ui.IAppSwingUIProvider;
import gov.takx.platform.ui.ComponentDescriptor;
import jakarta.inject.Inject;
import javax.swing.JComponent;

/**
 * TAKX Swing UI provider binding {@link NtpfTakxAppPlugin} to its dockable control panel.
 */
@AppSwingUIProvider(forPlugin = NtpfTakxAppPlugin.class)
public class NtpfTakxSwingUiProvider implements IAppSwingUIProvider {

    private final NtpfTakxAppPlugin plugin;

    @Inject
    public NtpfTakxSwingUiProvider(NtpfTakxAppPlugin plugin) {
        this.plugin = plugin;
    }

    @Override
    public JComponent getMainComponent() {
        return plugin.buildComponentDescriptor().getComponent();
    }

    @Override
    public ComponentDescriptor getComponentDescriptor() {
        return plugin.buildComponentDescriptor();
    }
}
