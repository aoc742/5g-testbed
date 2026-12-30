package gov.takx.api.shapes;

import java.awt.Color;

public interface IMutableShape {
    String getId();

    String getName();

    void setName(String name);

    Color getStrokeColor();

    void setStrokeColor(Color color);

    Color getFillColor();

    void setFillColor(Color color);

    float getStrokeWidth();

    void setStrokeWidth(float width);

    boolean isVisible();

    void setVisible(boolean visible);
}
