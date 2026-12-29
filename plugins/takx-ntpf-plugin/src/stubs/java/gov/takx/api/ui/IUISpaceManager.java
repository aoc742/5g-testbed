package gov.takx.api.ui;

import gov.takx.platform.ui.ComponentDescriptor;

public interface IUISpaceManager {
    void addComponent(ComponentDescriptor descriptor);

    void removeComponent(String componentId);

    boolean hasComponent(String componentId);
}
