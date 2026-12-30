package gov.takx.api.shapes;

import gov.takx.api.coordinatesystem.ILocation;

public interface IMutableRangeFan extends IMutableShape {
    ILocation getOrigin();

    void setOrigin(ILocation origin);

    double getAzimuthDegrees();

    void setAzimuthDegrees(double azimuthDegrees);

    double getBeamwidthDegrees();

    void setBeamwidthDegrees(double beamwidthDegrees);

    double getRangeMeters();

    void setRangeMeters(double rangeMeters);
}
