package gov.takx.api.shapes;

import java.awt.Color;

public class ShapeOptions {
    private Color strokeColor = Color.CYAN;
    private Color fillColor = new Color(34, 211, 238, 48);
    private float strokeWidth = 2.0f;
    private boolean dashed = false;
    private String label = "";
    private boolean visible = true;

    public ShapeOptions() {
    }

    public static ShapeOptions defaults() {
        return new ShapeOptions();
    }

    public Color getStrokeColor() {
        return strokeColor;
    }

    public ShapeOptions setStrokeColor(Color strokeColor) {
        this.strokeColor = strokeColor;
        return this;
    }

    public Color getFillColor() {
        return fillColor;
    }

    public ShapeOptions setFillColor(Color fillColor) {
        this.fillColor = fillColor;
        return this;
    }

    public float getStrokeWidth() {
        return strokeWidth;
    }

    public ShapeOptions setStrokeWidth(float strokeWidth) {
        this.strokeWidth = strokeWidth;
        return this;
    }

    public boolean isDashed() {
        return dashed;
    }

    public ShapeOptions setDashed(boolean dashed) {
        this.dashed = dashed;
        return this;
    }

    public String getLabel() {
        return label;
    }

    public ShapeOptions setLabel(String label) {
        this.label = label;
        return this;
    }

    public boolean isVisible() {
        return visible;
    }

    public ShapeOptions setVisible(boolean visible) {
        this.visible = visible;
        return this;
    }
}
