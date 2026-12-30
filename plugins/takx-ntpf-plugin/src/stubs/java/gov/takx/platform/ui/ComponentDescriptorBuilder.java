package gov.takx.platform.ui;

import gov.takx.api.ui.ComponentPosition;
import java.util.Objects;
import javax.swing.JComponent;

public class ComponentDescriptorBuilder {
    private String id;
    private String title = "";
    private JComponent component;
    private ComponentPosition position = ComponentPosition.RIGHT;
    private boolean closable = true;
    private boolean dockable = true;

    public static ComponentDescriptorBuilder create() {
        return new ComponentDescriptorBuilder();
    }

    public ComponentDescriptorBuilder withId(String id) {
        this.id = id;
        return this;
    }

    public ComponentDescriptorBuilder withTitle(String title) {
        this.title = title;
        return this;
    }

    public ComponentDescriptorBuilder withComponent(JComponent component) {
        this.component = component;
        return this;
    }

    public ComponentDescriptorBuilder withPosition(ComponentPosition position) {
        this.position = position;
        return this;
    }

    public ComponentDescriptorBuilder withClosable(boolean closable) {
        this.closable = closable;
        return this;
    }

    public ComponentDescriptorBuilder withDockable(boolean dockable) {
        this.dockable = dockable;
        return this;
    }

    public ComponentDescriptor build() {
        Objects.requireNonNull(id, "ComponentDescriptor id must not be null");
        Objects.requireNonNull(component, "ComponentDescriptor component must not be null");
        return new ComponentDescriptor(id, title, component, position, closable, dockable);
    }
}
