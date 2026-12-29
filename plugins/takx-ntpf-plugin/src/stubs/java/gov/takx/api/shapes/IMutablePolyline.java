package gov.takx.api.shapes;

import gov.takx.api.coordinatesystem.ILocation;
import java.util.List;

public interface IMutablePolyline extends IMutableShape {
    List<ILocation> getPoints();

    void setPoints(List<ILocation> points);

    boolean isDashed();

    void setDashed(boolean dashed);
}
