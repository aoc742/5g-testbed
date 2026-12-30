package gov.takx.dataservices.coordinatesystem;

import gov.takx.api.coordinatesystem.ILocation;
import java.util.Objects;

public class Location implements ILocation {
    private final double latitude;
    private final double longitude;
    private final double elevation;

    public Location(double latitude, double longitude) {
        this(latitude, longitude, 0.0);
    }

    public Location(double latitude, double longitude, double elevation) {
        this.latitude = latitude;
        this.longitude = longitude;
        this.elevation = elevation;
    }

    @Override
    public double getLatitude() {
        return latitude;
    }

    @Override
    public double getLongitude() {
        return longitude;
    }

    @Override
    public double getElevation() {
        return elevation;
    }

    @Override
    public boolean equals(Object o) {
        if (this == o) {
            return true;
        }
        if (!(o instanceof Location other)) {
            return false;
        }
        return Double.compare(other.latitude, latitude) == 0
                && Double.compare(other.longitude, longitude) == 0
                && Double.compare(other.elevation, elevation) == 0;
    }

    @Override
    public int hashCode() {
        return Objects.hash(latitude, longitude, elevation);
    }

    @Override
    public String toString() {
        return String.format("Location[lat=%.6f, lon=%.6f, elev=%.2f]", latitude, longitude, elevation);
    }
}
