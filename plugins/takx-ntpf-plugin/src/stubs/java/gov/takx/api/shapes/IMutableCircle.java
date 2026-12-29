package gov.takx.api.shapes;

import gov.takx.api.coordinatesystem.ILocation;

public interface IMutableCircle extends IMutableShape {
    ILocation getCenter();

    void setCenter(ILocation center);

    double getRadiusMeters();

    void setRadiusMeters(double radiusMeters);
}
