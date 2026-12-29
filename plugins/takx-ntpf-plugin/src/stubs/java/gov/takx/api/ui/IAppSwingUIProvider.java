package gov.takx.api.ui;

import gov.takx.platform.ui.ComponentDescriptor;
import javax.swing.JComponent;

public interface IAppSwingUIProvider {
    JComponent getMainComponent();

    ComponentDescriptor getComponentDescriptor();
}
