package gov.takx.api.mapobject;

import gov.takx.api.shapes.IMutablePolyline;

public interface IShapePathMapObject extends IMapObject {
    IMutablePolyline getPolyline();
}
