package gov.takx.platform.ui;

import gov.takx.api.ui.ComponentPosition;
import javax.swing.JComponent;

public class ComponentDescriptor {
    private final String id;
    private final String title;
    private final JComponent component;
    private final ComponentPosition position;
    private final boolean closable;
    private final boolean dockable;

    public ComponentDescriptor(
            String id,
            String title,
            JComponent component,
            ComponentPosition position,
            boolean closable,
            boolean dockable) {
        this.id = id;
        this.title = title;
        this.component = component;
        this.position = position;
        this.closable = closable;
        this.dockable = dockable;
    }

    public String getId() {
        return id;
    }

    public String getTitle() {
        return title;
    }

    public JComponent getComponent() {
        return component;
    }

    public ComponentPosition getPosition() {
        return position;
    }

    public boolean isClosable() {
        return closable;
    }

    public boolean isDockable() {
        return dockable;
    }
}
