package gov.takx.dataservices.shapes;

import gov.takx.api.coordinatesystem.ILocation;
import gov.takx.api.shapes.IMutablePolyline;
import java.awt.Color;
import java.util.ArrayList;
import java.util.Collections;
import java.util.List;

public class Polyline implements IMutablePolyline {
    private final String id;
    private String name;
    private List<ILocation> points;
    private Color strokeColor = Color.CYAN;
    private Color fillColor = new Color(0, 0, 0, 0);
    private float strokeWidth = 2.0f;
    private boolean dashed = false;
    private boolean visible = true;

    public Polyline(String id, String name, List<ILocation> points) {
        this.id = id;
        this.name = name;
        this.points = new ArrayList<>(points);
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
    public List<ILocation> getPoints() {
        return Collections.unmodifiableList(points);
    }

    @Override
    public void setPoints(List<ILocation> points) {
        this.points = new ArrayList<>(points);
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
    public boolean isDashed() {
        return dashed;
    }

    @Override
    public void setDashed(boolean dashed) {
        this.dashed = dashed;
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
