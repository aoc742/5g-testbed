package gov.takx.dataservices.shapes;

import gov.takx.api.coordinatesystem.ILocation;
import gov.takx.api.shapes.IMutableRangeFan;
import java.awt.Color;

public class RangeFan implements IMutableRangeFan {
    private final String id;
    private String name;
    private ILocation origin;
    private double azimuthDegrees;
    private double beamwidthDegrees;
    private double rangeMeters;
    private Color strokeColor = Color.GREEN;
    private Color fillColor = new Color(16, 185, 129, 44);
    private float strokeWidth = 1.5f;
    private boolean visible = true;

    public RangeFan(
            String id,
            String name,
            ILocation origin,
            double azimuthDegrees,
            double beamwidthDegrees,
            double rangeMeters) {
        this.id = id;
        this.name = name;
        this.origin = origin;
        this.azimuthDegrees = azimuthDegrees;
        this.beamwidthDegrees = beamwidthDegrees;
        this.rangeMeters = rangeMeters;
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
    public ILocation getOrigin() {
        return origin;
    }

    @Override
    public void setOrigin(ILocation origin) {
        this.origin = origin;
    }

    @Override
    public double getAzimuthDegrees() {
        return azimuthDegrees;
    }

    @Override
    public void setAzimuthDegrees(double azimuthDegrees) {
        this.azimuthDegrees = azimuthDegrees;
    }

    @Override
    public double getBeamwidthDegrees() {
        return beamwidthDegrees;
    }

    @Override
    public void setBeamwidthDegrees(double beamwidthDegrees) {
        this.beamwidthDegrees = beamwidthDegrees;
    }

    @Override
    public double getRangeMeters() {
        return rangeMeters;
    }

    @Override
    public void setRangeMeters(double rangeMeters) {
        this.rangeMeters = rangeMeters;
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
