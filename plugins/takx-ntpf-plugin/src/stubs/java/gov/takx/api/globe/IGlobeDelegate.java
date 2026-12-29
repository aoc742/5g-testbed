package gov.takx.api.globe;

import gov.takx.api.coordinatesystem.ILocation;

public interface IGlobeDelegate {
    void goTo(double lat, double lon, boolean animate);

    default void goTo(ILocation location, double rangeMeters, boolean animate) {
        if (location != null) {
            goTo(location.getLatitude(), location.getLongitude(), animate);
        }
    }
}
