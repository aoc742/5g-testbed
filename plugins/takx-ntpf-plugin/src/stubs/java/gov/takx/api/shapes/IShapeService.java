package gov.takx.api.shapes;

import gov.takx.api.coordinatesystem.ILocation;
import gov.takx.api.mapobject.IMapObject;
import gov.takx.api.mapobject.IShapeCircleMapObject;
import gov.takx.api.mapobject.IShapePathMapObject;
import gov.takx.api.mapobject.IShapeRangeFanMapObject;
import java.util.Collection;
import java.util.List;

public interface IShapeService {
    IShapePathMapObject createPolyline(String id, String name, List<ILocation> points, ShapeOptions options);

    IShapePathMapObject updatePolyline(String id, List<ILocation> points, ShapeOptions options);

    IShapeCircleMapObject createCircle(String id, String name, ILocation center, double radiusMeters, ShapeOptions options);

    IShapeCircleMapObject updateCircle(String id, ILocation center, double radiusMeters, ShapeOptions options);

    IShapeRangeFanMapObject createRangeFan(
            String id,
            String name,
            ILocation origin,
            double azimuthDegrees,
            double beamwidthDegrees,
            double rangeMeters,
            ShapeOptions options);

    IShapeRangeFanMapObject updateRangeFan(
            String id,
            ILocation origin,
            double azimuthDegrees,
            double beamwidthDegrees,
            double rangeMeters,
            ShapeOptions options);

    boolean removeShape(String id);

    IMapObject getShape(String id);

    Collection<IMapObject> getAllShapes();

    void clear();
}
