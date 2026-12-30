package gov.takx.dataservices.shapes;

import gov.takx.api.coordinatesystem.ILocation;
import gov.takx.api.shapes.IMutableCircle;
import java.awt.Color;

public class Circle implements IMutableCircle {
    private final String id;
    private String name;
    private ILocation center;
    private double radiusMeters;
    private Color strokeColor = Color.CYAN;
    private Color fillColor = new Color(34, 211, 238, 40);
    private float strokeWidth = 1.5f;
    private boolean visible = true;

    public Circle(String id, String name, ILocation center, double radiusMeters) {
        this.id = id;
        this.name = name;
        this.center = center;
        this.radiusMeters = radiusMeters;
    }

    @Override
    public String getId() {
        return id;
    }

    @Override
    public String getName() {
        return name;
    }

    @Override
    public void setName(String name) {
        this.name = name;
    }

    @Override
    public ILocation getCenter() {
        return center;
    }

    @Override
    public void setCenter(ILocation center) {
        this.center = center;
    }

    @Override
    public double getRadiusMeters() {
        return radiusMeters;
    }

    @Override
    public void setRadiusMeters(double radiusMeters) {
        this.radiusMeters = radiusMeters;
    }

    @Override
    public Color getStrokeColor() {
        return strokeColor;
    }

    @Override
    public void setStrokeColor(Color color) {
        this.strokeColor = color;
    }

    @Override
    public Color getFillColor() {
        return fillColor;
    }

    @Override
    public void setFillColor(Color color) {
        this.fillColor = color;
    }

    @Override
    public float getStrokeWidth() {
        return strokeWidth;
    }

    @Override
    public void setStrokeWidth(float width) {
        this.strokeWidth = width;
    }

    @Override
    public boolean isVisible() {
        return visible;
    }

    @Override
    public void setVisible(boolean visible) {
        this.visible = visible;
    }
}
